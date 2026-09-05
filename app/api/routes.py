import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlmodel import select

from app.adapters import HomeAssistantBackend, MqttBackend
from app.core.config import get_settings
from app.core.db import get_session
from app.core.security import hash_password, verify_password
from app.services.notifier import build_notifier
from app.models import (
    Alert,
    AppSetting,
    BackendType,
    BaselineBucket,
    Device,
    DeviceKind,
    EmergencyContact,
    EscalationEvent,
    EscalationStatus,
    Person,
)

logger = logging.getLogger("wohnwohlplus.api")

router = APIRouter()
templates = Jinja2Templates(directory="app/web/templates")


def _is_default_password(session) -> bool:
    row = session.get(AppSetting, "admin_password_is_default")
    return row is not None and row.value == "true"


@router.get("/healthz")
async def healthz():
    """Wird vom Install-Script nach dem Start abgefragt, um die
    Installation zu verifizieren."""
    return {"status": "ok", "app": "wohnwohlplus"}


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    with get_session() as session:
        people = session.exec(select(Person).where(Person.active == True)).all()  # noqa: E712
        cards = []
        for person in people:
            active_escalation = session.exec(
                select(EscalationEvent).where(
                    EscalationEvent.person_id == person.id,
                    EscalationEvent.status == EscalationStatus.ACTIVE,
                )
            ).first()
            open_alerts = session.exec(
                select(Alert)
                .where(Alert.person_id == person.id, Alert.acknowledged_at == None)  # noqa: E711
                .order_by(Alert.created_at.desc())
            ).all()
            device_count = len(
                session.exec(select(Device).where(Device.person_id == person.id)).all()
            )
            # Eine aktive Sturz-Eskalation ist immer dominant kritisch -
            # unabhaengig davon, was die normalen Alerts sagen.
            if active_escalation is not None:
                severity = "critical"
            elif any(a.severity == "critical" for a in open_alerts):
                severity = "critical"
            elif open_alerts:
                severity = "warning"
            else:
                severity = "ok"
            cards.append({
                "person": person,
                "open_alerts": open_alerts,
                "device_count": device_count,
                "severity": severity,
                "active_escalation": active_escalation,
            })
        is_default_password = _is_default_password(session)

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request, "cards": cards, "now": datetime.now(),
            "is_default_password": is_default_password,
        },
    )


@router.get("/person/{person_id}", response_class=HTMLResponse)
async def person_detail(request: Request, person_id: int):
    with get_session() as session:
        person = session.get(Person, person_id)
        devices = session.exec(select(Device).where(Device.person_id == person_id)).all()
        alerts = session.exec(
            select(Alert).where(Alert.person_id == person_id).order_by(Alert.created_at.desc()).limit(50)
        ).all()
        baseline = session.exec(
            select(BaselineBucket).where(BaselineBucket.person_id == person_id)
        ).all()

    baseline_by_type: dict[str, list[float]] = {"weekday": [0.0] * 24, "weekend": [0.0] * 24}
    for b in baseline:
        baseline_by_type[b.day_type][b.hour] = round(b.activity_probability * 100)

    return templates.TemplateResponse(
        "person_detail.html",
        {
            "request": request, "person": person, "devices": devices,
            "alerts": alerts, "baseline_weekday": baseline_by_type["weekday"],
            "baseline_weekend": baseline_by_type["weekend"],
        },
    )


@router.post("/alert/{alert_id}/ack")
async def acknowledge_alert(alert_id: int, acknowledged_by: str = Form("Web-UI")):
    with get_session() as session:
        alert = session.get(Alert, alert_id)
        if alert is not None:
            alert.acknowledged_at = datetime.utcnow()
            alert.acknowledged_by = acknowledged_by
            session.add(alert)
            session.commit()
    return RedirectResponse(url="/", status_code=303)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    password_error: Optional[str] = None,
    password_changed: Optional[str] = None,
    test_alarm_sent: Optional[str] = None,
    test_alarm_error: Optional[str] = None,
):
    with get_session() as session:
        people = session.exec(select(Person)).all()
        devices = session.exec(select(Device)).all()
        contacts = session.exec(select(EmergencyContact).order_by(EmergencyContact.priority)).all()
        is_default_password = _is_default_password(session)
    return templates.TemplateResponse(
        "settings.html",
        {
            "request": request, "people": people, "devices": devices,
            "contacts": contacts,
            "device_kinds": list(DeviceKind), "backend_types": list(BackendType),
            "is_default_password": is_default_password,
            "password_error": password_error,
            "password_changed": bool(password_changed),
            "test_alarm_sent": bool(test_alarm_sent),
            "test_alarm_error": test_alarm_error,
        },
    )


@router.post("/settings/person")
async def create_person(
    name: str = Form(...),
    expected_wake_hour: int = Form(7),
    expected_wake_minute: int = Form(0),
):
    from datetime import time
    with get_session() as session:
        person = Person(
            name=name,
            expected_wake_time=time(expected_wake_hour, expected_wake_minute),
        )
        session.add(person)
        session.commit()
    return RedirectResponse(url="/settings", status_code=303)


@router.post("/settings/device")
async def create_device(
    person_id: int = Form(...),
    name: str = Form(...),
    room: str = Form(...),
    kind: str = Form(...),
    backend: str = Form(...),
    external_id: str = Form(...),
):
    with get_session() as session:
        device = Device(
            person_id=person_id, name=name, room=room,
            kind=DeviceKind(kind), backend=BackendType(backend), external_id=external_id,
        )
        session.add(device)
        session.commit()
    return RedirectResponse(url="/settings", status_code=303)


@router.post("/settings/person/{person_id}/escalation")
async def update_escalation_config(
    person_id: int,
    escalation_enabled: Optional[str] = Form(None),
    fall_light_entities: str = Form(""),
    fall_announcement_service: str = Form(""),
    fall_announcement_target: str = Form(""),
    fall_announcement_message: str = Form(""),
    fall_lock_entity: str = Form(""),
    fall_stage_timeout_minutes: int = Form(5),
):
    """Aktualisiert die Sturz-Eskalations-Konfiguration einer Person.
    escalation_enabled kommt als Checkbox (nur im Formular vorhanden, wenn
    angehakt) - daher ueber Form(None) statt bool, um 'nicht angehakt'
    zuverlaessig zu erkennen."""
    with get_session() as session:
        person = session.get(Person, person_id)
        if person is None:
            return RedirectResponse(url="/settings", status_code=303)

        person.escalation_enabled = escalation_enabled is not None
        person.fall_light_entities = fall_light_entities.strip()
        person.fall_announcement_service = fall_announcement_service.strip()
        person.fall_announcement_target = fall_announcement_target.strip()
        person.fall_announcement_message = fall_announcement_message.strip() or person.fall_announcement_message
        person.fall_lock_entity = fall_lock_entity.strip()
        person.fall_stage_timeout_minutes = max(1, fall_stage_timeout_minutes)
        session.add(person)
        session.commit()

    return RedirectResponse(url="/settings#eskalation", status_code=303)


@router.post("/settings/person/{person_id}/test-alarm")
async def trigger_test_alarm(person_id: int):
    """Loest einen Test-Alarm aus: komplette Eskalationskette (Licht,
    Durchsage, erster Kontakt per Telegram) laeuft wirklich, aber die
    finale Tuer-Entriegelung wird NIE wirklich ausgefuehrt (siehe
    EscalationEngine._exhaust_escalation) - so kann das Setup gefahrlos
    verifiziert werden. Funktioniert auch, wenn die Eskalation fuer diese
    Person noch nicht dauerhaft aktiviert ist."""
    from app.services.escalation_engine import EscalationEngine

    with get_session() as session:
        person = session.get(Person, person_id)
        if person is None:
            return RedirectResponse(url="/settings#eskalation", status_code=303)

        device = session.exec(
            select(Device).where(
                Device.person_id == person_id, Device.kind == DeviceKind.FALL_DETECTION,
            )
        ).first()
        if device is None:
            return RedirectResponse(
                url="/settings?test_alarm_error=Kein+Sturzsensor+(fall_detection)+fuer+diese+Person+angelegt.#eskalation",
                status_code=303,
            )

        settings = get_settings()
        notifier = build_notifier(settings)
        engine = EscalationEngine(settings, notifier)
        await engine.handle_fall_event(session, person, device, datetime.now(), is_test=True)

    return RedirectResponse(url="/settings?test_alarm_sent=1#eskalation", status_code=303)


@router.post("/settings/contact")
async def create_contact(
    person_id: int = Form(...),
    name: str = Form(...),
    telegram_chat_id: str = Form(...),
    priority: int = Form(0),
):
    with get_session() as session:
        contact = EmergencyContact(
            person_id=person_id, name=name, telegram_chat_id=telegram_chat_id, priority=priority,
        )
        session.add(contact)
        session.commit()
    return RedirectResponse(url="/settings#eskalation", status_code=303)


@router.post("/settings/contact/{contact_id}/delete")
async def delete_contact(contact_id: int):
    with get_session() as session:
        contact = session.get(EmergencyContact, contact_id)
        if contact is not None:
            session.delete(contact)
            session.commit()
    return RedirectResponse(url="/settings#eskalation", status_code=303)


@router.get("/settings/discover-entities")
async def discover_entities(backend: str, domains: Optional[str] = None):
    """Verbindet sich kurz mit dem konfigurierten HA-/MQTT-Backend und
    liefert die verfuegbaren Sensoren als JSON - fuer die Live-Auswahl im
    Sensor-Formular unter Einstellungen, statt entity_id/Topic von Hand
    abzutippen. Baut dafuer eine EIGENE, kurzlebige Verbindung auf (nicht
    die dauerhafte aus CareOsRuntime), damit die laufende Event-Erfassung
    davon unberuehrt bleibt. domains (kommagetrennt, z.B. 'light,lock')
    schraenkt bei HA die zurueckgegebenen Domains ein - genutzt vom
    Eskalations-Konfig-Picker (Licht/Lock/Media-Player) statt dem
    Standard-Sensor-Set."""
    settings = get_settings()
    domain_set = {d.strip() for d in domains.split(",") if d.strip()} if domains else None

    if backend == "home_assistant":
        if not settings.ha_base_url or not settings.ha_token:
            return JSONResponse(
                {"error": "Home Assistant ist nicht konfiguriert (WWP_HA_URL/WWP_HA_TOKEN fehlen in .env)."},
                status_code=400,
            )
        adapter = HomeAssistantBackend(settings.ha_base_url, settings.ha_token)
    elif backend == "mqtt":
        if not settings.mqtt_host:
            return JSONResponse(
                {"error": "MQTT ist nicht konfiguriert (WWP_MQTT_HOST fehlt in .env)."},
                status_code=400,
            )
        adapter = MqttBackend(
            host=settings.mqtt_host, port=settings.mqtt_port,
            username=settings.mqtt_username, password=settings.mqtt_password,
            topic_prefix=settings.mqtt_topic_prefix,
        )
    else:
        return JSONResponse({"error": f"Unbekanntes Backend '{backend}'."}, status_code=400)

    try:
        await adapter.connect()
        entities = await adapter.discover_entities(domains=domain_set)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Sensor-Discovery fuer Backend '%s' fehlgeschlagen: %s", backend, exc)
        return JSONResponse(
            {"error": f"Verbindung fehlgeschlagen: {exc}"}, status_code=502
        )
    finally:
        try:
            await adapter.disconnect()
        except Exception:  # noqa: BLE001
            pass

    return {
        "entities": [
            {"external_id": e.external_id, "friendly_name": e.friendly_name, "domain": e.domain}
            for e in entities
        ]
    }


@router.post("/settings/change-password")
async def change_password(
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
):
    """Aendert das Admin-Passwort SOFORT (DB-basiert, kein .env/Restart
    noetig - siehe app/core/db.py::_seed_admin_password fuer den
    Hintergrund dazu)."""
    from urllib.parse import quote

    with get_session() as session:
        row = session.get(AppSetting, "admin_password_hash")
        current_valid = row is not None and verify_password(current_password, row.value)

        error = None
        if not current_valid:
            error = "Aktuelles Passwort ist falsch."
        elif new_password != confirm_password:
            error = "Neue Passwoerter stimmen nicht ueberein."
        elif len(new_password) < 6:
            error = "Neues Passwort muss mindestens 6 Zeichen haben."

        if error:
            return RedirectResponse(url=f"/settings?password_error={quote(error)}", status_code=303)

        row.value = hash_password(new_password)
        session.add(row)

        default_flag = session.get(AppSetting, "admin_password_is_default")
        if default_flag is not None:
            default_flag.value = "false"
            session.add(default_flag)

        session.commit()

    return RedirectResponse(url="/settings?password_changed=1", status_code=303)
