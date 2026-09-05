import asyncio
import logging
from datetime import datetime, timedelta
from typing import Callable, Coroutine

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlmodel import select

from app.adapters import SensorBackend, SensorEvent, build_backends
from app.adapters.base import is_active_state
from app.core.config import Settings
from app.core.db import get_session
from app.models import BackendType, Device, DeviceKind, Person
from app.services.escalation_engine import EscalationEngine
from app.services.routine_engine import RoutineEngine

logger = logging.getLogger("wohnwohlplus.scheduler")


class CareOsRuntime:
    """Startet alle Sensor-Backends als Hintergrund-Tasks und den
    periodischen Check-Scheduler. Wird beim FastAPI-Lifespan-Startup
    einmal instanziiert."""

    def __init__(self, settings: Settings, routine_engine: RoutineEngine, escalation_engine: EscalationEngine):
        self.settings = settings
        self.routine_engine = routine_engine
        self.escalation_engine = escalation_engine
        self.backends: list[SensorBackend] = []
        self._tasks: list[asyncio.Task] = []
        self.ap_scheduler = AsyncIOScheduler()

        # Watchdog-Zustand: wann kam zuletzt IRGENDEIN Event von diesem
        # Backend an (unabhaengig davon, ob es einem konfigurierten Geraet
        # zugeordnet werden konnte) - und ob fuer die aktuelle Stille
        # bereits einmal alarmiert wurde (verhindert Spam bei jedem
        # Check-Intervall waehrend eines laengeren Ausfalls).
        self.last_event_at: dict[str, datetime] = {}
        self._backend_down_alerted: dict[str, bool] = {}

    async def start(self) -> None:
        self.backends = build_backends(self.settings)
        if not self.backends:
            logger.warning(
                "Kein Sensor-Backend konfiguriert (weder HA noch MQTT) - "
                "WohnWohlPlus laeuft, sammelt aber keine Sensordaten."
            )

        for backend in self.backends:
            self.last_event_at[backend.name] = datetime.now()
            self._backend_down_alerted[backend.name] = False
            try:
                await backend.connect()
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Backend '%s' konnte nicht verbunden werden: %s. "
                    "Listener startet trotzdem und versucht es per Retry weiter.",
                    backend.name, exc,
                )
            task = asyncio.create_task(backend.listen(self._make_event_handler(backend.name)))
            self._tasks.append(task)

        self.ap_scheduler.add_job(
            self._run_checks,
            "interval",
            minutes=self.settings.check_interval_minutes,
            next_run_time=datetime.now(),
            id="routine_checks",
        )
        self.ap_scheduler.add_job(
            self._check_backend_health,
            "interval",
            minutes=30,
            id="backend_health",
        )
        # Bewusst deutlich haeufiger als die Routine-Checks: bei einer
        # laufenden Sturz-Eskalation zaehlt jede Minute, waehrend die
        # Bewegungsprofil-Checks in einem 15-30min-Takt voellig ausreichen.
        self.ap_scheduler.add_job(
            self._run_escalation_checks,
            "interval",
            minutes=1,
            id="escalation_checks",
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

    def _make_event_handler(
        self, backend_name: str
    ) -> Callable[[SensorEvent], Coroutine[None, None, None]]:
        """Baut einen Event-Handler, der sich merkt, wann dieses konkrete
        Backend zuletzt ein Lebenszeichen (irgendein Event) geschickt hat -
        und, falls es zuvor als 'ausgefallen' gemeldet wurde, eine
        Entwarnung verschickt, sobald wieder Daten ankommen."""

        async def handler(event: SensorEvent) -> None:
            self.last_event_at[backend_name] = datetime.now()
            if self._backend_down_alerted.get(backend_name):
                self._backend_down_alerted[backend_name] = False
                logger.info("Backend '%s' sendet wieder Daten", backend_name)
                try:
                    await self.routine_engine.notifier.send(
                        f"Entwarnung: Backend '{backend_name}' sendet wieder Sensordaten "
                        "(nach vorheriger Unterbrechung)."
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("Entwarnungs-Benachrichtigung fuer '%s' fehlgeschlagen", backend_name)
            await self._on_sensor_event(event)

        return handler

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

            if device.kind == DeviceKind.FALL_DETECTION:
                # Sturzsensoren gehen an die Escalation Engine statt an die
                # normale Bewegungsprofil-Logik - eigenstaendiger Pfad, da
                # es hier nicht um Baseline-Lernen geht, sondern um eine
                # zeitkritische Notfallkette. last_seen_at wird trotzdem
                # aktualisiert, damit die Geraete-Offline-Erkennung
                # weiterhin funktioniert.
                from app.models import Reading

                session.add(Reading(device_id=device.id, state=event.state, occurred_at=event.occurred_at))
                device.last_seen_at = event.occurred_at.isoformat()
                session.add(device)
                session.commit()

                if is_active_state(event.state) and device.person_id:
                    person = session.get(Person, device.person_id)
                    if person is not None:
                        await self.escalation_engine.handle_fall_event(session, person, device, event.occurred_at)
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
                with get_session() as session:
                    person = session.get(Person, person.id)
                    await self.routine_engine.check_device_offline(session, person, now)
                with get_session() as session:
                    person = session.get(Person, person.id)
                    await self.routine_engine.check_activity_trend(session, person, now)
            except Exception:  # noqa: BLE001
                logger.exception("Routine-Check fuer Person %s fehlgeschlagen", person.id)

        try:
            with get_session() as session:
                await self.routine_engine.maybe_send_weekly_report(session, now)
        except Exception:  # noqa: BLE001
            logger.exception("Wochenbericht-Check fehlgeschlagen")

    async def _run_escalation_checks(self) -> None:
        now = datetime.now()
        try:
            with get_session() as session:
                await self.escalation_engine.check_pending_escalations(session, now)
        except Exception:  # noqa: BLE001
            logger.exception("Eskalations-Check fehlgeschlagen")

    async def _check_backend_health(self) -> None:
        """Watchdog fuer die Sensor-ANBINDUNG selbst (nicht fuer die
        beobachtete Person): meldet, wenn ein ganzes Backend seit Stunden
        gar keine Events mehr schickt - z.B. weil die HA-WebSocket-
        Verbindung haengt oder der MQTT-Broker nicht erreichbar ist. Das
        ist die Absicherung dagegen, dass 'keine Alerts' still faelschlich
        als 'alles in Ordnung' verstanden wird, obwohl in Wahrheit gar
        keine Daten mehr ankommen."""
        threshold = timedelta(hours=self.settings.backend_silence_alert_hours)
        now = datetime.now()

        for backend in self.backends:
            with get_session() as session:
                has_devices = session.exec(
                    select(Device).where(
                        Device.backend == BackendType(backend.name), Device.enabled == True  # noqa: E712
                    )
                ).first() is not None

            if not has_devices:
                continue  # kein Geraet auf diesem Backend konfiguriert -> Stille ist erwartbar

            last = self.last_event_at.get(backend.name)
            if last is None:
                continue
            if now - last <= threshold:
                continue
            if self._backend_down_alerted.get(backend.name):
                continue  # fuer diesen Ausfall schon einmal alarmiert

            self._backend_down_alerted[backend.name] = True
            logger.warning(
                "Backend '%s' seit %s ohne Events (> %sh)",
                backend.name, last.isoformat(), self.settings.backend_silence_alert_hours,
            )
            try:
                await self.routine_engine.notifier.send(
                    f"Achtung: Backend '{backend.name}' hat seit {last.strftime('%d.%m. %H:%M')} Uhr "
                    f"keine Sensordaten mehr gesendet (> {self.settings.backend_silence_alert_hours}h). "
                    "Moeglicherweise ist die Verbindung zu Home Assistant/MQTT unterbrochen - bitte pruefen. "
                    "(Das ist ein Technik-Hinweis, kein Alarm ueber die betreute Person.)"
                )
            except Exception:  # noqa: BLE001
                logger.exception("Watchdog-Benachrichtigung fuer '%s' fehlgeschlagen", backend.name)
