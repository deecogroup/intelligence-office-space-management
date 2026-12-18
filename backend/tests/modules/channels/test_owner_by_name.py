"""DC-82: the vehicle owner the email names is looked up in Directory by full name.

When the requesting company has exactly one active member with that name, code fills in
their email: the draft does not ask for it and approval finds the owner. Otherwise the
draft asks for the owner's email as before.
"""

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.modules.channels import availability, drafting, labelling, service
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import CompanyCreate, MemberCreate

from .conftest import CUSTOMER
from .test_missing_details import (
    ASK,
    NO_PLATE_EMAIL,
    SETTINGS,
    FakeParking,
    analysed,
    current_draft,
    first_message,
    ingest,
)

JANE = "jane.doe@tenant-co.example"


@pytest.fixture
def wired(engine: Engine) -> Iterator[FixedTransport]:
    transport = FixedTransport()
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
        availability.register(engine),
    ]
    yield transport
    for stop in stops:
        stop()


@pytest.fixture
def parking(monkeypatch: pytest.MonkeyPatch) -> FakeParking:
    fake = FakeParking()
    monkeypatch.setattr(availability.parking, "check_availability", fake)
    return fake


def tenant_co(session: Session, tenant_id: uuid.UUID) -> uuid.UUID:
    sender = directory.find_member_by_email(session, tenant_id, CUSTOMER)
    assert sender is not None
    return sender.company.id


def add(session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, name: str, email: str):
    member = directory.create_member(
        session,
        tenant_id,
        MemberCreate(company_id=company_id, full_name=name, email=email),
        "test",
    )
    session.commit()
    return member


# Directory's lookup


def test_one_member_of_the_company_is_found_by_name(session: Session, account) -> None:
    tenant = account.tenant_id
    company = tenant_co(session, tenant)
    add(session, tenant, company, "Võ Thị Em", "em@tenant-co.example")
    for written in ("Võ Thị Em", "  võ   THỊ em ", "Vo Thi Em"):
        found = directory.find_member_by_name(session, tenant, company, written)
        assert found is not None and found.email == "em@tenant-co.example"
    # Another company's member with the name is not this company's owner.
    other = directory.create_company(session, tenant, CompanyCreate(name="Other Co"), "test")
    assert directory.find_member_by_name(session, tenant, other.id, "Võ Thị Em") is None
    assert directory.find_member_by_name(session, tenant, company, "Võ Thị") is None
    assert directory.find_member_by_name(session, tenant, company, "  ") is None


def test_two_members_with_the_name_find_no_one(session: Session, account) -> None:
    tenant = account.tenant_id
    company = tenant_co(session, tenant)
    add(session, tenant, company, "Jane Doe", JANE)
    add(session, tenant, company, "Jane Doe", "jane.d2@tenant-co.example")
    assert directory.find_member_by_name(session, tenant, company, "Jane Doe") is None


def test_the_name_with_its_accents_wins_over_one_without(session: Session, account) -> None:
    # "Đặng Hoàng Giang" and "Dang Hoang Giang" are two members: the accents say which.
    tenant = account.tenant_id
    company = tenant_co(session, tenant)
    add(session, tenant, company, "Đặng Hoàng Giang", "giang1@tenant-co.example")
    add(session, tenant, company, "Dang Hoang Giang", "giang2@tenant-co.example")
    found = directory.find_member_by_name(session, tenant, company, "Đặng Hoàng Giang")
    assert found is not None and found.email == "giang1@tenant-co.example"
    found = directory.find_member_by_name(session, tenant, company, "dang hoang giang")
    assert found is not None and found.email == "giang2@tenant-co.example"


def test_a_deactivated_member_is_not_found(session: Session, account) -> None:
    tenant = account.tenant_id
    company = tenant_co(session, tenant)
    jane = add(session, tenant, company, "Jane Doe", JANE)
    directory.deactivate_member(session, tenant, jane.id, "Left", "test")
    session.commit()
    assert directory.find_member_by_name(session, tenant, company, "Jane Doe") is None


# The flow: the draft asks for the owner's email only when Directory does not give it


def owner_named() -> dict:
    # "Owner: Jane Doe." and no email; not the sender's own vehicle.
    return analysed(owner_is_sender=False)


def test_a_member_named_as_owner_gets_their_email_and_is_not_asked_for(
    session: Session, account, wired, parking
) -> None:
    add(session, account.tenant_id, tenant_co(session, account.tenant_id), "Jane Doe", JANE)
    wired.items += [owner_named(), {"body": ASK}]
    request_id = ingest(session, account, first_message("jane", NO_PLATE_EMAIL))

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.extracted is not None
    assert (read.extracted.vehicle_owner, read.extracted.owner_email) == ("Jane Doe", JANE)
    assert read.details_missing == ["plate"]
    assert "Owner's email" not in (current_draft(read).body or "")


def test_an_owner_no_member_has_the_name_of_is_not_asked_for_an_email(
    session: Session, account, wired, parking
) -> None:
    wired.items += [owner_named(), {"body": ASK}]
    request_id = ingest(session, account, first_message("nobody", NO_PLATE_EMAIL))

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.extracted is not None and read.extracted.owner_email is None
    # The owner's email is never asked for (DC-41): approving finds the owner by name.
    assert read.details_missing == ["plate"]
    assert "The email address of Jane Doe" not in (current_draft(read).body or "")
