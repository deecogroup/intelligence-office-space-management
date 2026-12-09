"""Waitlist (US-08 #49): queue per vehicle type, derived positions, one entry per customer."""

import uuid

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError
from deeco.modules.directory.models import Company, Member, Vehicle
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service
from deeco.modules.parking.models import WaitlistEntry
from deeco.modules.parking.schemas import VehicleType

TENANT = uuid.uuid4()
SCOOTER = VehicleType.SCOOTER
CAR = VehicleType.CAR


def make_member(session: Session, tenant: uuid.UUID = TENANT, company: Company | None = None):
    n = uuid.uuid4().hex[:8]
    if company is None:
        company = Company(tenant_id=tenant, name=f"Company {n}")
        session.add(company)
        session.flush()
    member = Member(
        tenant_id=tenant, company_id=company.id, full_name=f"Member {n}", email=f"{n}@x.example"
    )
    session.add(member)
    session.flush()
    return member


def join(session: Session, member: Member, vehicle_type=SCOOTER, plate=None, request_id=None):
    return service.join_waitlist(
        session,
        member.tenant_id,
        member_id=member.id,
        vehicle_type=vehicle_type,
        plate=plate,
        request_id=request_id or uuid.uuid4(),
        actor="system",
    )


def test_two_waiting_then_the_third_is_number_three(session: Session) -> None:
    first = join(session, make_member(session))
    second = join(session, make_member(session))
    third = join(session, make_member(session))
    assert [first.outcome, second.outcome, third.outcome] == ["joined"] * 3
    assert [first.entry.position, second.entry.position, third.entry.position] == [1, 2, 3]
    assert [e.id for e in service.list_waitlist(session, TENANT, SCOOTER)] == [
        first.entry.id,
        second.entry.id,
        third.entry.id,
    ]


def test_when_the_first_leaves_the_others_move_up_without_an_update(session: Session) -> None:
    first = join(session, make_member(session))
    join(session, make_member(session))
    third = join(session, make_member(session))
    left = service.leave_waitlist(
        session, TENANT, first.entry.id, status="withdrawn", reason="Found parking", actor="staff"
    )
    assert left.position is None
    assert service.get_waitlist_position(session, TENANT, third.entry.id) == 2


def test_queues_are_per_vehicle_type(session: Session) -> None:
    join(session, make_member(session), SCOOTER)
    join(session, make_member(session), SCOOTER)
    car = join(session, make_member(session), CAR)
    assert car.entry.position == 1
    assert len(service.list_waitlist(session, TENANT, SCOOTER)) == 2


def test_same_plate_twice_is_one_entry(session: Session) -> None:
    member = make_member(session)
    first = join(session, member, plate="59A-111.11")
    again = join(session, member, plate="59a 11111")
    assert again.outcome == "already_waiting"
    assert again.entry.id == first.entry.id
    assert first.entry.plate == "59A11111"
    assert len(service.list_waitlist(session, TENANT, SCOOTER)) == 1


def test_another_member_of_the_company_with_the_same_plate_is_the_same_entry(
    session: Session,
) -> None:
    member = make_member(session)
    colleague = make_member(session, company=session.get(Company, member.company_id))
    first = join(session, member, plate="59A11111")
    again = join(session, colleague, plate="59A11111")
    assert again.outcome == "already_waiting"
    assert again.entry.id == first.entry.id


def test_two_different_plates_of_one_member_are_two_entries(session: Session) -> None:
    member = make_member(session)
    first = join(session, member, plate="59A11111")
    second = join(session, member, plate="59B22222")
    assert second.outcome == "joined"
    assert (first.entry.position, second.entry.position) == (1, 2)


def test_without_a_plate_the_member_is_queued_once_and_a_later_plate_is_filled_in(
    session: Session,
) -> None:
    member = make_member(session)
    first = join(session, member)
    again = join(session, member)
    assert again.outcome == "already_waiting"
    with_plate = join(session, member, plate="59A11111")
    assert with_plate.outcome == "already_waiting"
    assert with_plate.entry.id == first.entry.id
    assert with_plate.entry.plate == "59A11111"


def test_same_request_returns_its_entry_and_takes_the_plate(session: Session) -> None:
    member = make_member(session)
    request_id = uuid.uuid4()
    first = join(session, member, request_id=request_id)
    again = join(session, member, plate="59A11111", request_id=request_id)
    assert again.outcome == "same_request"
    assert again.entry.id == first.entry.id
    assert again.entry.plate == "59A11111"


def test_a_request_waits_in_two_queues(session: Session) -> None:
    """DC-81: a request's scooter and car each have an entry; leaving the queue when the
    request changes its type is the caller's (channels `request_waitlist.sync`)."""
    member = make_member(session)
    request_id = uuid.uuid4()
    scooter = join(session, member, SCOOTER, request_id=request_id)
    car = join(session, member, CAR, request_id=request_id)
    assert car.outcome == "joined"
    old = service.get_waitlist_entry(session, TENANT, scooter.entry.id)
    assert old is not None and old.status == "waiting" and old.position == 1


def test_a_request_s_second_scooter_without_a_plate_is_its_own_entry(session: Session) -> None:
    member = make_member(session)
    request_id = uuid.uuid4()
    first = join(session, member, SCOOTER, request_id=request_id)
    second = service.join_waitlist(
        session,
        TENANT,
        member_id=member.id,
        vehicle_type=SCOOTER,
        plate=None,
        request_id=request_id,
        actor="test",
        request_vehicle=2,
    )
    assert second.outcome == "joined" and second.entry.id != first.entry.id
    assert (second.entry.request_vehicle, second.entry.position) == (2, 2)


def test_the_members_directory_vehicle_is_linked(session: Session) -> None:
    member = make_member(session)
    vehicle = Vehicle(
        tenant_id=TENANT,
        member_id=member.id,
        plate="59A11111",
        plate_raw="59A-111.11",
        plate_verified=True,
        vehicle_type="scooter",
    )
    session.add(vehicle)
    session.flush()
    stranger = make_member(session)
    assert join(session, member, plate="59A-111.11").entry.vehicle_id == vehicle.id
    # Someone else's vehicle is never linked.
    assert join(session, stranger, plate="59A11111").entry.vehicle_id is None


def test_a_deactivated_member_cannot_join(session: Session) -> None:
    member = make_member(session)
    member.deactivated_at = member.created_at
    member.deactivated_reason = "Left the company"
    session.flush()
    with pytest.raises(BusinessRuleError):
        join(session, member)


def test_leaving_needs_a_reason_and_an_active_entry(session: Session) -> None:
    entry = join(session, make_member(session)).entry
    with pytest.raises(BusinessRuleError):
        service.leave_waitlist(
            session, TENANT, entry.id, status="withdrawn", reason=" ", actor="staff"
        )
    with pytest.raises(BusinessRuleError):
        service.leave_waitlist(session, TENANT, entry.id, status="waiting", reason=None, actor="x")
    service.leave_waitlist(session, TENANT, entry.id, status="allocated", reason=None, actor="x")
    with pytest.raises(BusinessRuleError):
        service.leave_waitlist(session, TENANT, entry.id, status="removed", reason="x", actor="x")


def test_the_database_refuses_a_second_active_entry(session: Session) -> None:
    member = make_member(session)
    join(session, member, plate="59A11111")
    savepoint = session.begin_nested()
    with pytest.raises(IntegrityError):
        session.add(
            WaitlistEntry(
                tenant_id=TENANT,
                member_id=member.id,
                company_id=member.company_id,
                vehicle_type="scooter",
                plate="59A11111",
            )
        )
        session.flush()
    savepoint.rollback()


def test_another_tenants_queue_is_separate(session: Session) -> None:
    other = uuid.uuid4()
    join(session, make_member(session))
    mine = join(session, make_member(session, tenant=other))
    assert mine.entry.position == 1
    assert len(service.list_waitlist(session, other, SCOOTER)) == 1


def test_seed_has_two_scooters_waiting_and_loads_twice(session: Session) -> None:
    parking_seed.seed(session)
    parking_seed.seed(session)
    bebee = parking_seed.BEBEE_TENANT_ID
    queue = service.list_waitlist(session, bebee, SCOOTER)
    assert [(e.position, e.plate) for e in queue] == [(1, "59F199999"), (2, None)]
    assert service.list_waitlist(session, bebee, CAR) == []
