from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from deeco.core.database import build_engine


def test_migration_round_trip(tmp_path: Path) -> None:
    database_url = f"sqlite:///{tmp_path / 'migrations.db'}"
    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    command.upgrade(config, "head")
    command.check(config)
    engine = build_engine(database_url)
    try:
        assert {"workspaces", "users"} <= set(inspect(engine).get_table_names())
        command.downgrade(config, "base")
        assert not {"workspaces", "users"} & set(inspect(engine).get_table_names())
        command.upgrade(config, "head")
        assert {"workspaces", "users"} <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
