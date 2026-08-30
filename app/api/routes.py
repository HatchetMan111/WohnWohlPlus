from datetime import datetime

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlmodel import select

from app.core.db import get_session
from app.models import Alert, BaselineBucket, Device, DeviceKind, BackendType, Person

router = APIRouter()
templates = Jinja2Templates(directory="app/web/templates")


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

    return templates.TemplateResponse(
        "dashboard.html", {"request": request, "cards": cards, "now": datetime.now()}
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
async def settings_page(request: Request):
    with get_session() as session:
        people = session.exec(select(Person)).all()
        devices = session.exec(select(Device)).all()
    return templates.TemplateResponse(
        "settings.html",
        {
            "request": request, "people": people, "devices": devices,
            "device_kinds": list(DeviceKind), "backend_types": list(BackendType),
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
