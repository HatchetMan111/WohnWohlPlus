import os
from contextlib import contextmanager

from sqlmodel import Session, create_engine

from app.core.config import get_settings

_settings = get_settings()
os.makedirs(os.path.dirname(_settings.db_path), exist_ok=True)

engine = create_engine(
    f"sqlite:///{_settings.db_path}",
    connect_args={"check_same_thread": False},
)

# Repo-Root = zwei Ebenen ueber diesem File (app/core/db.py -> app -> Root),
# dort liegen alembic.ini und migrations/ (siehe install-Script: APP_DIR
# ist der komplette geklonte/entpackte Repo-Inhalt, nicht nur app/).
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def init_db() -> None:
    """Wendet alle ausstehenden Alembic-Migrationen an (idempotent - ein
    bereits aktueller Schema-Stand aendert nichts). Ersetzt das fruehere
    blinde SQLModel.metadata.create_all(), das bei Schema-Aenderungen
    zwischen Versionen fehlende Spalten NICHT nachgezogen haette - ein
    Update haette dann mit kryptischen 'no such column'-Fehlern
    fehlschlagen koennen, statt die DB sauber zu migrieren."""
    from alembic import command
    from alembic.config import Config

    from app import models  # noqa: F401 - registriert alle Tabellen fuer Autogenerate/Metadata

    alembic_cfg = Config(os.path.join(_REPO_ROOT, "alembic.ini"))
    alembic_cfg.set_main_option("script_location", os.path.join(_REPO_ROOT, "migrations"))
    command.upgrade(alembic_cfg, "head")

    _seed_admin_password()


def _seed_admin_password() -> None:
    """Legt beim allerersten Start einen Admin-Passwort-Hash in der DB an
    (Default: 'admin', per WWP_ADMIN_PASSWORD in .env ueberschreibbar).
    Laeuft nur, wenn noch KEIN Hash existiert - eine spaeter per UI unter
    Einstellungen vorgenommene Aenderung wird also nie zurueckgesetzt.
    Bewusst in der DB statt in .env, damit eine UI-Aenderung sofort wirkt
    und keinen systemctl restart braucht."""
    from app.core.security import hash_password
    from app.models import AppSetting

    with get_session() as session:
        if session.get(AppSetting, "admin_password_hash") is not None:
            return

        settings = get_settings()
        initial_password = settings.admin_password or "admin"
        is_default = not bool(settings.admin_password)

        session.add(AppSetting(key="admin_password_hash", value=hash_password(initial_password)))
        session.add(AppSetting(key="admin_password_is_default", value="true" if is_default else "false"))
        session.commit()


@contextmanager
def get_session():
    with Session(engine) as session:
        yield session
