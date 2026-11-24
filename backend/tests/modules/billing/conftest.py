"""Test fixtures for the billing module.

Billing uses TenantRow and PostgreSQL row-level security, so all persistence
tests require a real PostgreSQL database. Set TEST_DATABASE_URL to run them.
"""

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session


@pytest.fixture
def pg_engine() -> Iterator[Engine]:
    """Spin up a fresh migrated PostgreSQL schema for each test; drop it after."""
    test_url = os.getenv("TEST_DATABASE_URL")
    if not test_url:
        # Skip rather than fail when no Postgres URL is configured locally.
        pytest.skip("Billing tests need PostgreSQL: set TEST_DATABASE_URL")

    url = make_url(test_url)

    # Create an isolated schema so this test never touches another test's tables.
    schema = "test_" + uuid4().hex
    admin_engine = create_engine(url)
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))

    # Point Alembic at the isolated schema via the search_path option.
    url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    database_url = url.render_as_string(hide_password=False)

    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    engine = create_engine(database_url)
    try:
        # Apply all migrations up to head so the schema is fully ready.
        command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        # Drop the entire schema to leave no test artifacts behind.
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


@pytest.fixture
def session(pg_engine: Engine) -> Iterator[Session]:
    """Open a SQLAlchemy session against the migrated test schema."""
    with Session(pg_engine) as session:
        yield session
