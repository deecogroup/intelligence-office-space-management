import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from deeco.core.config import Settings
from deeco.main import create_app


@pytest.fixture
def database_url(tmp_path: Path) -> Iterator[str]:
    """An empty database of its own, not yet migrated.

    With TEST_DATABASE_URL: a new UUID-named schema in that PostgreSQL database, dropped
    afterwards. Without it: a temporary SQLite file.
    """
    test_url = os.getenv("TEST_DATABASE_URL")
    if not test_url:
        yield f"sqlite:///{tmp_path / 'test.db'}"
        return
    url = make_url(test_url)
    if url.get_backend_name() != "postgresql":
        raise ValueError("TEST_DATABASE_URL must be PostgreSQL")
    schema = "test_" + uuid4().hex
    admin_engine = create_engine(url)
    try:
        with admin_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        url = url.update_query_dict({"options": f"-csearch_path={schema}"})
        yield url.render_as_string(hide_password=False)
    finally:
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin_engine.dispose()


@pytest.fixture
def alembic_config(database_url: str) -> Config:
    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def migrated_database_url(database_url: str, alembic_config: Config) -> str:
    command.upgrade(alembic_config, "head")
    return database_url


@pytest.fixture
def client(migrated_database_url: str) -> Iterator[TestClient]:
    app = create_app(Settings(_env_file=None, app_env="local", database_url=migrated_database_url))
    with TestClient(app) as test_client:
        yield test_client
