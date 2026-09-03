import asyncio
from datetime import datetime, timedelta

import pytest
from sqlmodel import SQLModel, Session, create_engine

from app.core.config import Settings
from app.core.scheduler import CareOsRuntime
from app.models import BackendType, Device, DeviceKind, Person
from app.services.escalation_engine import EscalationEngine
from app.services.notifier import Notifier
from app.services.routine_engine import RoutineEngine


class RecordingNotifier(Notifier):
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, message: str) -> None:
        self.sent.append(message)


class _FakeBackend:
    def __init__(self, name):
        self.name = name


@pytest.fixture
def db_engine(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)

    # CareOsRuntime._check_backend_health nutzt intern get_session() aus
    # app.core.db - fuer den Test auf die In-Memory-Engine umbiegen.
    import app.core.db as db_module

    monkeypatch.setattr(db_module, "engine", engine)
    return engine


def make_runtime(notifier, backend_silence_alert_hours=12):
    settings = Settings(backend_silence_alert_hours=backend_silence_alert_hours)
    routine_engine = RoutineEngine(settings, notifier)
    escalation_engine = EscalationEngine(settings, notifier)
    return CareOsRuntime(settings, routine_engine, escalation_engine)


def _add_person_with_device(db_engine, backend=BackendType.HOME_ASSISTANT):
    with Session(db_engine) as session:
        person = Person(name="Test")
        session.add(person)
        session.commit()
        session.refresh(person)
        device = Device(
            person_id=person.id, name="Flur", room="Flur", kind=DeviceKind.MOTION,
            backend=backend, external_id="binary_sensor.flur",
        )
        session.add(device)
        session.commit()
    return person


def test_backend_health_alerts_after_silence(db_engine):
    _add_person_with_device(db_engine)

    notifier = RecordingNotifier()
    runtime = make_runtime(notifier, backend_silence_alert_hours=12)
    runtime.backends = [_FakeBackend("home_assistant")]
    runtime.last_event_at["home_assistant"] = datetime.now() - timedelta(hours=13)
    runtime._backend_down_alerted["home_assistant"] = False

    asyncio.run(runtime._check_backend_health())

    assert len(notifier.sent) == 1
    assert "home_assistant" in notifier.sent[0]
    assert runtime._backend_down_alerted["home_assistant"] is True


def test_backend_health_no_alert_within_threshold(db_engine):
    _add_person_with_device(db_engine)

    notifier = RecordingNotifier()
    runtime = make_runtime(notifier, backend_silence_alert_hours=12)
    runtime.backends = [_FakeBackend("home_assistant")]
    runtime.last_event_at["home_assistant"] = datetime.now() - timedelta(hours=2)
    runtime._backend_down_alerted["home_assistant"] = False

    asyncio.run(runtime._check_backend_health())

    assert len(notifier.sent) == 0


def test_backend_health_no_alert_without_configured_devices(db_engine):
    """Kein Geraet auf diesem Backend konfiguriert -> Stille ist erwartbar,
    kein Fehlalarm."""
    notifier = RecordingNotifier()
    runtime = make_runtime(notifier, backend_silence_alert_hours=12)
    runtime.backends = [_FakeBackend("mqtt")]
    runtime.last_event_at["mqtt"] = datetime.now() - timedelta(hours=100)
    runtime._backend_down_alerted["mqtt"] = False

    asyncio.run(runtime._check_backend_health())

    assert len(notifier.sent) == 0


def test_backend_health_does_not_spam_repeated_checks(db_engine):
    _add_person_with_device(db_engine)

    notifier = RecordingNotifier()
    runtime = make_runtime(notifier, backend_silence_alert_hours=12)
    runtime.backends = [_FakeBackend("home_assistant")]
    runtime.last_event_at["home_assistant"] = datetime.now() - timedelta(hours=20)
    runtime._backend_down_alerted["home_assistant"] = False

    asyncio.run(runtime._check_backend_health())
    asyncio.run(runtime._check_backend_health())
    asyncio.run(runtime._check_backend_health())

    assert len(notifier.sent) == 1  # nicht bei jedem der 3 Laeufe erneut


def test_event_handler_sends_recovery_notice_after_outage():
    notifier = RecordingNotifier()
    runtime = make_runtime(notifier)
    runtime._backend_down_alerted["home_assistant"] = True

    async def noop(event):
        return None

    runtime._on_sensor_event = noop
    handler = runtime._make_event_handler("home_assistant")

    from app.adapters.base import SensorEvent
    event = SensorEvent(external_id="binary_sensor.flur", state="on", occurred_at=datetime.now())
    asyncio.run(handler(event))

    assert runtime._backend_down_alerted["home_assistant"] is False
    assert len(notifier.sent) == 1
    assert "Entwarnung" in notifier.sent[0]
