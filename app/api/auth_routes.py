import secrets

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.core.config import get_settings

router = APIRouter()
templates = Jinja2Templates(directory="app/web/templates")


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/"):
    settings = get_settings()
    error = None
    if not settings.admin_password:
        error = (
            "Kein Login-Passwort konfiguriert (WWP_ADMIN_PASSWORD fehlt in .env). "
            "Der Zugriff bleibt aus Sicherheitsgruenden gesperrt, bis das gesetzt "
            "und der Dienst neu gestartet wurde."
        )
    return templates.TemplateResponse(
        "login.html", {"request": request, "next": next, "error": error}
    )


@router.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, password: str = Form(...), next: str = Form("/")):
    settings = get_settings()
    expected = settings.admin_password

    # Konstante Laufzeit unabhaengig vom Ergebnis, um Timing-Angriffe zu
    # erschweren; explizit False, wenn gar kein Passwort konfiguriert ist
    # (statt versehentlich jedes Passwort zu akzeptieren).
    is_valid = bool(expected) and secrets.compare_digest(password, expected)

    if is_valid:
        request.session["authenticated"] = True
        return RedirectResponse(url=next or "/", status_code=303)

    return templates.TemplateResponse(
        "login.html",
        {"request": request, "next": next, "error": "Falsches Passwort."},
        status_code=401,
    )


@router.post("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login", status_code=303)
