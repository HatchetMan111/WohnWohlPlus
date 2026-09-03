import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.api.auth_routes import router as auth_router
from app.api.emergency_routes import router as emergency_router
from app.api.routes import router
from app.core.auth_middleware import AuthMiddleware
from app.core.config import get_settings
from app.core.db import init_db
from app.core.scheduler import CareOsRuntime
from app.services.escalation_engine import EscalationEngine
from app.services.notifier import build_notifier
from app.services.routine_engine import RoutineEngine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("wohnwohlplus")

_runtime: CareOsRuntime | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _runtime
    settings = get_settings()
    init_db()

    if not settings.admin_password:
        logger.warning(
            "WWP_ADMIN_PASSWORD ist nicht gesetzt - das Web-Dashboard bleibt "
            "fuer JEDEN gesperrt, bis ein Passwort in .env eingetragen und "
            "der Dienst neu gestartet wird. Das ist Absicht (sicherer "
            "Default statt offenem Zugriff)."
        )

    notifier = build_notifier(settings)
    routine_engine = RoutineEngine(settings, notifier)
    escalation_engine = EscalationEngine(settings, notifier)
    _runtime = CareOsRuntime(settings, routine_engine, escalation_engine)
    await _runtime.start()

    logger.info("WohnWohlPlus bereit unter http://%s:%s", settings.web_host, settings.web_port)
    yield

    await _runtime.stop()


app = FastAPI(title="WohnWohlPlus", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/web/static"), name="static")
app.include_router(router)
app.include_router(auth_router)
app.include_router(emergency_router)

# Reihenfolge ist wichtig: Middleware, die zuletzt via add_middleware()
# hinzugefuegt wird, liegt AUSSEN und laeuft bei eingehenden Requests
# ZUERST. SessionMiddleware muss also nach AuthMiddleware registriert
# werden, damit request.session bereits befuellt ist, wenn AuthMiddleware
# es auswertet.
_settings_for_session = get_settings()
app.add_middleware(AuthMiddleware)
app.add_middleware(
    SessionMiddleware,
    secret_key=_settings_for_session.session_secret or secrets.token_urlsafe(32),
    same_site="lax",
    https_only=False,  # LAN-Betrieb ohne TLS-Terminierung standardmaessig
)


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.web_host, port=settings.web_port)
