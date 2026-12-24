import os
from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
import time_machine
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from deeco.modules.parking.service import TENANT_TIME_ZONE

LOADED_ON = datetime.now(TENANT_TIME_ZONE).date()


@pytest.fixture(autouse=True)
def same_date_as_loaded() -> Iterator[None]:
    """Keep the date the test files were loaded on when the run passes midnight in Vietnam.

    These files read today's date once, when they are loaded; the app reads it on every call.
    A test that starts after midnight gets a ticking clock set back to the evening before.
    Only the app clock moves, the database keeps the real time, so this stays out of the
    modules that compare the two (channels).
    """
    now = datetime.now(TENANT_TIME_ZONE)
    if now.date() == LOADED_ON:
        yield
        return
    with time_machine.travel(now - timedelta(hours=now.hour + 2), tick=True):
        yield


@pytest.fixture
def pg_engine() -> Iterator[Engine]:
    """A migrated PostgreSQL schema of its own; Parking relies on PostgreSQL features."""
    test_url = os.getenv("TEST_DATABASE_URL")
    if not test_url:
        pytest.skip("Parking tests need PostgreSQL: set TEST_DATABASE_URL")
    url = make_url(test_url)
    schema = "test_" + uuid4().hex
    admin_engine = create_engine(url)
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    # Only the test schema is on the path, so Alembic never sees another alembic_version.
    url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    database_url = url.render_as_string(hide_password=False)
    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


@pytest.fixture
def session(pg_engine: Engine) -> Iterator[Session]:
    with Session(pg_engine) as session:
        yield session
