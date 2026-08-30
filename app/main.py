import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.core.config import get_settings
from app.core.db import init_db
from app.core.scheduler import CareOsRuntime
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

    notifier = build_notifier(settings)
    routine_engine = RoutineEngine(settings, notifier)
    _runtime = CareOsRuntime(settings, routine_engine)
    await _runtime.start()

    logger.info("WohnWohlPlus bereit unter http://%s:%s", settings.web_host, settings.web_port)
    yield

    await _runtime.stop()


app = FastAPI(title="WohnWohlPlus", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/web/static"), name="static")
app.include_router(router)


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.web_host, port=settings.web_port)
