import asyncio
from datetime import datetime, time, timedelta

import pytest
from sqlmodel import SQLModel, Session, create_engine, select

from app.core.config import Settings
from app.models import Alert, AlertType, BackendType, Device, DeviceKind, Person
from app.services.notifier import NullNotifier
from app.services.routine_engine import RoutineEngine


@pytest.fixture
def session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def engine_and_notifier():
    settings = Settings()
    notifier = NullNotifier()
    return RoutineEngine(settings, notifier), notifier


def make_person(session, **overrides) -> Person:
    p = Person(name="Test Person", expected_wake_time=time(7, 0), **overrides)
    session.add(p)
    session.commit()
    session.refresh(p)
    return p


def make_device(session, person_id, kind=DeviceKind.MOTION, external_id="binary_sensor.test") -> Device:
    d = Device(
        person_id=person_id, name="Test-Sensor", room="Flur",
        kind=kind, backend=BackendType.HOME_ASSISTANT, external_id=external_id,
    )
    session.add(d)
    session.commit()
    session.refresh(d)
    return d


def test_record_event_creates_reading_and_baseline(session, engine_and_notifier):
    engine, _ = engine_and_notifier
    person = make_person(session)
    device = make_device(session, person.id)

    ts = datetime(2026, 8, 27, 8, 0)  # Donnerstag, 08:00
    engine.record_event(session, device, "on", ts)

    from app.models import BaselineBucket, Reading
    readings = session.exec(select(Reading)).all()
    assert len(readings) == 1
    assert readings[0].state == "on"

    buckets = session.exec(select(BaselineBucket)).all()
    assert len(buckets) == 1
    assert buckets[0].day_type == "weekday"
    assert buckets[0].hour == 8
    assert buckets[0].activity_probability == 1.0


def test_off_state_does_not_create_baseline_bucket(session, engine_and_notifier):
    engine, _ = engine_and_notifier
    person = make_person(session)
    device = make_device(session, person.id)

    engine.record_event(session, device, "off", datetime(2026, 8, 27, 8, 0))

    from app.models import BaselineBucket
    buckets = session.exec(select(BaselineBucket)).all()
    assert len(buckets) == 0


def test_morning_activity_alert_fires_when_no_activity(session, engine_and_notifier):
    engine, _ = engine_and_notifier
    person = make_person(session, wake_check_tolerance_minutes=60)
    # bewusst kein Device -> aber wir wollen den Fall "Geraet vorhanden,
    # aber keine Aktivitaet" pruefen:
    make_device(session, person.id)

    # 09:00 Uhr, Toleranzfenster (7:00+60min=8:00) ist abgelaufen, keine Readings vorhanden
    now = datetime(2026, 8, 27, 9, 0)
    asyncio.run(engine.check_morning_activity(session, person, now))

    alerts = session.exec(select(Alert).where(Alert.type == AlertType.NO_MORNING_ACTIVITY)).all()
    assert len(alerts) == 1
    assert "keine Aktivit" in alerts[0].message


def test_morning_activity_alert_not_fired_when_active(session, engine_and_notifier):
    engine, _ = engine_and_notifier
    person = make_person(session, wake_check_tolerance_minutes=60)
    device = make_device(session, person.id)

    engine.record_event(session, device, "on", datetime(2026, 8, 27, 7, 15))

    now = datetime(2026, 8, 27, 9, 0)
    asyncio.run(engine.check_morning_activity(session, person, now))

    alerts = session.exec(select(Alert).where(Alert.type == AlertType.NO_MORNING_ACTIVITY)).all()
    assert len(alerts) == 0


def test_morning_activity_alert_only_once_per_day(session, engine_and_notifier):
    engine, _ = engine_and_notifier
    person = make_person(session, wake_check_tolerance_minutes=60)
    make_device(session, person.id)

    now = datetime(2026, 8, 27, 9, 0)
    asyncio.run(engine.check_morning_activity(session, person, now))
    later = datetime(2026, 8, 27, 12, 0)
    asyncio.run(engine.check_morning_activity(session, person, later))

    alerts = session.exec(select(Alert).where(Alert.type == AlertType.NO_MORNING_ACTIVITY)).all()
    assert len(alerts) == 1  # kein Duplikat am selben Tag


def test_night_bathroom_frequency_alert_on_spike(session, engine_and_notifier):
    engine, _ = engine_and_notifier
    person = make_person(session, night_bathroom_alert_factor=2.0, night_bathroom_alert_min_count=3)
    device = make_device(session, person.id, kind=DeviceKind.BATHROOM_MOTION)

    now = datetime(2026, 8, 27, 8, 0)  # Auswertung am Morgen danach

    # Normale Vor-Naechte: 1x pro Nacht ueber 7 Tage
    for i in range(2, 9):
        night = now - timedelta(days=i - 1)
        night = night.replace(hour=23, minute=0)
        engine.record_event(session, device, "on", night)

    # Letzte Nacht: 5x -> deutlicher Ausreisser
    last_night = now.replace(hour=23, minute=0) - timedelta(days=1)
    for m in range(5):
        engine.record_event(session, device, "on", last_night + timedelta(minutes=m * 5))

    asyncio.run(engine.check_night_bathroom_frequency(session, person, now))

    alerts = session.exec(select(Alert).where(Alert.type == AlertType.NIGHT_BATHROOM_FREQUENCY)).all()
    assert len(alerts) == 1
    assert "keine Diagnose" in alerts[0].message


def test_night_bathroom_frequency_no_alert_when_normal(session, engine_and_notifier):
    engine, _ = engine_and_notifier
    person = make_person(session, night_bathroom_alert_factor=2.0, night_bathroom_alert_min_count=3)
    device = make_device(session, person.id, kind=DeviceKind.BATHROOM_MOTION)

    now = datetime(2026, 8, 27, 8, 0)
    for i in range(1, 9):
        night = (now - timedelta(days=i - 1)).replace(hour=23, minute=0)
        engine.record_event(session, device, "on", night)

    asyncio.run(engine.check_night_bathroom_frequency(session, person, now))

    alerts = session.exec(select(Alert).where(Alert.type == AlertType.NIGHT_BATHROOM_FREQUENCY)).all()
    assert len(alerts) == 0
