"""A company's lease limits its car and scooter spaces; Parking refuses a space past it.

Seed facts used below (see the Directory and Parking seeds):
- Acme: car limit 3, holds 2 cars (Anh, Binh; Em's earlier one was voided); scooter limit 3,
  holds 2.
- Lotus: car limit 2, holds 1 car starting 1 Jan 2027 (Dung; Chi's ended 31 Oct 2026);
  scooter limit 2, holds 2.
- Orchid: no limits.
- Free spaces: C1-005, C2-001 to C2-10 (cars), S2-001 to S2-15 (scooters).

What counts is the most spaces held on any one day of the new period, not every allocation
that touches it.
"""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import CompanyUpdate, MemberUpdate, VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service
from deeco.modules.parking.models import Allocation
from deeco.modules.parking.schemas import AllocationCreate, AllocationUpdate

BEBEE = parking_seed.BEBEE_TENANT_ID
# After the 1-day card notice, so no confirmation is needed.
START = service.tenant_today() + timedelta(days=1)


def sid(key: str) -> uuid.UUID:
    return parking_seed.seed_id(BEBEE, key)


@pytest.fixture
def db(session: Session) -> Session:
    parking_seed.seed(session, free_spaces=True)
    set_tenant(session, BEBEE)
    return session


_plates = iter(range(100, 1000))


def new_vehicle(db: Session, member: str, vehicle_type: str = "car") -> uuid.UUID:
    number = next(_plates)
    plate = f"51H-{number}.01" if vehicle_type == "car" else f"59-K1 {number}.01"
    data = VehicleCreate(member_id=sid(f"member:{member}"), plate=plate, vehicle_type=vehicle_type)
    return directory.create_vehicle(db, BEBEE, data, "staff").id


def seed_key(number: str) -> str:
    """The seed id key of a space from its DC-98 number: "C1-005" -> "C1-05"."""
    zone, n = number.rsplit("-", 1)
    return f"{zone}-{int(n):02d}"


def allocate(db: Session, vehicle_id: uuid.UUID, space: str, start=START, end=None):
    data = AllocationCreate(
        vehicle_id=vehicle_id,
        space_id=sid(f"space:{seed_key(space)}"),
        start_date=start,
        end_date=end,
        issue_card=False,
    )
    return service.create_allocation(db, BEBEE, data, "staff")


def set_limits(db: Session, company: str, **limits) -> None:
    directory.update_company(db, BEBEE, sid(f"company:{company}"), CompanyUpdate(**limits), "staff")


def allocation_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Allocation))


# Creating an allocation


def test_up_to_the_limit_is_allowed_and_one_more_is_refused(db: Session) -> None:
    # Em's voided allocation does not count: Acme holds 2 of 3.
    allocate(db, sid("vehicle:car-em"), "C1-005")
    before = allocation_count(db)
    with pytest.raises(BusinessRuleError, match=r"Acme đã dùng 3/3 chỗ ô tô"):
        allocate(db, new_vehicle(db, "giang"), "C2-001")
    assert allocation_count(db) == before


def test_limits_are_per_vehicle_type(db: Session) -> None:
    allocate(db, sid("vehicle:car-em"), "C1-005")  # cars now full
    allocate(db, new_vehicle(db, "em", "scooter"), "S2-001")  # scooters 3 of 3
    with pytest.raises(BusinessRuleError, match="3/3 chỗ xe máy"):
        allocate(db, new_vehicle(db, "binh", "scooter"), "S2-002")


def test_a_full_company_is_refused(db: Session) -> None:
    with pytest.raises(BusinessRuleError, match="Lotus đã dùng 2/2 chỗ xe máy"):
        allocate(db, new_vehicle(db, "dung", "scooter"), "S2-001")


def test_no_limit_never_blocks(db: Session) -> None:
    for space in ("C2-001", "C2-002", "C2-003"):
        allocate(db, new_vehicle(db, "mai"), space)


def test_a_limit_of_zero_refuses_every_space(db: Session) -> None:
    set_limits(db, "orchid", car_space_limit=0)
    with pytest.raises(BusinessRuleError, match="0/0"):
        allocate(db, new_vehicle(db, "mai"), "C2-001")


def test_ended_allocations_do_not_count(db: Session) -> None:
    # Lotus: Chi's car ended on 31 Oct; Dung's starts in January. 1 of 2 used.
    allocate(db, sid("vehicle:car-chi"), "C2-001")


def test_spaces_starting_later_count(db: Session) -> None:
    set_limits(db, "lotus", car_space_limit=1)
    # Dung's space starts on 1 Jan 2027, so an open-ended space from tomorrow would overlap.
    with pytest.raises(BusinessRuleError, match="1/1 chỗ ô tô"):
        allocate(db, sid("vehicle:car-chi"), "C2-001")


def test_a_period_ending_before_a_later_space_starts_fits(db: Session) -> None:
    set_limits(db, "lotus", car_space_limit=1)
    allocate(db, sid("vehicle:car-chi"), "C2-001", end=date(2026, 12, 31))


def test_spaces_that_never_overlap_count_once(db: Session) -> None:
    # Thuy's example on PR #20. Lotus (limit 2): Chi's car until 31 Dec, then Dung's from 1 Jan.
    # A second car from tomorrow, open-ended, makes 2 on every day, never 3.
    allocate(db, sid("vehicle:car-chi"), "C2-001", end=date(2026, 12, 31))
    allocate(db, new_vehicle(db, "chi"), "C2-002")
    with pytest.raises(BusinessRuleError, match=f"2/2 chỗ ô tô .* vào ngày {START:%d/%m/%Y}"):
        allocate(db, new_vehicle(db, "dung"), "C2-003")


def test_back_to_back_spaces_fit_a_limit_of_one(db: Session) -> None:
    set_limits(db, "orchid", car_space_limit=1)
    allocate(db, new_vehicle(db, "mai"), "C2-001", end=START + timedelta(days=9))
    allocate(db, new_vehicle(db, "mai"), "C2-002", start=START + timedelta(days=10))


def test_the_busiest_day_inside_the_period_is_counted(db: Session) -> None:
    # Orchid (limit 2): A days 0-10, B from day 20, C days 5-25. Days 5-10 hold A and C.
    set_limits(db, "orchid", car_space_limit=2)
    day = lambda n: START + timedelta(days=n)  # noqa: E731
    allocate(db, new_vehicle(db, "mai"), "C2-001", end=day(10))
    allocate(db, new_vehicle(db, "mai"), "C2-002", start=day(20))
    allocate(db, new_vehicle(db, "mai"), "C2-003", start=day(5), end=day(25))
    with pytest.raises(BusinessRuleError, match=f"2/2 chỗ ô tô .* vào ngày {day(5):%d/%m/%Y}"):
        allocate(db, new_vehicle(db, "mai"), "C2-004")
    # Starting after A ends, the busiest day has only B and C.
    with pytest.raises(BusinessRuleError, match=f"vào ngày {day(20):%d/%m/%Y}"):
        allocate(db, new_vehicle(db, "mai"), "C2-004", start=day(11))
    allocate(db, new_vehicle(db, "mai"), "C2-004", start=day(11), end=day(19))


def test_a_space_counts_for_the_company_it_was_created_for(db: Session) -> None:
    # Binh moves from Acme to Lotus with his car; his current space stays Acme's.
    directory.update_member(
        db, BEBEE, sid("member:binh"), MemberUpdate(company_id=sid("company:lotus")), "staff"
    )
    allocate(db, sid("vehicle:car-chi"), "C2-001")  # Lotus: 2 of 2, Binh's not counted
    allocate(db, sid("vehicle:car-em"), "C1-005")  # Acme: 3 of 3, Binh's counted
    with pytest.raises(BusinessRuleError, match="Acme đã dùng 3/3"):
        allocate(db, new_vehicle(db, "giang"), "C2-002")


def test_another_tenant_does_not_count(db: Session) -> None:
    # The second tenant has the same seed allocations; they must not fill BeBee's Acme.
    allocate(db, sid("vehicle:car-em"), "C1-005")


# Changing an allocation's dates


def test_extending_past_the_limit_is_refused(db: Session) -> None:
    set_limits(db, "lotus", car_space_limit=1)
    short = allocate(db, sid("vehicle:car-chi"), "C2-001", end=date(2026, 12, 31))
    with pytest.raises(BusinessRuleError, match="1/1 chỗ ô tô"):
        service.update_allocation(
            db, BEBEE, short.allocation_id, AllocationUpdate(end_date=None), "staff"
        )


def test_shortening_is_allowed_even_over_the_limit(db: Session) -> None:
    set_limits(db, "acme", car_space_limit=0)  # lowered below what Acme holds
    binh = sid("allocation:c1-02")
    changed = service.update_allocation(
        db, BEBEE, binh, AllocationUpdate(end_date=date(2027, 3, 31)), "staff"
    )
    assert changed.end_date == date(2027, 3, 31)


# Two approvals at once


def test_two_approvals_for_the_last_space_cannot_both_pass(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acme has room for one more car. Two staff approve one each at the same moment."""
    with Session(pg_engine) as setup:
        parking_seed.seed(setup, free_spaces=True)
        set_tenant(setup, BEBEE)
        second_car = new_vehicle(setup, "giang")

    first_is_in, release = threading.Event(), threading.Event()
    record = service.audit.record

    def hold_first_before_commit(**kwargs) -> None:
        if kwargs.get("entity") == "allocation" and not first_is_in.is_set():
            first_is_in.set()
            assert release.wait(20)
        record(**kwargs)

    monkeypatch.setattr(service.audit, "record", hold_first_before_commit)

    def approve(vehicle_id: uuid.UUID, space: str) -> str:
        with Session(pg_engine) as session:
            set_tenant(session, BEBEE)
            try:
                allocate(session, vehicle_id, space)
            except BusinessRuleError:
                return "refused"
            return "approved"

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(approve, sid("vehicle:car-em"), "C1-005")
        try:
            assert first_is_in.wait(20)
            second = pool.submit(approve, second_car, "C2-001")
            with pytest.raises(FutureTimeout):
                second.result(timeout=1)  # waits for the first one's lock on Acme
        finally:
            release.set()
        assert first.result(20) == "approved"
        assert second.result(20) == "refused"


# API


def test_api_refuses_with_the_reason(client: TestClient) -> None:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session, free_spaces=True)
    response = client.post(
        "/api/v1/parking/allocations",
        json={
            "vehicle_id": str(sid("vehicle:car-em")),
            "space_id": str(sid("space:C1-05")),
            "start_date": str(START),
            "issue_card": False,
        },
        headers={"X-Tenant-Id": str(BEBEE)},
    )
    assert response.status_code == 201  # Acme: 3 of 3
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        car = new_vehicle(session, "giang")
    refused = client.post(
        "/api/v1/parking/allocations",
        json={
            "vehicle_id": str(car),
            "space_id": str(sid("space:C2-01")),
            "start_date": str(START),
            "issue_card": False,
        },
        headers={"X-Tenant-Id": str(BEBEE)},
    )
    assert refused.status_code == 422
    assert "3/3" in refused.json()["detail"]
    assert "code" not in refused.json()  # a block, not a confirmation


# Reading the lease use (free-space check, draft, approval screen)


def test_space_use_matches_what_approval_refuses(db: Session) -> None:
    acme = sid("company:acme")
    use = service.company_space_use(db, BEBEE, acme, "car", START)
    assert (use.limit, use.used, use.room) == (3, 2, 1)
    allocate(db, sid("vehicle:car-em"), "C1-005")
    full = service.company_space_use(db, BEBEE, acme, "car", START)
    assert (full.used, full.room) == (3, 0)
    # The same count blocks the next approval.
    with pytest.raises(BusinessRuleError, match="3/3"):
        allocate(db, new_vehicle(db, "giang"), "C2-001")


def test_space_use_counts_a_space_starting_later(db: Session) -> None:
    # Lotus: Dung's car starts 1 Jan 2027, so it counts from today too.
    use = service.company_space_use(db, BEBEE, sid("company:lotus"), "car", START)
    assert (use.limit, use.used) == (2, 1)
    assert use.day == date(2027, 1, 1)


def test_space_use_without_a_limit_is_none(db: Session) -> None:
    assert service.company_space_use(db, BEBEE, sid("company:orchid"), "car", START) is None


def test_company_spaces_held_is_the_number_the_limit_check_uses(db: Session) -> None:
    """#73: the company form warns with this number when a new limit is below it."""
    acme = service.company_spaces_held(db, BEBEE, sid("company:acme"))
    assert (acme.start, acme.car, acme.scooter) == (service.tenant_today(), 2, 2)
    # Lotus: Dung's car from 1 Jan 2027 counts, as it does for the limit.
    lotus = service.company_spaces_held(db, BEBEE, sid("company:lotus"))
    assert (lotus.car, lotus.scooter) == (1, 2)
    for company in ("acme", "lotus"):
        for vehicle_type in ("car", "scooter"):
            use = service.company_space_use(
                db, BEBEE, sid(f"company:{company}"), vehicle_type, service.tenant_today()
            )
            held = service.company_spaces_held(db, BEBEE, sid(f"company:{company}"))
            assert use is not None and use.used == getattr(held, vehicle_type)
    # Orchid has no limit and no spaces; it is still counted.
    orchid = service.company_spaces_held(db, BEBEE, sid("company:orchid"))
    assert (orchid.car, orchid.scooter) == (0, 0)
    with pytest.raises(NotFoundError):
        service.company_spaces_held(db, BEBEE, uuid.uuid4())
