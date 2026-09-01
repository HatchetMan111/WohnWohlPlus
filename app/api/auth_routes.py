from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.core.db import get_session
from app.core.security import verify_password
from app.models import AppSetting

router = APIRouter()
templates = Jinja2Templates(directory="app/web/templates")


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/"):
    with get_session() as session:
        has_password = session.get(AppSetting, "admin_password_hash") is not None

    error = None
    if not has_password:
        error = (
            "Noch keine Zugangsdaten eingerichtet. Bitte den Dienst einmal "
            "neu starten (systemctl restart wohnwohlplus)."
        )
    return templates.TemplateResponse(
        "login.html", {"request": request, "next": next, "error": error}
    )


@router.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, password: str = Form(...), next: str = Form("/")):
    with get_session() as session:
        row = session.get(AppSetting, "admin_password_hash")

    is_valid = row is not None and verify_password(password, row.value)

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
