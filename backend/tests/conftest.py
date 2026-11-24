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
def client(tmp_path: Path) -> Iterator[TestClient]:
    test_url = os.getenv("TEST_DATABASE_URL")
    schema = None
    admin_engine = None
    if test_url:
        url = make_url(test_url)
        if url.get_backend_name() != "postgresql":
            raise ValueError("TEST_DATABASE_URL must be PostgreSQL")
        schema = "test_" + uuid4().hex
        admin_engine = create_engine(url)
        with admin_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        url = url.update_query_dict({"options": f"-csearch_path={schema}"})
        database_url = url.render_as_string(hide_password=False)
    else:
        database_url = f"sqlite:///{tmp_path / 'test.db'}"
    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    try:
        command.upgrade(config, "head")
        app = create_app(Settings(_env_file=None, app_env="local", database_url=database_url))
        with TestClient(app) as test_client:
            yield test_client
    finally:
        if admin_engine is not None:
            with admin_engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin_engine.dispose()
