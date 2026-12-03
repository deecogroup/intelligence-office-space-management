"""The acceptance criteria and test scenarios of issue #23, at service and database level."""

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, ConfirmationRequiredError, ConflictError
from deeco.core.tenancy import set_tenant
from deeco.modules.directory import permissions, service
from deeco.modules.directory.audit import Action, Actor, audit
from deeco.modules.directory.models import Company, CompanyEmail, Member, MemberIdentity, Vehicle
from deeco.modules.directory.schemas import (
    CompanyCreate,
    CompanyEmailCreate,
    CompanyUpdate,
    MemberCreate,
    MemberIdentityCreate,
    MemberUpdate,
    RequestType,
    VehicleCreate,
    VehicleUpdate,
)
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
OTHER = parking_seed.OTHER_TENANT_ID
R = RequestType


def sid(key: str, tenant_id: uuid.UUID = BEBEE) -> uuid.UUID:
    return parking_seed.seed_id(tenant_id, key)


@pytest.fixture
def db(session: Session) -> Session:
    parking_seed.seed(session)
    set_tenant(session, BEBEE)
    return session


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    entries: list[dict] = []
    monkeypatch.setattr(
        service, "audit", lambda _session, action, **kw: entries.append({"action": action, **kw})
    )
    return entries


def refused(db: Session, row) -> None:
    savepoint = db.begin_nested()
    with pytest.raises(IntegrityError):
        db.add(row)
        db.flush()
    savepoint.rollback()


def add_identity(
    db: Session, channel: str, external_id: str, member: str = "anh", **fields
) -> MemberIdentity:
    identity = MemberIdentity(
        tenant_id=BEBEE,
        member_id=sid(f"member:{member}"),
        channel=channel,
        external_id=external_id,
        **fields,
    )
    db.add(identity)
    db.flush()
    return identity


def removed() -> dict:
    return {"status": "removed", "deactivated_at": datetime.now(UTC), "deactivated_reason": "x"}


# Finding members


def test_email_lookup_ignores_case_and_spaces_and_returns_the_company(db: Session) -> None:
    created = service.create_member(
        db,
        BEBEE,
        MemberCreate(
            company_id=sid("company:acme"), full_name="Anh", email="Anh.Nguyen@Example.com"
        ),
        "staff",
    )
    found = service.find_member_by_email(db, BEBEE, " anh.nguyen@example.com ")
    assert found is not None
    assert (found.id, found.role, found.company.name) == (created.id, "member", "Công ty TNHH Acme")


def test_deactivated_member_is_not_found_but_can_be_read_by_id(db: Session) -> None:
    assert service.find_member_by_email(db, BEBEE, "nam@orchid.example") is None
    member = service.get_member(db, BEBEE, sid("member:nam"))
    assert member is not None and member.deactivated_at is not None


def test_member_of_a_deactivated_company_is_not_found(db: Session) -> None:
    add_identity(db, "zalo", "zalo_mai", "mai")
    company = db.get_one(Company, sid("company:orchid"))
    company.deactivated_at, company.deactivated_reason = datetime.now(UTC), "Chuyển đi"
    db.flush()
    assert service.find_member_by_email(db, BEBEE, "mai@orchid.example") is None
    assert service.find_member_by_identity(db, BEBEE, "zalo", "zalo_mai") is None


def test_alias_address_finds_the_member(db: Session) -> None:
    add_identity(db, "email", "anh.alias@example.com")
    by_email = service.find_member_by_email(db, BEBEE, " Anh.Alias@Example.com ")
    by_identity = service.find_member_by_identity(db, BEBEE, "email", "anh.alias@example.com")
    assert by_email is not None and by_email.id == sid("member:anh")
    assert by_identity == by_email


def test_primary_address_wins_over_an_alias_even_when_deactivated(db: Session) -> None:
    add_identity(db, "email", "binh@acme.example", "anh")
    add_identity(db, "email", "nam@orchid.example", "anh")
    found = service.find_member_by_email(db, BEBEE, "binh@acme.example")
    assert found is not None and found.id == sid("member:binh")
    assert service.find_member_by_email(db, BEBEE, "nam@orchid.example") is None


def test_alias_of_a_deactivated_member_is_not_found(db: Session) -> None:
    add_identity(db, "email", "nam.alias@example.com", "nam")
    assert service.find_member_by_email(db, BEBEE, "nam.alias@example.com") is None


@pytest.mark.parametrize("channel", ["zalo", "slack", "teams", "a_future_channel"])
def test_any_channel_works_without_a_migration(db: Session, channel: str) -> None:
    add_identity(db, channel, "Account_9001")
    found = service.find_member_by_identity(db, BEBEE, channel, "Account_9001")
    assert found is not None and found.id == sid("member:anh")
    # Ids on channels other than email are case-sensitive.
    assert service.find_member_by_identity(db, BEBEE, channel, "account_9001") is None


def test_an_active_identity_belongs_to_one_member(db: Session) -> None:
    add_identity(db, "zalo", "zalo_9001")
    duplicate = {"channel": "zalo", "external_id": "zalo_9001", "member_id": sid("member:binh")}
    refused(db, MemberIdentity(tenant_id=BEBEE, **duplicate))
    found = service.find_member_by_identity(db, BEBEE, "zalo", "zalo_9001")
    assert found is not None and found.id == sid("member:anh")


def test_removed_identity_is_not_found_and_can_be_linked_again(db: Session) -> None:
    add_identity(db, "zalo", "zalo_9001", **removed())
    assert service.find_member_by_identity(db, BEBEE, "zalo", "zalo_9001") is None
    add_identity(db, "zalo", "zalo_9001", "binh")
    found = service.find_member_by_identity(db, BEBEE, "zalo", "zalo_9001")
    assert found is not None and found.id == sid("member:binh")


@pytest.mark.parametrize("external_id", ["", "   "])
def test_empty_sender_finds_nobody(db: Session, external_id: str) -> None:
    assert service.find_member_by_identity(db, BEBEE, "email", external_id) is None


def test_notice_address_never_matches_a_sender(db: Session) -> None:
    assert service.find_member_by_email(db, BEBEE, "ketoan@acme.example") is None


# Vehicles


def test_vehicle_is_found_by_plate_with_member_and_company(db: Session) -> None:
    created = service.create_vehicle(
        db,
        BEBEE,
        VehicleCreate(member_id=sid("member:binh"), plate="51F-123.45", vehicle_type="car"),
        "staff",
    )
    for typed in ("51f 12345", "51F.123.45", "51F_12345"):
        found = service.find_vehicle_by_plate(db, BEBEE, typed)
        assert found is not None
        assert (found.id, found.member.full_name, found.company.name) == (
            created.id,
            "Trần Thị Bình",
            "Công ty TNHH Acme",
        )


def test_electric_scooter_plate_is_a_different_plate(db: Session) -> None:
    def create(plate: str, confirmed: bool = False):
        data = VehicleCreate(
            member_id=sid("member:binh"),
            plate=plate,
            vehicle_type="scooter",
            plate_confirmed=confirmed,
        )
        return service.create_vehicle(db, BEBEE, data, "staff")

    plain = create("29-M1 123.45")
    electric = create("29-MĐ1 123.45", confirmed=True)
    assert plain.plate_verified and not electric.plate_verified
    assert service.find_vehicle_by_plate(db, BEBEE, "29m1 12345").id == plain.id
    assert service.find_vehicle_by_plate(db, BEBEE, "29mđ1 12345").id == electric.id


def test_plate_failing_the_format_needs_confirmation(db: Session) -> None:
    data = VehicleCreate(member_id=sid("member:binh"), plate="ABC", vehicle_type="car")
    with pytest.raises(BusinessRuleError):
        service.create_vehicle(db, BEBEE, data, "staff")
    data.plate_confirmed = True
    assert service.create_vehicle(db, BEBEE, data, "staff").plate_verified is False


def test_duplicate_plate_shows_the_owner(db: Session) -> None:
    data = VehicleCreate(member_id=sid("member:binh"), plate="51a 123 45", vehicle_type="car")
    with pytest.raises(ConflictError, match="Nguyễn Văn Anh"):
        service.create_vehicle(db, BEBEE, data, "staff")


def test_changing_to_a_taken_plate_shows_the_owner(db: Session) -> None:
    data = VehicleUpdate(plate="51A-123.45")
    with pytest.raises(ConflictError, match="Nguyễn Văn Anh"):
        service.update_vehicle(
            db, BEBEE, sid("vehicle:car-binh"), data, "staff", has_active_allocation=False
        )


def test_plate_of_a_deactivated_vehicle_is_reusable(db: Session) -> None:
    data = VehicleCreate(member_id=sid("member:anh"), plate="59-D3 111.22", vehicle_type="scooter")
    service.create_vehicle(db, BEBEE, data, "staff")
    with pytest.raises(ConflictError, match="Nguyễn Văn Anh"):
        service.reactivate_vehicle(db, BEBEE, sid("vehicle:scooter-khanh-old"), "staff")


def test_member_with_three_vehicles_lists_all_three(db: Session) -> None:
    for plate in ("51H-111.11", "51H-222.22"):
        data = VehicleCreate(member_id=sid("member:anh"), plate=plate, vehicle_type="car")
        service.create_vehicle(db, BEBEE, data, "staff")
    rows = service.list_vehicles(db, BEBEE, member_id=sid("member:anh"), include_inactive=False)
    assert len(rows) == 3


def test_search_does_not_treat_percent_as_a_wildcard_in_plates(db: Session) -> None:
    rows = service.list_vehicles(db, BEBEE, search="51%45", include_inactive=False)
    assert rows == []


def test_get_vehicle_includes_deactivated_ones(db: Session) -> None:
    vehicle = service.get_vehicle(db, BEBEE, sid("vehicle:scooter-khanh-old"))
    assert vehicle is not None and vehicle.deactivated_at is not None
    assert (vehicle.member.full_name, vehicle.company.name) == ("Hồ Gia Khánh", "Công ty CP Lotus")


# Notice addresses


def test_notice_recipients_are_the_active_addresses(db: Session) -> None:
    acme = sid("company:acme")
    db.add(CompanyEmail(tenant_id=BEBEE, company_id=acme, email="old@acme.example", **removed()))
    db.flush()
    assert set(service.get_notice_recipients(db, BEBEE, acme)) == {
        "ketoan@acme.example",
        "vanphong@acme.example",
    }


def test_notice_recipients_are_empty_without_addresses(db: Session) -> None:
    assert service.get_notice_recipients(db, BEBEE, sid("company:orchid")) == []
    assert service.get_notice_recipients(db, BEBEE, uuid.uuid4()) == []


# Permissions: the table in #23, row by row


@pytest.mark.parametrize(
    ("request_type", "administrator", "member_own", "member_colleague"),
    [
        (R.NEW_SPACE, True, True, True),
        (R.CHANGE_VEHICLE, True, True, False),
        (R.ADJUST_SPACE, True, True, False),
        (R.CANCEL_SPACE, True, False, False),
        (R.FEE_DISPUTE, True, False, False),
        (R.CARD_REPLACEMENT, True, True, False),
        (R.OTHER, True, False, False),
    ],
)
def test_permissions_table(
    db: Session,
    request_type: RequestType,
    administrator: bool,
    member_own: bool,
    member_colleague: bool,
) -> None:
    def allowed(member: str, vehicle: str) -> bool:
        result = service.check_permission(
            db, BEBEE, sid(f"member:{member}"), request_type, sid(f"vehicle:{vehicle}")
        )
        assert result.allowed is (result.code == "allowed")
        assert result.allowed or result.reason
        return result.allowed

    assert allowed("anh", "car-binh") is administrator
    assert allowed("binh", "car-binh") is member_own
    assert allowed("binh", "car-em") is member_colleague
    # No role reaches into another company.
    assert allowed("anh", "car-chi") is False


@pytest.mark.parametrize(
    ("request_type", "member", "code"),
    [
        (R.NEW_SPACE, "anh", "allowed"),
        (R.FEE_DISPUTE, "anh", "allowed"),
        (R.OTHER, "anh", "allowed"),
        (R.CHANGE_VEHICLE, "anh", "vehicle_required"),
        (R.CANCEL_SPACE, "anh", "vehicle_required"),
        (R.ADJUST_SPACE, "binh", "vehicle_required"),
        (R.CARD_REPLACEMENT, "binh", "vehicle_required"),
        (R.CANCEL_SPACE, "binh", "role_not_allowed"),
        (R.NEW_SPACE, "nam", "member_not_active"),
    ],
)
def test_permissions_without_a_vehicle(
    db: Session, request_type: RequestType, member: str, code: str
) -> None:
    assert service.check_permission(db, BEBEE, sid(f"member:{member}"), request_type).code == code


@pytest.mark.parametrize(
    "vehicle_id",
    [
        uuid.uuid4(),
        sid("vehicle:car-chi"),
        sid("vehicle:car-anh", OTHER),
        sid("vehicle:scooter-khanh-old"),
    ],
    ids=["unknown", "other-company", "other-tenant", "deactivated"],
)
def test_unusable_vehicles_all_look_the_same(db: Session, vehicle_id: uuid.UUID) -> None:
    result = service.check_permission(db, BEBEE, sid("member:anh"), R.CHANGE_VEHICLE, vehicle_id)
    assert result.code == "vehicle_not_in_company"


def test_unknown_role_gets_nothing(db: Session) -> None:
    db.get_one(Member, sid("member:binh")).role = "driver"
    db.flush()
    result = service.check_permission(db, BEBEE, sid("member:binh"), R.OTHER)
    assert result.code == "role_not_allowed"


def test_matrix_is_data_that_can_be_changed(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    changed = {R.FEE_DISPUTE: {"member": permissions.ANY}}
    monkeypatch.setattr(permissions, "matrix_for", lambda _tenant_id: changed)
    assert service.check_permission(db, BEBEE, sid("member:binh"), R.FEE_DISPUTE).allowed


# The last administrator


def test_last_administrator_is_not_demoted_without_confirmation(
    db: Session, audited: list[dict]
) -> None:
    anh = sid("member:anh")
    with pytest.raises(ConfirmationRequiredError):
        service.set_member_role(db, BEBEE, anh, "member", "staff")
    db.rollback()
    assert service.get_member(db, BEBEE, anh).role == "administrator"
    assert audited == []

    service.set_member_role(db, BEBEE, anh, "member", "staff", confirm_no_administrator=True)
    assert service.get_member(db, BEBEE, anh).role == "member"
    assert [e["action"] for e in audited] == [Action.MEMBER_ROLE_CHANGED]
    assert audited[0]["before"] == {"role": "administrator"}
    assert audited[0]["after"] == {"role": "member", "confirmed_no_administrator": True}


def test_last_administrator_is_not_moved_without_confirmation(db: Session) -> None:
    data = MemberUpdate(company_id=sid("company:lotus"))
    with pytest.raises(ConfirmationRequiredError):
        service.update_member(db, BEBEE, sid("member:anh"), data, "staff")


def test_last_administrator_is_not_deactivated_without_confirmation(db: Session) -> None:
    mai = sid("member:mai")
    with pytest.raises(ConfirmationRequiredError):
        service.deactivate_member(db, BEBEE, mai, "Nghỉ", "staff")
    db.rollback()
    done = service.deactivate_member(db, BEBEE, mai, "Nghỉ", "staff", confirm_no_administrator=True)
    assert done.deactivated_at is not None


def test_confirmation_is_not_needed_with_another_administrator(db: Session) -> None:
    service.set_member_role(db, BEBEE, sid("member:binh"), "administrator", "staff")
    assert service.set_member_role(db, BEBEE, sid("member:anh"), "member", "staff").role == "member"


def test_confirmation_does_not_override_the_vehicle_rule(db: Session) -> None:
    with pytest.raises(BusinessRuleError, match="active vehicle"):
        service.deactivate_member(
            db, BEBEE, sid("member:anh"), "Nghỉ", "staff", confirm_no_administrator=True
        )


def test_two_administrators_cannot_both_step_down_at_once(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Session(pg_engine) as setup:
        parking_seed.seed(setup)
        set_tenant(setup, BEBEE)
        service.set_member_role(setup, BEBEE, sid("member:binh"), "administrator", "staff")

    first_is_in, release = threading.Event(), threading.Event()

    def hold_first_before_commit(*_args, **_kwargs) -> None:
        if not first_is_in.is_set():
            first_is_in.set()
            assert release.wait(20)

    monkeypatch.setattr(service, "audit", hold_first_before_commit)

    def demote(member: str) -> str:
        with Session(pg_engine) as session:
            set_tenant(session, BEBEE)
            try:
                service.set_member_role(session, BEBEE, sid(f"member:{member}"), "member", "staff")
            except ConfirmationRequiredError:
                return "confirmation_required"
            return "done"

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(demote, "anh")
        try:
            assert first_is_in.wait(20)
            second = pool.submit(demote, "binh")
            with pytest.raises(FutureTimeout):
                second.result(timeout=1)  # waits for the first one's lock
        finally:
            release.set()
        assert first.result(20) == "done"
        assert second.result(20) == "confirmation_required"


# Moves and audit


def test_move_takes_the_vehicles_and_audits_both_companies(
    db: Session, audited: list[dict]
) -> None:
    acme, lotus = sid("company:acme"), sid("company:lotus")
    service.update_member(db, BEBEE, sid("member:binh"), MemberUpdate(company_id=lotus), "staff")
    vehicles = service.list_vehicles(db, BEBEE, company_id=lotus, include_inactive=False)
    assert sid("vehicle:car-binh") in {v.id for v in vehicles}
    (entry,) = audited
    assert (entry["action"], entry["before"], entry["after"]) == (
        Action.MEMBER_MOVED,
        {"company_id": str(acme)},
        {"company_id": str(lotus)},
    )


def test_transfer_audits_both_owners(db: Session, audited: list[dict]) -> None:
    data = VehicleUpdate(member_id=sid("member:hoa"))
    service.update_vehicle(
        db, BEBEE, sid("vehicle:car-chi"), data, "staff", has_active_allocation=False
    )
    (entry,) = audited
    assert (entry["action"], entry["before"], entry["after"]) == (
        Action.VEHICLE_TRANSFERRED,
        {"member_id": str(sid("member:chi"))},
        {"member_id": str(sid("member:hoa"))},
    )


def test_every_kind_of_write_is_audited(db: Session, audited: list[dict]) -> None:
    company = service.create_company(db, BEBEE, CompanyCreate(name="Mới"), "staff").id
    service.update_company(db, BEBEE, company, CompanyUpdate(phone="028"), "staff")
    member = service.create_member(
        db, BEBEE, MemberCreate(company_id=company, full_name="M", email="m@x.example.com"), "staff"
    ).id
    service.update_member(db, BEBEE, member, MemberUpdate(phone="0909"), "staff")
    service.set_member_role(db, BEBEE, member, "administrator", "staff")
    data = VehicleCreate(member_id=member, plate="51H-333.33", vehicle_type="car")
    vehicle = service.create_vehicle(db, BEBEE, data, "staff").id
    free = {"has_active_allocation": False}
    service.update_vehicle(db, BEBEE, vehicle, VehicleUpdate(brand_model="VF8"), "staff", **free)
    service.update_vehicle(
        db, BEBEE, vehicle, VehicleUpdate(member_id=sid("member:hoa")), "staff", **free
    )
    service.deactivate_vehicle(db, BEBEE, vehicle, "Bán xe", "staff", **free)
    service.reactivate_vehicle(db, BEBEE, vehicle, "staff")
    service.deactivate_member(db, BEBEE, member, "Nghỉ", "staff", confirm_no_administrator=True)
    service.deactivate_company(db, BEBEE, company, "Chuyển", "staff")
    service.reactivate_company(db, BEBEE, company, "staff")
    service.reactivate_member(db, BEBEE, member, "staff")
    email = service.add_company_email(
        db, BEBEE, company, CompanyEmailCreate(email="kt@x.example.com"), "staff"
    ).id
    service.remove_company_email(db, BEBEE, company, email, "Sai", "staff")
    data = MemberIdentityCreate(channel="zalo", external_id="0909")
    identity = service.add_identity(db, BEBEE, member, data, "staff").id
    service.remove_identity(db, BEBEE, member, identity, "Đổi số", "staff")
    # The reactivated member is the company's only administrator again.
    move = MemberUpdate(company_id=sid("company:lotus"), confirm_no_administrator=True)
    service.update_member(db, BEBEE, member, move, "system")

    assert {e["action"] for e in audited} == set(Action)
    assert all(e["entity_type"] == e["action"].split(".")[1] for e in audited)
    assert audited[-1]["actor"] == Actor.system()


def test_saving_without_a_change_writes_no_entry(db: Session, audited: list[dict]) -> None:
    service.update_member(db, BEBEE, sid("member:binh"), MemberUpdate(role="member"), "staff")
    assert audited == []


def test_audit_log_lines_hold_no_personal_data(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("deeco.audit")
    # Alembic's logging setup in the fixture may disable existing loggers.
    logger.disabled = False
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        service.update_member(
            db, BEBEE, sid("member:binh"), MemberUpdate(email="private@example.com"), "staff"
        )
        data = VehicleCreate(member_id=sid("member:binh"), plate="51H-444.44", vehicle_type="car")
        service.create_vehicle(db, BEBEE, data, "staff")
    assert "directory.member.updated" in caplog.text
    assert "private@example.com" not in caplog.text
    assert "51H44444" not in caplog.text and "51H-444.44" not in caplog.text


def test_audit_refuses_to_run_without_a_tenant(session: Session) -> None:
    with pytest.raises(RuntimeError):
        audit(
            session,
            Action.COMPANY_UPDATED,
            entity_type="company",
            entity_id=uuid.uuid4(),
            actor=Actor.staff("staff"),
        )


# Constraints


def test_member_needs_a_company_but_not_an_email(db: Session) -> None:
    refused(db, Member(tenant_id=BEBEE, full_name="X", email="x@x.example"))
    # The email became optional on 25 Nov 2026 (#26): the parking list has no email column.
    db.add(Member(tenant_id=BEBEE, full_name="X", company_id=sid("company:acme")))
    db.flush()
    db.rollback()


def test_vehicle_needs_a_member_and_has_no_company(db: Session) -> None:
    assert "company_id" not in Vehicle.__table__.columns
    refused(
        db,
        Vehicle(
            tenant_id=BEBEE,
            plate="51H55555",
            plate_raw="51H55555",
            plate_verified=True,
            vehicle_type="car",
        ),
    )


def test_notice_address_is_unique_while_active(db: Session) -> None:
    acme = sid("company:acme")
    address = {"tenant_id": BEBEE, "company_id": acme, "email": "ketoan@acme.example"}
    refused(db, CompanyEmail(**address))
    refused(db, CompanyEmail(**{**address, "email": "Upper@acme.example"}))
    db.add(CompanyEmail(**address, **removed()))
    db.flush()


def test_status_and_removal_stay_in_step(db: Session) -> None:
    acme = sid("company:acme")
    address = {"tenant_id": BEBEE, "company_id": acme, "email": "x@acme.example"}
    refused(db, CompanyEmail(**address, status="removed"))
    refused(db, CompanyEmail(**address, deactivated_at=datetime.now(UTC), deactivated_reason="x"))


def test_email_identity_is_stored_lower_case(db: Session) -> None:
    identity = {"channel": "email", "external_id": "Up@x.example", "member_id": sid("member:anh")}
    refused(db, MemberIdentity(tenant_id=BEBEE, **identity))


def test_rows_cannot_point_at_another_tenants_parent(db: Session) -> None:
    acme, anh = sid("company:acme", OTHER), sid("member:anh", OTHER)
    refused(db, CompanyEmail(tenant_id=BEBEE, company_id=acme, email="a@x.example"))
    refused(db, MemberIdentity(tenant_id=BEBEE, member_id=anh, channel="zalo", external_id="z"))


def test_inserts_without_a_tenant_fail(db: Session) -> None:
    refused(db, Company(name="No tenant"))
    refused(db, CompanyEmail(company_id=sid("company:acme"), email="n@x.example"))
    refused(db, MemberIdentity(member_id=sid("member:anh"), channel="zalo", external_id="n"))


# Tenant isolation, as a normal role: row-level security does not apply to superusers.

ROLE = "directory_app_test"
MODELS = (Company, CompanyEmail, Member, MemberIdentity, Vehicle)


@pytest.fixture
def as_app_role(pg_engine: Engine) -> Engine:
    with Session(pg_engine) as session:
        parking_seed.seed(session)
        set_tenant(session, BEBEE)
        add_identity(session, "zalo", "zalo_9001")
        schema = session.scalar(text("SELECT current_schema()"))
        session.execute(
            text(
                f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{ROLE}')"
                f" THEN CREATE ROLE {ROLE} NOLOGIN; END IF; END $$"
            )
        )
        session.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO {ROLE}'))
        session.execute(
            text(
                f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO {ROLE}'
            )
        )
        session.commit()
    return pg_engine


def test_another_tenant_finds_nothing_even_asking_by_bebee_id(as_app_role: Engine) -> None:
    with Session(as_app_role) as session:
        session.execute(text(f"SET LOCAL ROLE {ROLE}"))
        set_tenant(session, OTHER)
        for model in MODELS:
            assert set(session.scalars(select(model.tenant_id))) <= {OTHER}, model
        anh = sid("member:anh")
        assert service.find_member_by_email(session, BEBEE, "anh@acme.example") is None
        assert service.find_member_by_identity(session, BEBEE, "zalo", "zalo_9001") is None
        assert service.find_vehicle_by_plate(session, BEBEE, "51A-123.45") is None
        assert service.get_notice_recipients(session, BEBEE, sid("company:acme")) == []
        assert service.get_member(session, BEBEE, anh) is None
        assert service.check_permission(session, BEBEE, anh, R.NEW_SPACE).allowed is False


@pytest.mark.parametrize("model", MODELS)
def test_no_tenant_means_no_rows(as_app_role: Engine, model) -> None:
    with Session(as_app_role) as session:
        session.execute(text(f"SET LOCAL ROLE {ROLE}"))
        assert session.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize("model", MODELS)
def test_another_tenant_cannot_change_rows(as_app_role: Engine, model) -> None:
    table = model.__tablename__
    with Session(as_app_role) as session:
        session.execute(text(f"SET LOCAL ROLE {ROLE}"))
        set_tenant(session, OTHER)
        where = {"tenant": BEBEE}
        update = f"UPDATE {table} SET updated_at = now() WHERE tenant_id = :tenant"
        assert session.execute(text(update), where).rowcount == 0
        delete = f"DELETE FROM {table} WHERE tenant_id = :tenant"
        assert session.execute(text(delete), where).rowcount == 0


def test_another_tenant_cannot_insert_rows(as_app_role: Engine) -> None:
    rows = (
        CompanyEmail(tenant_id=BEBEE, company_id=sid("company:acme"), email="b@x.example"),
        MemberIdentity(
            tenant_id=BEBEE, member_id=sid("member:anh"), channel="zalo", external_id="b"
        ),
    )
    for row in rows:
        with Session(as_app_role) as session:
            session.execute(text(f"SET LOCAL ROLE {ROLE}"))
            set_tenant(session, OTHER)
            session.add(row)
            with pytest.raises(DBAPIError, match="row-level security"):
                session.flush()


def test_seed_loads_twice_without_duplicates(session: Session) -> None:
    parking_seed.seed(session)
    parking_seed.seed(session)
    for model, per_tenant in ((Company, 3), (CompanyEmail, 3), (Member, 11), (Vehicle, 10)):
        counts = dict(
            session.execute(select(model.tenant_id, func.count()).group_by(model.tenant_id)).all()
        )
        assert counts == {BEBEE: per_tenant, OTHER: per_tenant}, model
    orchid = session.get_one(Company, sid("company:orchid"))
    assert orchid.language == "en"
    contacts = select(Member.company_id).where(
        Member.tenant_id == BEBEE, Member.is_company_contact, Member.deactivated_at.is_(None)
    )
    assert len(set(session.scalars(contacts))) == 3
