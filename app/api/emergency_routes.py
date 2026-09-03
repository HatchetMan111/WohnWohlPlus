from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlmodel import select

from app.core.config import get_settings
from app.core.db import get_session
from app.models import EscalationEvent, EscalationLogEntry, Person
from app.services.escalation_engine import EscalationEngine
from app.services.notifier import build_notifier

router = APIRouter()
templates = Jinja2Templates(directory="app/web/templates")


def _build_engine() -> EscalationEngine:
    """EscalationEngine ist bewusst zustandslos (aller Zustand liegt in der
    DB) - fuer die oeffentlichen Routen wird daher pro Request eine neue,
    guenstige Instanz gebaut statt eine globale Referenz auf die der
    Runtime zu teilen."""
    settings = get_settings()
    notifier = build_notifier(settings)
    return EscalationEngine(settings, notifier)


@router.get("/emergency/{event_id}", response_class=HTMLResponse)
async def emergency_status(request: Request, event_id: int, token: str = ""):
    """Oeffentliche Statusseite (kein Login noetig - erreichbar per Link
    aus der Telegram-Nachricht). Zeigt den Verlauf und bietet
    Bestaetigen/Abbrechen als BUTTONS (POST) an - bewusst NICHT als
    direkt ausloesende GET-Links, damit Link-Vorschau-Bots in
    Messenger-Apps nicht versehentlich eine Aktion ausloesen."""
    with get_session() as session:
        event = session.get(EscalationEvent, event_id)
        if event is None or event.confirm_token != token:
            return templates.TemplateResponse(
                "emergency_status.html",
                {"request": request, "event": None, "person": None, "log_entries": [], "token": token},
                status_code=404,
            )
        person = session.get(Person, event.person_id)
        log_entries = session.exec(
            select(EscalationLogEntry)
            .where(EscalationLogEntry.event_id == event.id)
            .order_by(EscalationLogEntry.occurred_at)
        ).all()

    return templates.TemplateResponse(
        "emergency_status.html",
        {"request": request, "event": event, "person": person, "log_entries": log_entries, "token": token},
    )


@router.post("/emergency/{event_id}/confirm", response_class=HTMLResponse)
async def emergency_confirm(
    request: Request, event_id: int, token: str = Form(...), confirmed_by: str = Form("")
):
    engine = _build_engine()
    with get_session() as session:
        success, message = await engine.confirm_event(session, event_id, token, confirmed_by)
    return await _render_result(request, event_id, token, message)


@router.post("/emergency/{event_id}/cancel", response_class=HTMLResponse)
async def emergency_cancel(request: Request, event_id: int, token: str = Form(...)):
    engine = _build_engine()
    with get_session() as session:
        success, message = await engine.cancel_event(session, event_id, token)
    return await _render_result(request, event_id, token, message)


async def _render_result(request: Request, event_id: int, token: str, message: str) -> HTMLResponse:
    with get_session() as session:
        event = session.get(EscalationEvent, event_id)
        person = session.get(Person, event.person_id) if event else None
        log_entries = (
            session.exec(
                select(EscalationLogEntry)
                .where(EscalationLogEntry.event_id == event_id)
                .order_by(EscalationLogEntry.occurred_at)
            ).all()
            if event
            else []
        )
    return templates.TemplateResponse(
        "emergency_status.html",
        {
            "request": request, "event": event, "person": person,
            "log_entries": log_entries, "token": token, "action_message": message,
        },
    )
