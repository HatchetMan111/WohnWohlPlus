import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from sqlmodel import SQLModel

from alembic import context

# Repo-Root (eine Ebene ueber migrations/) in den Pythonpfad aufnehmen,
# damit "from app... import ..." unabhaengig vom Arbeitsverzeichnis
# funktioniert, aus dem Alembic aufgerufen wird.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import models  # noqa: E402,F401 - registriert alle Tabellen auf SQLModel.metadata
from app.core.config import get_settings  # noqa: E402

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata


def get_url() -> str:
    """DB-Pfad kommt aus derselben Settings-Quelle wie die App selbst
    (WWP_DB_PATH/.env) statt aus einer separaten alembic.ini-URL - damit
    Migrationen garantiert gegen dieselbe Datenbank laufen wie die App."""
    return f"sqlite:///{get_settings().db_path}"


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,  # SQLite kann ALTER TABLE nur eingeschraenkt -> Batch-Modus noetig
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = get_url()
    connectable = engine_from_config(configuration, prefix="sqlalchemy.", poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
