import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlmodel import Session, select

from app.core.config import Settings
from app.models import (
    Alert,
    AlertSeverity,
    AlertType,
    BaselineBucket,
    Device,
    DeviceKind,
    Person,
    Reading,
)
from app.services.notifier import Notifier

logger = logging.getLogger("wohnwohlplus.routine_engine")

NIGHT_START_HOUR = 22  # 22:00
NIGHT_END_HOUR = 6     # 06:00


def _day_type(dt: datetime) -> str:
    return "weekend" if dt.weekday() >= 5 else "weekday"


class RoutineEngine:
    """Kapselt die gesamte Logik von Feature 1 (Bewegungsprofile &
    Anomalie-Alerts). Bewusst zustandslos zwischen Aufrufen - der
    komplette Zustand liegt in der DB, damit ein Neustart des Dienstes
    keine gelernten Daten verliert und die Logik einfach testbar bleibt."""

    def __init__(self, settings: Settings, notifier: Notifier):
        self.settings = settings
        self.notifier = notifier

    # ---------- Ingestion ----------

    def record_event(self, session: Session, device: Device, state: str, occurred_at: datetime) -> None:
        """Speichert ein rohes Reading und aktualisiert bei Bewegungs-
        artigen States (on/open/detected/...) sofort den passenden
        Baseline-Bucket. Nicht-Bewegungs-States (off/closed) werden zwar
        gespeichert, fliessen aber nicht in die Aktivitaets-Baseline ein -
        sonst wuerde jeder Sensor "immer aktiv" erscheinen."""
        reading = Reading(device_id=device.id, state=state, occurred_at=occurred_at)
        session.add(reading)

        device.last_seen_at = occurred_at.isoformat()
        session.add(device)

        if device.person_id and self._is_active_state(state):
            self._touch_baseline(session, device.person_id, occurred_at)

        session.commit()

    @staticmethod
    def _is_active_state(state: str) -> bool:
        return state.lower() in {"on", "open", "detected", "true", "1", "occupied"}

    def _touch_baseline(self, session: Session, person_id: int, occurred_at: datetime) -> None:
        day_type = _day_type(occurred_at)
        hour = occurred_at.hour

        bucket = session.exec(
            select(BaselineBucket).where(
                BaselineBucket.person_id == person_id,
                BaselineBucket.day_type == day_type,
                BaselineBucket.hour == hour,
            )
        ).first()

        if bucket is None:
            bucket = BaselineBucket(
                person_id=person_id, day_type=day_type, hour=hour,
                observed_days=1, active_days=1,
            )
            session.add(bucket)
            return

        # "observed_days"/"active_days" sind bewusst grobe Zaehler statt
        # einer exakten Tages-Deduplizierung - fuer die Fruehwarnfunktion
        # reicht eine ueber Wochen stabile Wahrscheinlichkeit, exakte
        # Tagesgrenzen wuerden die Logik ohne echten Nutzen verkomplizieren.
        bucket.active_days += 1
        if bucket.active_days > bucket.observed_days:
            bucket.observed_days = bucket.active_days
        session.add(bucket)

    # ---------- Checks (werden vom Scheduler periodisch aufgerufen) ----------

    async def check_morning_activity(self, session: Session, person: Person, now: datetime) -> None:
        """Prueft, ob eine Person, fuer die morgendliche Aktivitaet
        erwartet wird, bereits aktiv war. Loest hoechstens einmal pro Tag
        einen Alert aus (siehe _alert_already_sent_today)."""
        wake_dt = now.replace(
            hour=person.expected_wake_time.hour,
            minute=person.expected_wake_time.minute,
            second=0, microsecond=0,
        )
        check_at = wake_dt + timedelta(minutes=person.wake_check_tolerance_minutes)
        if now < check_at:
            return  # Toleranzfenster noch nicht abgelaufen

        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        activity = self._activity_since(session, person.id, day_start, now)
        if activity:
            return  # alles gut, keine Warnung noetig

        if self._alert_already_sent_today(session, person.id, AlertType.NO_MORNING_ACTIVITY, now):
            return

        message = (
            f"{person.name}: Seit Mitternacht wurde keine Aktivitaet erkannt "
            f"(erwartet ca. {person.expected_wake_time.strftime('%H:%M')} Uhr). "
            "Das ist eine automatische Musterauswertung, keine Diagnose - "
            "bitte persoenlich nachschauen oder anrufen."
        )
        await self._raise_alert(
            session, person, AlertType.NO_MORNING_ACTIVITY, AlertSeverity.WARNING, message
        )

    async def check_night_bathroom_frequency(self, session: Session, person: Person, now: datetime) -> None:
        """Laeuft sinnvollerweise morgens (z.B. 07:00-10:00): zaehlt
        Bad-Bewegungen der letzten Nacht und vergleicht mit dem 7-Tage-
        Schnitt. Ausdruecklich als Fruehwarnung formuliert, nicht als
        Diagnose - das System kennt die Ursache nicht."""
        last_night_start, last_night_end = self._last_night_window(now)
        count = self._bathroom_events_in_window(session, person.id, last_night_start, last_night_end)

        avg = self._average_bathroom_count(session, person.id, now, days=7, exclude_last_night=True)

        threshold_met = count >= person.night_bathroom_alert_min_count and (
            avg == 0 or count >= avg * person.night_bathroom_alert_factor
        )
        if not threshold_met:
            return

        if self._alert_already_sent_today(session, person.id, AlertType.NIGHT_BATHROOM_FREQUENCY, now):
            return

        message = (
            f"{person.name}: Letzte Nacht {count}x Bad-Bewegung erkannt "
            f"(Schnitt der letzten 7 Naechte: {avg:.1f}x). Auffaellig haeufige "
            "naechtliche Aktivitaet kann ein frueher Hinweis auf gesundheitliche "
            "Veraenderungen sein (z.B. Harnwegsinfekt) - dies ist keine Diagnose. "
            "Bei Unsicherheit bitte Hausarzt oder Pflegedienst kontaktieren."
        )
        await self._raise_alert(
            session, person, AlertType.NIGHT_BATHROOM_FREQUENCY, AlertSeverity.INFO, message
        )

    async def check_device_offline(self, session: Session, person: Person, now: datetime) -> None:
        """Prueft pro Geraet, ob seit laengerer Zeit gar kein Signal mehr
        angekommen ist (Batterie leer, WLAN/Zigbee-Verbindung verloren).
        Bewusst getrennt von check_morning_activity: dort geht es darum, ob
        die PERSON aktiv war, hier darum, ob der SENSOR selbst noch
        funktioniert - beides kann unabhaengig voneinander ausfallen, und
        ein stiller Sensor darf nicht als 'alles ruhig' missverstanden
        werden."""
        devices = session.exec(
            select(Device).where(Device.person_id == person.id, Device.enabled == True)  # noqa: E712
        ).all()
        threshold = timedelta(hours=self.settings.device_offline_hours)

        for device in devices:
            if device.last_seen_at:
                reference = datetime.fromisoformat(device.last_seen_at)
            else:
                # Noch nie ein Signal erhalten - erst nach Ablauf der
                # Offline-Schwelle seit Anlage als auffaellig werten, sonst
                # wuerde jedes frisch eingerichtete Geraet sofort alarmieren.
                reference = datetime.fromisoformat(device.created_at)

            if now - reference <= threshold:
                continue

            if self._device_offline_alert_already_sent(session, device.id, now):
                continue

            message = (
                f"{device.name} ({device.room}, {person.name}) hat seit "
                f"{reference.strftime('%d.%m. %H:%M')} Uhr kein Signal mehr gesendet "
                f"(> {self.settings.device_offline_hours}h). Batterie und Verbindung pruefen."
            )
            await self._raise_alert(
                session, person, AlertType.DEVICE_OFFLINE, AlertSeverity.WARNING, message,
                device_id=device.id,
            )

    # ---------- interne Hilfsfunktionen ----------

    def _activity_since(self, session: Session, person_id: int, start: datetime, end: datetime) -> bool:
        device_ids = session.exec(
            select(Device.id).where(Device.person_id == person_id, Device.enabled == True)  # noqa: E712
        ).all()
        if not device_ids:
            return True  # keine Geraete konfiguriert -> nichts zu warnen, vermeidet False Positives

        result = session.exec(
            select(Reading).where(
                Reading.device_id.in_(device_ids),
                Reading.occurred_at >= start,
                Reading.occurred_at <= end,
            ).limit(1)
        ).first()
        return result is not None

    def _last_night_window(self, now: datetime) -> tuple[datetime, datetime]:
        today_2200 = now.replace(hour=NIGHT_START_HOUR, minute=0, second=0, microsecond=0)
        start = today_2200 - timedelta(days=1)
        end = now.replace(hour=NIGHT_END_HOUR, minute=0, second=0, microsecond=0)
        return start, end

    def _bathroom_events_in_window(
        self, session: Session, person_id: int, start: datetime, end: datetime
    ) -> int:
        device_ids = session.exec(
            select(Device.id).where(
                Device.person_id == person_id,
                Device.kind == DeviceKind.BATHROOM_MOTION,
                Device.enabled == True,  # noqa: E712
            )
        ).all()
        if not device_ids:
            return 0
        readings = session.exec(
            select(Reading).where(
                Reading.device_id.in_(device_ids),
                Reading.occurred_at >= start,
                Reading.occurred_at <= end,
            )
        ).all()
        return sum(1 for r in readings if self._is_active_state(r.state))

    def _average_bathroom_count(
        self, session: Session, person_id: int, now: datetime, days: int, exclude_last_night: bool
    ) -> float:
        counts = []
        offset_start = 2 if exclude_last_night else 1
        for i in range(offset_start, days + offset_start):
            night_end = now.replace(hour=NIGHT_END_HOUR, minute=0, second=0, microsecond=0) - timedelta(days=i - 1)
            night_start = night_end.replace(hour=NIGHT_START_HOUR) - timedelta(days=1)
            counts.append(self._bathroom_events_in_window(session, person_id, night_start, night_end))
        return sum(counts) / len(counts) if counts else 0.0

    def _alert_already_sent_today(
        self, session: Session, person_id: int, alert_type: AlertType, now: datetime
    ) -> bool:
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        existing = session.exec(
            select(Alert).where(
                Alert.person_id == person_id,
                Alert.type == alert_type,
                Alert.created_at >= day_start,
            ).limit(1)
        ).first()
        return existing is not None

    def _device_offline_alert_already_sent(
        self, session: Session, device_id: int, now: datetime
    ) -> bool:
        """Wie _alert_already_sent_today, aber pro Geraet statt pro Person -
        sonst wuerde beim zweiten offline gegangenen Geraet derselben Person
        am selben Tag faelschlich gar kein Alert mehr ausgeloest."""
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        existing = session.exec(
            select(Alert).where(
                Alert.device_id == device_id,
                Alert.type == AlertType.DEVICE_OFFLINE,
                Alert.created_at >= day_start,
            ).limit(1)
        ).first()
        return existing is not None

    async def _raise_alert(
        self, session: Session, person: Person, alert_type: AlertType,
        severity: AlertSeverity, message: str, device_id: Optional[int] = None,
    ) -> None:
        alert = Alert(
            person_id=person.id, type=alert_type, severity=severity,
            message=message, device_id=device_id,
        )
        session.add(alert)
        session.commit()
        session.refresh(alert)

        logger.info("Alert erzeugt fuer %s: %s", person.name, alert_type.value)
        try:
            await self.notifier.send(message)
            alert.notified = True
            session.add(alert)
            session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.error("Benachrichtigung fuer Alert %s fehlgeschlagen: %s", alert.id, exc)
