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


@contextmanager
def get_session():
    with Session(engine) as session:
        yield session
