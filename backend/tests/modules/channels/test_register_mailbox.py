"""Adding the configured mailbox as a channel account on a new environment (#19)."""

import uuid

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from deeco.modules.channels import service
from deeco.modules.channels.register_mailbox import register

TENANT = uuid.uuid4()


def test_the_mailbox_is_added_once(engine: Engine) -> None:
    with Session(engine) as session:
        assert register(session, TENANT, " Parking@Example.COM ") == ("parking@example.com", True)
        assert register(session, TENANT, "parking@example.com") == ("parking@example.com", False)
        found = service.find_channel_account(session, "email", "parking@example.com")
        assert found is not None and found.tenant_id == TENANT and found.status == "active"


def test_a_mailbox_of_another_tenant_is_refused(engine: Engine) -> None:
    with Session(engine) as session:
        register(session, TENANT, "shared@example.com")
        with pytest.raises(SystemExit, match="another tenant"):
            register(session, uuid.uuid4(), "shared@example.com")
