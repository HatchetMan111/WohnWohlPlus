import os
from contextlib import contextmanager

from sqlmodel import SQLModel, Session, create_engine

from app.core.config import get_settings

_settings = get_settings()
os.makedirs(os.path.dirname(_settings.db_path), exist_ok=True)

engine = create_engine(
    f"sqlite:///{_settings.db_path}",
    connect_args={"check_same_thread": False},
)


def init_db() -> None:
    # Modelle muessen importiert sein, damit SQLModel.metadata sie kennt.
    from app import models  # noqa: F401

    SQLModel.metadata.create_all(engine)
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
