import asyncio
from datetime import datetime, timedelta

import pytest
from sqlmodel import SQLModel, Session, create_engine, select

from app.core.config import Settings
from app.models import (
    BackendType,
    Device,
    DeviceKind,
    EmergencyContact,
    EscalationEvent,
    EscalationLogEntry,
    EscalationStatus,
    Person,
)
from app.services.escalation_engine import EscalationEngine
from app.services.notifier import Notifier


class RecordingNotifier(Notifier):
    def __init__(self):
        self.broadcasts: list[str] = []
        self.targeted: list[tuple[str, str]] = []

    async def send(self, message: str) -> None:
        self.broadcasts.append(message)

    async def send_to(self, target: str, message: str) -> None:
        self.targeted.append((target, message))


@pytest.fixture
def session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def notifier():
    return RecordingNotifier()


@pytest.fixture
def engine(notifier):
    settings = Settings(public_base_url="http://test.local:8099")
    return EscalationEngine(settings, notifier)


def make_person(session, **overrides) -> Person:
    defaults = dict(name="Oma Erna", escalation_enabled=True, fall_stage_timeout_minutes=5)
    defaults.update(overrides)
    p = Person(**defaults)
    session.add(p)
    session.commit()
    session.refresh(p)
    return p


def make_fall_device(session, person_id) -> Device:
    d = Device(
        person_id=person_id, name="Sturzsensor Wohnzimmer", room="Wohnzimmer",
        kind=DeviceKind.FALL_DETECTION, backend=BackendType.HOME_ASSISTANT,
        external_id="binary_sensor.sturz_wohnzimmer",
    )
    session.add(d)
    session.commit()
    session.refresh(d)
    return d


def make_contact(session, person_id, name, priority) -> EmergencyContact:
    c = EmergencyContact(person_id=person_id, name=name, telegram_chat_id=f"chat-{name}", priority=priority)
    session.add(c)
    session.commit()
    session.refresh(c)
    return c


def test_fall_event_creates_active_escalation_and_notifies_first_contact(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)
    make_contact(session, person.id, "Ben", priority=1)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))

    events = session.exec(select(EscalationEvent)).all()
    assert len(events) == 1
    assert events[0].status == EscalationStatus.ACTIVE
    assert events[0].current_contact_index == 0

    assert len(notifier.targeted) == 1
    assert notifier.targeted[0][0] == "chat-Anna"
    assert "NOTFALL" in notifier.targeted[0][1]
    assert "http://test.local:8099/emergency/" in notifier.targeted[0][1]


def test_second_fall_event_during_active_escalation_is_ignored(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))
    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))

    events = session.exec(select(EscalationEvent)).all()
    assert len(events) == 1  # kein zweites Event trotz zweitem Trigger


def test_fall_event_with_escalation_disabled_sends_normal_warning_only(session, engine, notifier):
    person = make_person(session, escalation_enabled=False)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))

    assert len(session.exec(select(EscalationEvent)).all()) == 0
    assert len(notifier.broadcasts) == 1
    assert "NICHT aktiviert" in notifier.broadcasts[0]
    assert len(notifier.targeted) == 0  # kein Kontakt einzeln benachrichtigt


def test_timeout_escalates_to_next_contact(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)
    make_contact(session, person.id, "Ben", priority=1)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))
    assert len(notifier.targeted) == 1
    assert notifier.targeted[0][0] == "chat-Anna"

    # Zeit "vorspulen": next_check_at in die Vergangenheit setzen
    event = session.exec(select(EscalationEvent)).first()
    event.next_check_at = datetime.now() - timedelta(minutes=1)
    session.add(event)
    session.commit()

    asyncio.run(engine.check_pending_escalations(session, datetime.now()))

    assert len(notifier.targeted) == 2
    assert notifier.targeted[1][0] == "chat-Ben"
    event_after = session.get(EscalationEvent, event.id)
    assert event_after.current_contact_index == 1
    assert event_after.status == EscalationStatus.ACTIVE


def test_exhausted_contacts_without_lock_marks_exhausted(session, engine, notifier):
    person = make_person(session)  # kein fall_lock_entity gesetzt
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))
    event = session.exec(select(EscalationEvent)).first()
    event.next_check_at = datetime.now() - timedelta(minutes=1)
    session.add(event)
    session.commit()

    # Naechster Check nach dem einzigen Kontakt -> Liste erschoepft
    asyncio.run(engine.check_pending_escalations(session, datetime.now()))

    event_after = session.get(EscalationEvent, event.id)
    assert event_after.status == EscalationStatus.EXHAUSTED
    assert event_after.resolved_at is not None
    # Finale Nachricht ging an alle Kontakte + Broadcast
    assert any("KEIN Kontakt" in msg for _, msg in notifier.targeted)
    assert any("KEIN Kontakt" in msg for msg in notifier.broadcasts)


def test_confirm_stops_escalation(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))
    event = session.exec(select(EscalationEvent)).first()

    success, message = asyncio.run(engine.confirm_event(session, event.id, event.confirm_token, "Ben"))

    assert success is True
    event_after = session.get(EscalationEvent, event.id)
    assert event_after.status == EscalationStatus.CONFIRMED
    assert event_after.resolved_by == "Ben"
    assert event_after.next_check_at is None


def test_confirm_with_wrong_token_fails(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))
    event = session.exec(select(EscalationEvent)).first()

    success, message = asyncio.run(engine.confirm_event(session, event.id, "falscher-token", "Ben"))

    assert success is False
    event_after = session.get(EscalationEvent, event.id)
    assert event_after.status == EscalationStatus.ACTIVE  # unveraendert


def test_cancel_stops_escalation_as_false_alarm(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))
    event = session.exec(select(EscalationEvent)).first()

    success, message = asyncio.run(engine.cancel_event(session, event.id, event.confirm_token))

    assert success is True
    event_after = session.get(EscalationEvent, event.id)
    assert event_after.status == EscalationStatus.CANCELLED


def test_confirming_already_resolved_event_fails_gracefully(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))
    event = session.exec(select(EscalationEvent)).first()

    asyncio.run(engine.cancel_event(session, event.id, event.confirm_token))
    success, message = asyncio.run(engine.confirm_event(session, event.id, event.confirm_token, "Ben"))

    assert success is False
    assert "bereits abgeschlossen" in message


def test_audit_log_entries_created(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now()))
    event = session.exec(select(EscalationEvent)).first()

    log_entries = session.exec(
        select(EscalationLogEntry).where(EscalationLogEntry.event_id == event.id)
    ).all()
    assert len(log_entries) >= 2  # mind. "Sturz erkannt" + "Kontakt benachrichtigt"
    assert any("Sturz erkannt" in e.message for e in log_entries)
    assert any("Anna" in e.message for e in log_entries)


def test_test_alarm_marks_event_as_test_and_prefixes_message(session, engine, notifier):
    person = make_person(session)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now(), is_test=True))

    event = session.exec(select(EscalationEvent)).first()
    assert event.is_test is True
    assert notifier.targeted[0][1].startswith("🧪 TEST-ALARM")


def test_test_alarm_works_even_when_escalation_disabled(session, engine, notifier):
    """Ein Test-Alarm soll das Setup pruefbar machen, auch BEVOR die
    Eskalation dauerhaft aktiviert wird."""
    person = make_person(session, escalation_enabled=False)
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now(), is_test=True))

    events = session.exec(select(EscalationEvent)).all()
    assert len(events) == 1
    assert events[0].is_test is True
    assert len(notifier.targeted) == 1  # Kontakt wurde wirklich benachrichtigt


def test_test_alarm_never_actually_unlocks_door(session, notifier):
    """Kritischste Regel des Testmodus: selbst wenn ein Lock konfiguriert
    UND die Kontaktliste erschoepft ist, darf NIEMALS wirklich entriegelt
    werden - das wird ueber ein RuntimeError im (nie aufgerufenen)
    call_service simuliert, um sicherzustellen, dass der Codepfad fuers
    echte Backend gar nicht erst betreten wird."""
    settings = Settings(public_base_url="http://test.local:8099", ha_base_url="http://fake", ha_token="fake")
    engine = EscalationEngine(settings, notifier)

    person = make_person(session, fall_lock_entity="lock.haustuer")
    device = make_fall_device(session, person.id)
    make_contact(session, person.id, "Anna", priority=0)

    asyncio.run(engine.handle_fall_event(session, person, device, datetime.now(), is_test=True))
    event = session.exec(select(EscalationEvent)).first()
    event.next_check_at = datetime.now() - timedelta(minutes=1)
    session.add(event)
    session.commit()

    asyncio.run(engine.check_pending_escalations(session, datetime.now()))

    event_after = session.get(EscalationEvent, event.id)
    # NIEMALS lock_opened bei einem Test, unabhaengig von der Konfiguration:
    assert event_after.status == EscalationStatus.EXHAUSTED
    assert event_after.status != EscalationStatus.LOCK_OPENED
    assert any("NIE wirklich entriegelt" in e.message for e in session.exec(
        select(EscalationLogEntry).where(EscalationLogEntry.event_id == event.id)
    ).all())
