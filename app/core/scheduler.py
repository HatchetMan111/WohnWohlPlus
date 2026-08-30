import asyncio
import logging
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlmodel import select

from app.adapters import SensorBackend, SensorEvent, build_backends
from app.core.config import Settings
from app.core.db import get_session
from app.models import Device, Person
from app.services.routine_engine import RoutineEngine

logger = logging.getLogger("wohnwohlplus.scheduler")


class CareOsRuntime:
    """Startet alle Sensor-Backends als Hintergrund-Tasks und den
    periodischen Check-Scheduler. Wird beim FastAPI-Lifespan-Startup
    einmal instanziiert."""

    def __init__(self, settings: Settings, routine_engine: RoutineEngine):
        self.settings = settings
        self.routine_engine = routine_engine
        self.backends: list[SensorBackend] = []
        self._tasks: list[asyncio.Task] = []
        self.ap_scheduler = AsyncIOScheduler()

    async def start(self) -> None:
        self.backends = build_backends(self.settings)
        if not self.backends:
            logger.warning(
                "Kein Sensor-Backend konfiguriert (weder HA noch MQTT) - "
                "WohnWohlPlus laeuft, sammelt aber keine Sensordaten."
            )

        for backend in self.backends:
            try:
                await backend.connect()
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Backend '%s' konnte nicht verbunden werden: %s. "
                    "Listener startet trotzdem und versucht es per Retry weiter.",
                    backend.name, exc,
                )
            task = asyncio.create_task(backend.listen(self._on_sensor_event))
            self._tasks.append(task)

        self.ap_scheduler.add_job(
            self._run_checks,
            "interval",
            minutes=self.settings.check_interval_minutes,
            next_run_time=datetime.now(),
            id="routine_checks",
        )
        self.ap_scheduler.start()
        logger.info(
            "WohnWohlPlus-Runtime gestartet mit %d Backend(s), Check-Intervall %d min",
            len(self.backends), self.settings.check_interval_minutes,
        )

    async def stop(self) -> None:
        self.ap_scheduler.shutdown(wait=False)
        for backend in self.backends:
            await backend.disconnect()
        for task in self._tasks:
            task.cancel()

    async def _on_sensor_event(self, event: SensorEvent) -> None:
        with get_session() as session:
            device = session.exec(
                select(Device).where(Device.external_id == event.external_id, Device.enabled == True)  # noqa: E712
            ).first()
            if device is None:
                # Unbekannter/nicht zugeordneter Sensor - kein Fehler, kommt
                # bei jedem Backend staendig vor (alle HA-Entities feuern,
                # nicht nur die konfigurierten). Wird fuer die Onboarding-UI
                # trotzdem geloggt auf DEBUG-Level.
                logger.debug("Event von nicht zugeordnetem Sensor ignoriert: %s", event.external_id)
                return
            self.routine_engine.record_event(session, device, event.state, event.occurred_at)

    async def _run_checks(self) -> None:
        now = datetime.now()
        with get_session() as session:
            people = session.exec(select(Person).where(Person.active == True)).all()  # noqa: E712
        for person in people:
            try:
                with get_session() as session:
                    person = session.get(Person, person.id)
                    await self.routine_engine.check_morning_activity(session, person, now)
                with get_session() as session:
                    person = session.get(Person, person.id)
                    await self.routine_engine.check_night_bathroom_frequency(session, person, now)
            except Exception:  # noqa: BLE001
                logger.exception("Routine-Check fuer Person %s fehlgeschlagen", person.id)
