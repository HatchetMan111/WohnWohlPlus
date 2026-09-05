import logging
import secrets
import socket
from datetime import datetime, timedelta

from sqlmodel import Session, select

from app.adapters import HomeAssistantBackend, MqttBackend
from app.core.config import Settings
from app.models import (
    BackendType,
    Device,
    EmergencyContact,
    EscalationEvent,
    EscalationLogEntry,
    EscalationStatus,
    Person,
)
from app.services.notifier import Notifier

logger = logging.getLogger("wohnwohlplus.escalation_engine")


class EscalationEngine:
    """State Machine fuer die Sturz-Notruf-Eskalationskette (Feature 2):

    Sturz erkannt -> Licht an + Durchsage (best effort) -> Kontakt 1
    benachrichtigen -> Timeout ohne Bestaetigung -> Kontakt 2 -> ... ->
    alle Kontakte erschoepft -> Smart Lock entriegeln (nur falls
    konfiguriert) -> alle Kontakte final informieren.

    Jede Aktion wird in EscalationLogEntry protokolliert (Audit-Trail).
    Bewusst zustandslos zwischen Aufrufen - der komplette Zustand liegt
    in EscalationEvent/EscalationLogEntry in der DB, damit ein
    Dienst-Neustart mitten in einer laufenden Eskalation nichts verliert."""

    def __init__(self, settings: Settings, notifier: Notifier):
        self.settings = settings
        self.notifier = notifier

    def _base_url(self) -> str:
        if self.settings.public_base_url:
            return self.settings.public_base_url.rstrip("/")
        try:
            ip = socket.gethostbyname(socket.gethostname())
        except OSError:
            ip = "127.0.0.1"
        return f"http://{ip}:{self.settings.web_port}"

    def _build_backend_for(self, backend_type: BackendType):
        if backend_type == BackendType.HOME_ASSISTANT:
            if not self.settings.ha_base_url or not self.settings.ha_token:
                return None
            return HomeAssistantBackend(self.settings.ha_base_url, self.settings.ha_token)
        if backend_type == BackendType.MQTT:
            if not self.settings.mqtt_host:
                return None
            return MqttBackend(
                host=self.settings.mqtt_host, port=self.settings.mqtt_port,
                username=self.settings.mqtt_username, password=self.settings.mqtt_password,
                topic_prefix=self.settings.mqtt_topic_prefix,
            )
        return None

    def _log(self, session: Session, event: EscalationEvent, message: str) -> None:
        entry = EscalationLogEntry(event_id=event.id, message=message)
        session.add(entry)
        session.commit()
        logger.info("[Eskalation %s] %s", event.id, message)

    # ---------- Ausloesen ----------

    async def handle_fall_event(
        self, session: Session, person: Person, device: Device, now: datetime,
        is_test: bool = False,
    ) -> None:
        if not is_test and not person.escalation_enabled:
            logger.info(
                "Sturz-Event von Geraet %s fuer %s erkannt, aber Eskalation ist deaktiviert - "
                "sende normale Warnung statt Eskalationskette.", device.id, person.name,
            )
            try:
                await self.notifier.send(
                    f"{person.name}: Moeglicher Sturz erkannt ({device.name}, {device.room}). "
                    "Automatische Eskalation ist fuer diese Person NICHT aktiviert - "
                    "bitte sofort persoenlich nachschauen oder anrufen."
                )
            except Exception:  # noqa: BLE001
                logger.exception("Sturz-Warnung (ohne Eskalation) konnte nicht gesendet werden")
            return

        existing = session.exec(
            select(EscalationEvent).where(
                EscalationEvent.person_id == person.id,
                EscalationEvent.status == EscalationStatus.ACTIVE,
            )
        ).first()
        if existing is not None:
            logger.info(
                "Weiteres Sturz-Event fuer %s waehrend laufender Eskalation %s ignoriert",
                person.name, existing.id,
            )
            return

        event = EscalationEvent(
            person_id=person.id, device_id=device.id,
            confirm_token=secrets.token_urlsafe(24),
            is_test=is_test,
        )
        session.add(event)
        session.commit()
        session.refresh(event)

        prefix = "TEST-ALARM: " if is_test else ""
        self._log(session, event, f"{prefix}Sturz erkannt ({device.name}, {device.room}).")

        await self._trigger_immediate_actions(session, event, person, device)
        await self._notify_next_contact(session, event, person)

    async def _trigger_immediate_actions(
        self, session: Session, event: EscalationEvent, person: Person, device: Device
    ) -> None:
        """Licht an + optionale Durchsage - best effort: ein Fehler bei
        einer Aktion darf die Eskalation nicht stoppen, das Benachrichtigen
        der Kontakte ist wichtiger als eine einzelne Lampe."""
        backend = self._build_backend_for(device.backend)
        if backend is None:
            self._log(session, event, f"Kein Backend fuer Sofortmassnahmen verfuegbar ({device.backend.value}).")
            return

        try:
            await backend.connect()
        except Exception as exc:  # noqa: BLE001
            self._log(session, event, f"Verbindung fuer Sofortmassnahmen fehlgeschlagen: {exc}")
            return

        try:
            light_entities = [e.strip() for e in person.fall_light_entities.split(",") if e.strip()]
            for entity_id in light_entities:
                try:
                    await backend.call_service("light", "turn_on", entity_id)
                    self._log(session, event, f"Licht eingeschaltet: {entity_id}")
                except Exception as exc:  # noqa: BLE001
                    self._log(session, event, f"Licht einschalten fehlgeschlagen ({entity_id}): {exc}")

            if person.fall_announcement_service and person.fall_announcement_target:
                try:
                    domain, _, service = person.fall_announcement_service.partition(".")
                    await backend.call_service(
                        domain, service, person.fall_announcement_target,
                        message=person.fall_announcement_message,
                    )
                    self._log(session, event, "Durchsage ausgeloest.")
                except Exception as exc:  # noqa: BLE001
                    self._log(session, event, f"Durchsage fehlgeschlagen: {exc}")
        finally:
            try:
                await backend.disconnect()
            except Exception:  # noqa: BLE001
                pass

    # ---------- Kontaktkette ----------

    async def _notify_next_contact(
        self, session: Session, event: EscalationEvent, person: Person
    ) -> None:
        contacts = session.exec(
            select(EmergencyContact)
            .where(EmergencyContact.person_id == person.id, EmergencyContact.enabled == True)  # noqa: E712
            .order_by(EmergencyContact.priority)
        ).all()

        if event.current_contact_index >= len(contacts):
            await self._exhaust_escalation(session, event, person)
            return

        contact = contacts[event.current_contact_index]
        link = f"{self._base_url()}/emergency/{event.id}?token={event.confirm_token}"
        prefix = "🧪 TEST-ALARM (kein echter Notfall)\n" if event.is_test else "NOTFALL: "
        body = (
            f"Moeglicher Sturz erkannt bei {person.name}.\n"
            f"Bitte sofort pruefen und hier bestaetigen: {link}\n"
            f"Ohne Bestaetigung wird nach {person.fall_stage_timeout_minutes} Minuten "
            "der naechste Kontakt informiert."
        )
        message = prefix + body
        try:
            await self.notifier.send_to(contact.telegram_chat_id, message)
            self._log(session, event, f"Kontakt benachrichtigt: {contact.name}")
        except Exception as exc:  # noqa: BLE001
            self._log(session, event, f"Benachrichtigung an {contact.name} fehlgeschlagen: {exc}")

        event.next_check_at = datetime.now() + timedelta(minutes=person.fall_stage_timeout_minutes)
        session.add(event)
        session.commit()

    async def check_pending_escalations(self, session: Session, now: datetime) -> None:
        """Vom Scheduler minuetlich aufgerufen: findet aktive Eskalationen,
        deren aktuelle Stufe ohne Reaktion abgelaufen ist, und eskaliert
        zum naechsten Kontakt."""
        pending = session.exec(
            select(EscalationEvent).where(
                EscalationEvent.status == EscalationStatus.ACTIVE,
                EscalationEvent.next_check_at != None,  # noqa: E711
                EscalationEvent.next_check_at <= now,
            )
        ).all()

        for event in pending:
            person = session.get(Person, event.person_id)
            if person is None:
                continue
            event.current_contact_index += 1
            session.add(event)
            session.commit()
            self._log(session, event, "Keine Bestaetigung erhalten, eskaliere zum naechsten Kontakt.")
            await self._notify_next_contact(session, event, person)

    async def _exhaust_escalation(
        self, session: Session, event: EscalationEvent, person: Person
    ) -> None:
        """Alle Kontakte ohne Bestaetigung durchlaufen. Entriegelt die Tuer
        NUR, wenn explizit ein Lock konfiguriert ist (sicherer Default:
        ohne Konfiguration passiert nichts Physisches von selbst) UND es
        sich NICHT um einen Test-Alarm handelt - ein Test darf niemals
        eine echte physische Aktion wie eine Tuer-Entriegelung ausloesen,
        selbst wenn ein Lock konfiguriert ist."""
        device = session.get(Device, event.device_id)

        if event.is_test:
            if person.fall_lock_entity:
                self._log(
                    session, event,
                    "TEST-ALARM abgeschlossen - Kontaktliste erschoepft. In einem echten Notfall "
                    f"waere jetzt die Tuer entriegelt worden ({person.fall_lock_entity}). "
                    "Bei einem Test wird NIE wirklich entriegelt.",
                )
            else:
                self._log(session, event, "TEST-ALARM abgeschlossen - Kontaktliste erschoepft.")
            event.status = EscalationStatus.EXHAUSTED
        elif person.fall_lock_entity and device is not None:
            backend = self._build_backend_for(device.backend)
            if backend is not None:
                try:
                    await backend.connect()
                    await backend.call_service("lock", "unlock", person.fall_lock_entity)
                    self._log(
                        session, event,
                        f"Alle Kontakte ohne Bestaetigung - Tuer entriegelt ({person.fall_lock_entity}).",
                    )
                    event.status = EscalationStatus.LOCK_OPENED
                except Exception as exc:  # noqa: BLE001
                    self._log(session, event, f"Tuer entriegeln fehlgeschlagen: {exc}")
                    event.status = EscalationStatus.EXHAUSTED
                finally:
                    try:
                        await backend.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
            else:
                self._log(session, event, "Kein Backend fuer Tuer-Entriegelung verfuegbar.")
                event.status = EscalationStatus.EXHAUSTED
        else:
            self._log(session, event, "Alle Kontakte ohne Bestaetigung. Kein Smart Lock konfiguriert.")
            event.status = EscalationStatus.EXHAUSTED

        event.resolved_at = datetime.now()
        event.next_check_at = None
        session.add(event)
        session.commit()

        if event.is_test:
            final_message = f"🧪 TEST-ALARM abgeschlossen fuer {person.name} - kein Kontakt hat bestaetigt."
        else:
            final_message = (
                f"WICHTIG: Bei {person.name} wurde ein Sturz erkannt, KEIN Kontakt hat bestaetigt."
            )
            if event.status == EscalationStatus.LOCK_OPENED:
                final_message += f" Die Tuer ({person.fall_lock_entity}) wurde fuer den Rettungsdienst entriegelt."
        await self._broadcast_to_all_contacts(session, person, final_message)

    # ---------- Bestaetigen / Abbrechen (oeffentliche Links) ----------

    async def confirm_event(
        self, session: Session, event_id: int, token: str, confirmed_by: str
    ) -> tuple[bool, str]:
        event = session.get(EscalationEvent, event_id)
        if event is None or not secrets.compare_digest(event.confirm_token, token):
            return False, "Ungueltiger oder abgelaufener Link."
        if event.status != EscalationStatus.ACTIVE:
            return False, "Diese Eskalation ist bereits abgeschlossen."

        event.status = EscalationStatus.CONFIRMED
        event.resolved_at = datetime.now()
        event.resolved_by = confirmed_by.strip() or "unbekannt"
        event.next_check_at = None
        session.add(event)
        session.commit()

        person = session.get(Person, event.person_id)
        self._log(session, event, f"Bestaetigt von {event.resolved_by}.")
        if person is not None:
            prefix = "🧪 TEST-ALARM bestaetigt: " if event.is_test else "Entwarnung: "
            await self._broadcast_to_all_contacts(
                session, person, f"{prefix}{event.resolved_by} kuemmert sich um {person.name}."
            )
        return True, "Bestaetigt - danke."

    async def cancel_event(self, session: Session, event_id: int, token: str) -> tuple[bool, str]:
        event = session.get(EscalationEvent, event_id)
        if event is None or not secrets.compare_digest(event.confirm_token, token):
            return False, "Ungueltiger oder abgelaufener Link."
        if event.status != EscalationStatus.ACTIVE:
            return False, "Diese Eskalation ist bereits abgeschlossen."

        event.status = EscalationStatus.CANCELLED
        event.resolved_at = datetime.now()
        event.resolved_by = "Fehlalarm"
        event.next_check_at = None
        session.add(event)
        session.commit()

        person = session.get(Person, event.person_id)
        self._log(session, event, "Als Fehlalarm abgebrochen.")
        if person is not None:
            if event.is_test:
                msg = f"🧪 TEST-ALARM für {person.name} abgebrochen."
            else:
                msg = f"Fehlalarm bei {person.name} - kein Grund zur Sorge."
            await self._broadcast_to_all_contacts(session, person, msg)
        return True, "Als Fehlalarm abgebrochen."

    async def _broadcast_to_all_contacts(
        self, session: Session, person: Person, message: str
    ) -> None:
        contacts = session.exec(
            select(EmergencyContact).where(
                EmergencyContact.person_id == person.id, EmergencyContact.enabled == True  # noqa: E712
            )
        ).all()
        for contact in contacts:
            try:
                await self.notifier.send_to(contact.telegram_chat_id, message)
            except Exception:  # noqa: BLE001
                logger.exception("Broadcast an %s fehlgeschlagen", contact.name)
        try:
            await self.notifier.send(message)
        except Exception:  # noqa: BLE001
            logger.exception("Allgemeiner Broadcast fehlgeschlagen")
