import os
from collections.abc import Iterator
from io import BytesIO
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from openpyxl import Workbook
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID


@pytest.fixture
def pg_url() -> Iterator[str]:
    """A migrated PostgreSQL schema of its own: savepoints, locks and case matching need it."""
    test_url = os.getenv("TEST_DATABASE_URL")
    if not test_url:
        pytest.skip("Import tests need PostgreSQL: set TEST_DATABASE_URL")
    url = make_url(test_url)
    schema = "test_" + uuid4().hex
    admin_engine = create_engine(url)
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    database_url = url.render_as_string(hide_password=False)
    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    try:
        command.upgrade(config, "head")
        yield database_url
    finally:
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


@pytest.fixture
def pg_engine(pg_url: str) -> Iterator[Engine]:
    engine = create_engine(pg_url)
    yield engine
    engine.dispose()


@pytest.fixture
def db(pg_engine: Engine) -> Iterator[Session]:
    """The Directory and Parking seed for both tenants, bound to BeBee."""
    with Session(pg_engine) as session:
        parking_seed.seed(session)
        set_tenant(session, BEBEE)
        yield session


def book(*sheets: tuple[str, list[list]], hidden: tuple[str, ...] = ()) -> bytes:
    """A workbook with one sheet per (title, rows); the first row of each is its header."""
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(list(row))
        if title in hidden:
            ws.sheet_state = "hidden"
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
