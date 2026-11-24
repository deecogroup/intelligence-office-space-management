import os
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, service
from deeco.modules.channels.schemas import ChannelAccountRead, ChannelMessage

MAILBOX = "parking@bebee.example"
T0 = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """A migrated database of its own: PostgreSQL when TEST_DATABASE_URL is set, else SQLite."""
    test_url = os.getenv("TEST_DATABASE_URL")
    admin_engine = schema = None
    if test_url:
        url = make_url(test_url)
        schema = "test_" + uuid4().hex
        admin_engine = create_engine(url)
        with admin_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        url = url.update_query_dict({"options": f"-csearch_path={schema}"})
        database_url = url.render_as_string(hide_password=False)
    else:
        database_url = f"sqlite:///{tmp_path / 'channels.db'}"
    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        if admin_engine is not None:
            with admin_engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin_engine.dispose()


@pytest.fixture
def account(engine: Engine) -> ChannelAccountRead:
    tenant_id = uuid.uuid4()
    with Session(engine) as session:
        set_tenant(session, tenant_id)
        return service.create_channel_account(
            session,
            tenant_id,
            channel="email",
            external_id=MAILBOX,
            display_name="BeBee parking",
            secret_ref="gmail-parking",
            actor="system",
        )


@pytest.fixture
def session(engine: Engine, account: ChannelAccountRead) -> Iterator[Session]:
    with Session(engine) as session:
        set_tenant(session, account.tenant_id)
        yield session


@pytest.fixture
def published() -> Iterator[list]:
    """Every event published during the test."""
    seen: list = []
    for event_type in (events.RequestCreated, events.RequestMessageAdded):
        events.subscribe(event_type, seen.append)
    yield seen
    for event_type in (events.RequestCreated, events.RequestMessageAdded):
        events.unsubscribe(event_type, seen.append)


_ids = count(1)


@pytest.fixture
def make_message() -> Callable[..., ChannelMessage]:
    def make(**fields) -> ChannelMessage:
        n = next(_ids)
        defaults = {
            "channel": "email",
            "external_message_id": f"msg-{n}",
            "external_thread_id": f"thread-{n}",
            "direction": "in",
            "sender_external_id": "customer@tenant-co.example",
            "sender_name": "Customer",
            "received_at": T0 + timedelta(minutes=n),
            "subject": "Đăng ký chỗ đậu xe",
            "body_text": "Xin đăng ký một chỗ đậu ô tô từ tuần sau.",
        }
        return ChannelMessage(**{**defaults, **fields})

    return make
