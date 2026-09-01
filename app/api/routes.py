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
from app.models import Alert, AppSetting, BaselineBucket, Device, DeviceKind, BackendType, Person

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
            open_alerts = session.exec(
                select(Alert)
                .where(Alert.person_id == person.id, Alert.acknowledged_at == None)  # noqa: E711
                .order_by(Alert.created_at.desc())
            ).all()
            device_count = len(
                session.exec(select(Device).where(Device.person_id == person.id)).all()
            )
            severity = "ok"
            if any(a.severity == "critical" for a in open_alerts):
                severity = "critical"
            elif open_alerts:
                severity = "warning"
            cards.append({
                "person": person,
                "open_alerts": open_alerts,
                "device_count": device_count,
                "severity": severity,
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
):
    with get_session() as session:
        people = session.exec(select(Person)).all()
        devices = session.exec(select(Device)).all()
        is_default_password = _is_default_password(session)
    return templates.TemplateResponse(
        "settings.html",
        {
            "request": request, "people": people, "devices": devices,
            "device_kinds": list(DeviceKind), "backend_types": list(BackendType),
            "is_default_password": is_default_password,
            "password_error": password_error,
            "password_changed": bool(password_changed),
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


@router.get("/settings/discover-entities")
async def discover_entities(backend: str):
    """Verbindet sich kurz mit dem konfigurierten HA-/MQTT-Backend und
    liefert die verfuegbaren Sensoren als JSON - fuer die Live-Auswahl im
    Sensor-Formular unter Einstellungen, statt entity_id/Topic von Hand
    abzutippen. Baut dafuer eine EIGENE, kurzlebige Verbindung auf (nicht
    die dauerhafte aus CareOsRuntime), damit die laufende Event-Erfassung
    davon unberuehrt bleibt."""
    settings = get_settings()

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
        entities = await adapter.discover_entities()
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
