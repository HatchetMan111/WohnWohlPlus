import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlmodel import Session, select

from app.adapters.base import is_active_state
from app.core.config import Settings
from app.models import (
    Alert,
    AlertSeverity,
    AlertType,
    AppSetting,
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

        if device.person_id and is_active_state(state):
            self._touch_baseline(session, device.person_id, occurred_at)

        session.commit()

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

    async def check_activity_trend(self, session: Session, person: Person, now: datetime) -> None:
        """Vergleicht die durchschnittliche Tagesaktivitaet der letzten
        trend_recent_days Tage mit den trend_baseline_days Tagen davor.
        Bewusst getrennt von check_morning_activity: dort geht es um
        einen akuten Ausfall AN EINEM Tag, hier um einen langsamen
        Rueckgang UEBER WOCHEN (z.B. beginnende Gebrechlichkeit) - ein
        Muster, das die Tages-Checks systematisch nicht erkennen koennen,
        weil jeder einzelne Tag fuer sich noch 'normal genug' aussehen kann."""
        device_ids = session.exec(
            select(Device.id).where(Device.person_id == person.id, Device.enabled == True)  # noqa: E712
        ).all()
        if not device_ids:
            return

        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        window_start = today_start - timedelta(
            days=self.settings.trend_recent_days + self.settings.trend_baseline_days
        )
        readings = session.exec(
            select(Reading).where(
                Reading.device_id.in_(device_ids),
                Reading.occurred_at >= window_start,
                Reading.occurred_at < today_start,  # heute ausschliessen (noch unvollstaendiger Tag)
            )
        ).all()

        daily_counts: dict = {}
        for r in readings:
            if not is_active_state(r.state):
                continue
            day = r.occurred_at.date()
            daily_counts[day] = daily_counts.get(day, 0) + 1

        recent_days = [(today_start - timedelta(days=i)).date() for i in range(1, self.settings.trend_recent_days + 1)]
        baseline_days = [
            (today_start - timedelta(days=i)).date()
            for i in range(
                self.settings.trend_recent_days + 1,
                self.settings.trend_recent_days + self.settings.trend_baseline_days + 1,
            )
        ]

        recent_avg = sum(daily_counts.get(d, 0) for d in recent_days) / len(recent_days)
        baseline_avg = sum(daily_counts.get(d, 0) for d in baseline_days) / len(baseline_days)

        if baseline_avg < self.settings.trend_min_baseline_avg:
            return  # zu wenig Basisdaten fuer eine sinnvolle Aussage

        if recent_avg >= baseline_avg * self.settings.trend_decline_factor:
            return  # kein deutlicher Rueckgang

        if self._alert_already_sent_recently(session, person.id, AlertType.GENERAL_INACTIVITY, now, within_days=7):
            return

        message = (
            f"{person.name}: Die Aktivität hat sich in den letzten {self.settings.trend_recent_days} Tagen "
            f"deutlich verringert (Schnitt {recent_avg:.1f}/Tag) gegenüber den "
            f"{self.settings.trend_baseline_days} Tagen davor (Schnitt {baseline_avg:.1f}/Tag). "
            "Das ist eine statistische Beobachtung, keine Diagnose - kann aber ein früher Hinweis "
            "auf eine gesundheitliche Veränderung sein. Ein Gespräch oder Arztbesuch könnte sinnvoll sein."
        )
        await self._raise_alert(session, person, AlertType.GENERAL_INACTIVITY, AlertSeverity.INFO, message)

    async def maybe_send_weekly_report(self, session: Session, now: datetime) -> None:
        """Verschickt hoechstens einmal pro Woche einen zusammenfassenden
        Ueberblick - bewusst beruhigend formuliert statt nur reaktiv bei
        Alarmen zu melden: 'diese Woche war alles wie erwartet' baut auf
        Dauer mehr Vertrauen auf als Alarm-Stille, die man auch als
        'App tot?' missverstehen koennte (siehe dazu auch den separaten
        Backend-Watchdog)."""
        setting = session.get(AppSetting, "last_weekly_report_sent_at")
        if setting is not None:
            last_sent = datetime.fromisoformat(setting.value)
            if (now - last_sent).days < 7:
                return

        people = session.exec(select(Person).where(Person.active == True)).all()  # noqa: E712
        if not people:
            return  # niemand angelegt - nichts zu berichten

        report = self._build_weekly_report(session, people, now)
        try:
            await self.notifier.send(report)
        except Exception:  # noqa: BLE001
            logger.exception("Wochenbericht konnte nicht versendet werden - Versuch beim naechsten Check")
            return  # NICHT als gesendet vermerken, damit es beim naechsten Lauf erneut versucht wird

        if setting is None:
            session.add(AppSetting(key="last_weekly_report_sent_at", value=now.isoformat()))
        else:
            setting.value = now.isoformat()
            session.add(setting)
        session.commit()

    def _build_weekly_report(self, session: Session, people: list[Person], now: datetime) -> str:
        week_start = now - timedelta(days=7)
        lines = [f"📅 Wochenüberblick ({week_start.strftime('%d.%m.')}–{now.strftime('%d.%m.')})"]

        for person in people:
            alerts = session.exec(
                select(Alert).where(Alert.person_id == person.id, Alert.created_at >= week_start)
            ).all()
            if not alerts:
                lines.append(f"\n{person.name}: Alles wie erwartet, keine besonderen Hinweise diese Woche.")
                continue

            by_type: dict[AlertType, int] = {}
            for a in alerts:
                by_type[a.type] = by_type.get(a.type, 0) + 1
            summary = ", ".join(f"{count}x {t.value}" for t, count in by_type.items())
            lines.append(f"\n{person.name}: {len(alerts)} Hinweis(e) diese Woche ({summary}).")

        lines.append(
            "\nAutomatische Zusammenfassung, keine medizinische Einschätzung - "
            "bei Unsicherheit persönlich nachfragen."
        )
        return "\n".join(lines)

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
        return sum(1 for r in readings if is_active_state(r.state))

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

    def _alert_already_sent_recently(
        self, session: Session, person_id: int, alert_type: AlertType, now: datetime, within_days: int
    ) -> bool:
        """Wie _alert_already_sent_today, aber mit rollierendem
        Tage-Fenster statt Kalendertag-Grenze - fuer Alerts wie den
        Trend-Rueckgang, die sich naturgemaess langsam aendern und nicht
        taeglich neu gemeldet werden sollen."""
        cutoff = now - timedelta(days=within_days)
        existing = session.exec(
            select(Alert).where(
                Alert.person_id == person_id,
                Alert.type == alert_type,
                Alert.created_at >= cutoff,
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
