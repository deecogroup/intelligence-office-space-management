"""US-10 (#51): the vehicle change a Change vehicle email proposes.

The AI has read the email (US-03): plate, brand and model, start date, each checked by
code. These tests cover what code proposes from that, and that it never changes data;
Parking's own tests cover the change itself.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service
from deeco.modules.channels.analysis import DateValue, Extracted, PlateValue
from deeco.modules.channels.models import Request, RequestMessage
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import AllocationVehicle, Card
from deeco.modules.parking.schemas import AllocationCreate
from deeco.modules.parking.service import create_allocation, tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def plate(text: str) -> PlateValue:
    normalized = directory.normalize_plate(text)
    return PlateValue(
        text=text, normalized=normalized, verified=directory.check_plate_format(normalized)
    )


def request_for(
    client: TestClient,
    member: str | None = "giang",
    *,
    new_plate: str | None = "59-K1 777.88",
    start: DateValue | None = None,
    model: str | None = "Honda Lead",
    request_type: str = "change_vehicle",
    owner: str | None = None,
    owner_email: str | None = None,
) -> str:
    """A labelled Change vehicle request, as US-03 leaves it."""
    if start is None:
        today = tenant_today()
        start = DateValue(text=f"{today:%d/%m/%Y}", value=today, source="text")
    extracted = Extracted(
        vehicle_type=None,
        plate=plate(new_plate) if new_plate else None,
        start_date=start,
        end_date=None,
        notice_number=None,
        missing_fields=[],
        unclear=False,
        not_found=[],
        vehicle_model=model,
        vehicle_owner=owner,
        owner_email=owner_email,
    )
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        number = (session.scalar(select(func.max(Request.request_number))) or 0) + 1
        request = Request(
            tenant_id=BEBEE,
            request_number=number,
            status="ai_draft_ready",
            type=request_type,
            extracted=extracted.model_dump(mode="json"),
            sender_external_id="sender@example.com",
            member_id=uuid.UUID(sid(f"member:{member}")) if member else None,
        )
        session.add(request)
        session.commit()
        return str(request.id)


def add_message(client: TestClient, request_id: str, body: str) -> None:
    """The customer's email on the request, as ingestion stores it."""
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        account = service.create_channel_account(
            session,
            BEBEE,
            channel="email",
            external_id=f"vc-{uuid.uuid4().hex[:8]}@bebee.example",
            display_name="Test",
            secret_ref=None,
            actor="system",
        )
        session.add(
            RequestMessage(
                tenant_id=BEBEE,
                request_id=uuid.UUID(request_id),
                channel="email",
                channel_account_id=account.id,
                direction="in",
                external_message_id=uuid.uuid4().hex,
                sender_external_id="sender@example.com",
                received_at=datetime.now(UTC),
                body_text=body,
                has_text=True,
            )
        )
        session.commit()


def add_vehicle(client: TestClient, member: str = "giang", **fields) -> str:
    data = {"plate": "59-K1 777.88", "vehicle_type": "scooter", "brand_model": "Honda Lead"}
    data.update(fields)
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        vehicle = directory.create_vehicle(
            session, BEBEE, VehicleCreate(member_id=sid(f"member:{member}"), **data), "staff"
        )
    return str(vehicle.id)


def propose(client: TestClient, request_id: str, **params):
    return client.get(
        f"/api/v1/requests/{request_id}/vehicle-change", params=params, headers=HEADERS
    )


def codes(body: dict) -> list[str]:
    return [s["code"] for s in body["steps"]]


def counts(client: TestClient) -> tuple[int, int]:
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        history = session.scalar(select(func.count()).select_from(AllocationVehicle))
        cards = session.scalar(select(func.count()).where(Card.status == "active"))
    return history, cards


def test_proposes_the_new_plate_on_the_customers_space(seeded: TestClient) -> None:
    """AC 1: the AI finds the new plate and proposes the switch on the existing space."""
    new = add_vehicle(seeded)
    before = counts(seeded)
    body = propose(seeded, request_for(seeded)).json()
    assert body["ready"] is True and body["steps"] == []
    assert body["new_vehicle"]["vehicle_id"] == new
    assert (body["new_vehicle"]["plate"], body["new_vehicle"]["brand_model"]) == (
        "59-K1 777.88",
        "Honda Lead",
    )
    assert body["allocation_id"] == sid("allocation:s1-01")
    assert body["effective_date"] == tenant_today().isoformat()
    assert body["permission"]["allowed"] is True
    review = body["review"]
    assert review["current_vehicle"]["plate"] == "59-B1 234.56"
    assert review["current_card"]["code"] == "0004"
    assert review["blocked_reason"] is None
    # It never changes data.
    assert counts(seeded) == before


def test_staff_approve_the_proposal_through_parking(seeded: TestClient) -> None:
    """AC 1-2: staff check plate and date, then approve; the change keeps the request id."""
    new = add_vehicle(seeded)
    request_id = request_for(seeded)
    body = propose(seeded, request_id).json()
    approved = seeded.post(
        f"/api/v1/parking/allocations/{body['allocation_id']}/vehicle-change",
        json={
            "new_vehicle_id": new,
            "effective_date": body["effective_date"],
            "source_request_id": request_id,
        },
        headers=HEADERS,
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["allocation"]["plate"] == "59-K1 777.88"


def test_a_plate_not_in_directory_says_which_vehicle_to_create(seeded: TestClient) -> None:
    body = propose(seeded, request_for(seeded, new_plate="59-K1 555.66")).json()
    assert body["new_vehicle"] is None
    assert codes(body) == ["create_vehicle"]
    suggestion = body["vehicle_to_create"]
    assert suggestion == {
        "member_id": sid("member:giang"),
        "owner_name": None,
        "owner_email": None,
        "plate": "59-K1 555.66",
        "plate_verified": True,
        "brand_model": "Honda Lead",
        "vehicle_type": "scooter",
    }
    assert body["allocation_id"] == sid("allocation:s1-01")


def test_a_plate_in_the_wrong_format_is_unverified(seeded: TestClient) -> None:
    """Scenario 7: shown as unverified and staff must confirm."""
    body = propose(seeded, request_for(seeded, new_plate="NG-0123")).json()
    assert body["plate"]["verified"] is False
    assert codes(body) == ["plate_unverified", "create_vehicle"]
    assert body["vehicle_to_create"]["plate_verified"] is False


def test_two_spaces_without_saying_which_needs_a_choice(seeded: TestClient) -> None:
    """Scenario 8: staff must choose before approving."""
    new = add_vehicle(seeded)
    with Session(seeded.app.state.engine) as session:
        parking_seed.seed_free_spaces(session, BEBEE)
        session.commit()
        set_tenant(session, BEBEE)
        second = add_vehicle(seeded, plate="59-K1 999.00")
        create_allocation(
            session,
            BEBEE,
            AllocationCreate(
                vehicle_id=second,
                space_id=sid("space:S2-01"),
                start_date=tenant_today() + timedelta(days=2),
                issue_card=False,
            ),
            "staff",
        )
    third = add_vehicle(seeded, plate="59-K1 111.00")
    request_id = request_for(seeded, new_plate="59-K1 111.00")
    body = propose(seeded, request_id).json()
    assert codes(body) == ["choose_allocation"]
    assert body["allocation_id"] is None and body["review"] is None
    assert sorted(a["space_number"] for a in body["allocations"]) == ["S1-001", "S2-001"]
    chosen = propose(seeded, request_id, allocation_id=sid("allocation:s1-01")).json()
    assert chosen["ready"] is True and chosen["new_vehicle"]["vehicle_id"] == third
    assert new != third
    # #87: an email naming the space (or the plate on it now) needs no choice.
    for written in ("đổi xe ở chỗ s2 001 sang 59-K1 111.00", "thay xe 59-K1 999.00"):
        named = request_for(seeded, new_plate="59-K1 111.00")
        add_message(seeded, named, written)
        body = propose(seeded, named).json()
        s2 = next(a for a in body["allocations"] if a["space_number"] == "S2-001")
        assert body["allocation_id"] == s2["allocation_id"], written
        assert "choose_allocation" not in codes(body)


def test_a_missing_effective_date_is_a_question(seeded: TestClient) -> None:
    add_vehicle(seeded)
    missing = DateValue(text="", value=None, source=None)
    body = propose(seeded, request_for(seeded, start=missing)).json()
    assert codes(body) == ["effective_date_missing"]
    assert body["review"] is None


def test_an_ambiguous_date_is_left_to_staff(seeded: TestClient) -> None:
    add_vehicle(seeded)
    both = DateValue(
        text="03/04",
        value=None,
        source=None,
        ambiguous=True,
        candidates=[date(2027, 4, 3), date(2027, 3, 4)],
    )
    body = propose(seeded, request_for(seeded, start=both)).json()
    assert codes(body) == ["effective_date_ambiguous"]
    assert body["effective_date"] is None
    assert body["effective_date_candidates"] == ["2027-04-03", "2027-03-04"]


def test_a_past_date_is_a_warning(seeded: TestClient) -> None:
    """Scenario 9."""
    add_vehicle(seeded)
    past = tenant_today() - timedelta(days=4)
    start = DateValue(text=f"{past:%d/%m/%Y}", value=past, source="text")
    body = propose(seeded, request_for(seeded, start=start)).json()
    assert codes(body) == ["confirm"]
    assert "đã qua" in body["steps"][0]["message"]


@pytest.mark.parametrize(
    ("vehicle", "code", "reason"),
    [
        ({"plate": "51K-111.22", "vehicle_type": "car"}, "blocked", "Điều chỉnh chỗ"),
        # Giang is a member: not allowed is the reason, before any space is looked at (#84).
        ({"member": "linh"}, "not_authorised", "only for their own vehicles"),
    ],
)
def test_a_refused_change_says_why(
    seeded: TestClient, vehicle: dict, code: str, reason: str
) -> None:
    """Scenario 6 through the proposal: other type, or another member's vehicle."""
    add_vehicle(seeded, **vehicle)
    body = propose(seeded, request_for(seeded, new_plate=vehicle.get("plate", "59-K1 777.88")))
    steps = body.json()["steps"]
    assert any(s["code"] == code and reason in s["message"] for s in steps)


def test_a_member_cannot_change_a_colleagues_vehicle(seeded: TestClient) -> None:
    """Directory permissions: a member only for their own vehicles."""
    add_vehicle(seeded)  # Giang's
    body = propose(seeded, request_for(seeded, member="binh")).json()
    assert "not_authorised" in codes(body)
    assert body["permission"]["allowed"] is False


def test_an_administrator_may_ask_for_a_colleague(seeded: TestClient) -> None:
    add_vehicle(seeded)  # Giang's; Anh is Acme's administrator
    body = propose(seeded, request_for(seeded, member="anh")).json()
    assert body["permission"]["allowed"] is True
    assert body["allocation_id"] == sid("allocation:s1-01")
    assert body["ready"] is True


def test_a_colleagues_vehicle_without_a_space_is_a_transfer(seeded: TestClient) -> None:
    """DC-84: an administrator names a colleague's vehicle that has no space; the proposal
    says it would be a transfer, not that the holder has no space."""
    add_vehicle(seeded, member="em", plate="51M-777.00", vehicle_type="car")
    body = propose(seeded, request_for(seeded, member="anh", new_plate="51M-777.00")).json()
    assert body["permission"]["allowed"] is True
    assert codes(body) == ["blocked"]
    assert "chuyển nhượng" in body["steps"][0]["message"]
    assert body["allocations"] == [] and body["ready"] is False


def test_the_plate_already_on_the_space_says_what_to_check(seeded: TestClient) -> None:
    """DC-84: the email's "new" plate is Giang's scooter on S1-001 now (59-B1 234.56)."""
    body = propose(seeded, request_for(seeded, new_plate="59-B1 234.56")).json()
    assert codes(body) == ["same_vehicle"]
    assert "hỏi lại khách biển số xe mới" in body["steps"][0]["message"]
    assert body["ready"] is False


def test_a_colleagues_new_plate_goes_on_the_colleagues_space(seeded: TestClient) -> None:
    """#85: Acme's administrator asks for Bình's new car (not in Directory yet): Bình's
    space C1-002 and Bình as the owner to create, by email or by full name."""
    binh = sid("member:binh")
    for named in ({"owner_email": "binh@acme.example"}, {"owner": "Tran Thi Binh"}):
        rid = request_for(seeded, member="anh", new_plate="51K-222.33", model="Kia K3", **named)
        body = propose(seeded, rid).json()
        assert [a["member_id"] for a in body["allocations"]] == [binh]
        assert body["vehicle_to_create"]["member_id"] == binh
        assert body["permission"]["allowed"] is True
        assert codes(body) == ["create_vehicle"]


def test_a_member_may_not_ask_for_a_colleagues_new_plate(seeded: TestClient) -> None:
    """#85: the same request from Giang, a plain member: refused, on Bình's vehicle now."""
    rid = request_for(seeded, member="giang", new_plate="51K-222.33", owner="Trần Thị Bình")
    body = propose(seeded, rid).json()
    assert body["permission"]["allowed"] is False
    assert "not_authorised" in codes(body) and body["ready"] is False


def test_an_owner_who_is_not_a_member_of_the_company_is_asked_about(
    seeded: TestClient,
) -> None:
    """#85: a name no member has, or a member of another company: a step for staff, not
    the sender's space."""
    for named in ({"owner": "Lê Văn Lạ"}, {"owner_email": "khanh@lotus.example"}):
        rid = request_for(seeded, member="anh", new_plate="51K-222.33", **named)
        body = propose(seeded, rid).json()
        assert codes(body) == ["owner_unknown"]
        assert body["allocations"] == [] and body["vehicle_to_create"] is None


def test_the_senders_own_name_keeps_the_senders_space(seeded: TestClient) -> None:
    """#85: no one else named (the sender's name, or part of it): unchanged."""
    giang = sid("member:giang")
    for owner in ("Đặng Hoàng Giang", "Giang"):
        body = propose(seeded, request_for(seeded, owner=owner)).json()
        assert body["vehicle_to_create"]["member_id"] == giang
        assert codes(body) == ["create_vehicle"]


def test_an_unknown_sender_or_missing_plate_stops_early(seeded: TestClient) -> None:
    unknown = propose(seeded, request_for(seeded, member=None)).json()
    assert codes(unknown) == ["unknown_sender"]
    no_plate = propose(seeded, request_for(seeded, new_plate=None)).json()
    assert codes(no_plate)[0] == "plate_missing"


def test_only_change_vehicle_requests_have_a_proposal(seeded: TestClient) -> None:
    response = propose(seeded, request_for(seeded, request_type="new_space"))
    assert response.status_code == 422
    assert propose(seeded, str(uuid.uuid4())).status_code == 404


# --- #95: a refused change, and the reply that tells the customer why -------------------


def refusal(client: TestClient, rid: str) -> dict:
    body = propose(client, rid).json()
    assert body["ready"] is False
    return body["refusal"]


def test_another_type_is_refused_with_a_reply(seeded: TestClient) -> None:
    """#95: Giang's own car on scooter space S1-001: the reply says why, in code's words."""
    add_vehicle(seeded, plate="51K-111.22", vehicle_type="car")
    got = refusal(seeded, request_for(seeded, new_plate="51K-111.22"))
    assert got["reason"] == "other_type"
    vi, en = got["drafts"]
    assert (vi["language"], en["language"]) == ("vi", "en")
    assert vi["body"].startswith("Kính gửi Đặng Hoàng Giang - Công ty TNHH Acme,")
    for text in ("S1-001", "51K-111.22", "dành cho xe máy", "là ô tô", "điều chỉnh chỗ đậu"):
        assert text in vi["body"]
    assert "space S1-001 is for a scooter and 51K-111.22 is a car" in en["body"]


def test_another_type_is_refused_even_with_a_date_too_early(seeded: TestClient) -> None:
    """#84 (staging request 49): S1-001's vehicle started on the date asked, so the date is
    too early; the car still gets the other-type refusal, which is what the customer needs."""
    add_vehicle(seeded, plate="51K-111.22", vehicle_type="car")
    early = DateValue(text="01/05/2026", value=date(2026, 5, 1), source="text")
    got = refusal(seeded, request_for(seeded, new_plate="51K-111.22", start=early))
    assert got["reason"] == "other_type"


def test_another_members_vehicle_is_refused_without_naming_them(seeded: TestClient) -> None:
    """#95: Giang (a member) names Linh's scooter: a member asks only for their own vehicles,
    which is what the customer hears first; Linh is never named."""
    add_vehicle(seeded, member="linh")
    got = refusal(seeded, request_for(seeded))
    assert got["reason"] == "not_allowed"
    for draft in got["drafts"]:
        assert "Linh" not in draft["body"] and "59-K1 777.88" in draft["body"]


def test_a_member_without_a_space_is_refused_on_any_space(seeded: TestClient) -> None:
    """#84 S8 (staging request 54): Em, a member with no space, names Giang's scooter. The
    Review page asks with the space it picked (S1-001, Giang's): still the refusal, not "not
    the holder's space", and no "no space" step beside it."""
    rid = request_for(seeded, member="em", new_plate="59-B1 234.56")
    for params in ({}, {"allocation_id": sid("allocation:s1-01")}):
        response = propose(seeded, rid, **params)
        assert response.status_code == 200, response.text
        body = response.json()
        assert codes(body) == ["not_authorised"], params
        assert body["refusal"]["reason"] == "not_allowed"
        assert "Giang" not in body["refusal"]["drafts"][0]["body"]


def test_a_colleagues_vehicle_without_a_space_is_refused(seeded: TestClient) -> None:
    """#95 with DC-84: the administrator names Em's car, and Em holds no space."""
    add_vehicle(seeded, member="em", plate="51M-777.00", vehicle_type="car")
    got = refusal(seeded, request_for(seeded, member="anh", new_plate="51M-777.00"))
    assert got["reason"] == "not_holders_vehicle"
    assert all("Em" not in d["body"].split(",", 1)[1] for d in got["drafts"])
    assert got["drafts"][0]["body"].startswith("Kính gửi Nguyễn Văn Anh - Công ty TNHH Acme,")


def test_a_member_asking_for_a_colleagues_vehicle_is_refused(seeded: TestClient) -> None:
    add_vehicle(seeded)  # Giang's; Bình is a plain member
    got = refusal(seeded, request_for(seeded, member="binh"))
    assert got["reason"] == "not_allowed"
    assert "quản trị viên của công ty" in got["drafts"][0]["body"]
    assert "company administrator" in got["drafts"][1]["body"]


def test_another_companys_plate_is_refused_without_naming_it(seeded: TestClient) -> None:
    """#95: Hoa's scooter (Lotus) named by Giang (Acme): not registered to the company."""
    add_vehicle(seeded, member="hoa")
    got = refusal(seeded, request_for(seeded))
    assert got["reason"] == "not_in_company"
    for draft in got["drafts"]:
        assert "Lotus" not in draft["body"] and "Hoa" not in draft["body"]
    assert "không được đăng ký cho công ty" in got["drafts"][0]["body"]


def test_the_reply_comes_in_the_customers_language_first(seeded: TestClient) -> None:
    add_vehicle(seeded, plate="51K-111.22", vehicle_type="car")
    rid = request_for(seeded, new_plate="51K-111.22")
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        session.get(Request, uuid.UUID(rid)).language = "en"
        session.commit()
    drafts = refusal(seeded, rid)["drafts"]
    assert [d["language"] for d in drafts] == ["en", "vi"]
    assert drafts[0]["body"].startswith("Dear Đặng Hoàng Giang - Công ty TNHH Acme,")


def test_staffs_own_problems_are_not_a_refusal(seeded: TestClient) -> None:
    """A change that can go ahead, or waits on staff (a date to ask), is not refused."""
    add_vehicle(seeded)
    assert propose(seeded, request_for(seeded)).json()["refusal"] is None
    missing = DateValue(text="", value=None, source=None)
    body = propose(seeded, request_for(seeded, start=missing)).json()
    assert body["ready"] is False and body["refusal"] is None


# --- #97: a vehicle that already has its own space, asked for on someone else's ---------
# Giang's scooter 59-B1 234.56 is on Giang's S1-001; S1-004 is Linh's (59-E4 567.89).

GIANGS = "59-B1 234.56"


@pytest.mark.parametrize(
    "written",
    [
        f"Chào BeBee, đổi xe ở chỗ S1-004 sang xe máy biển {GIANGS} từ hôm nay.",
        f"Chào BeBee, đổi xe 59-E4 567.89 sang xe máy biển {GIANGS} từ hôm nay.",
    ],
)
def test_an_administrator_naming_another_space_is_refused(seeded: TestClient, written) -> None:
    """#97 (staging request 42): Anh (administrator) asks for Giang's scooter on Linh's space,
    by its number or by the plate on it: a transfer, refused, never "already on S1-001"."""
    rid = request_for(seeded, member="anh", new_plate=GIANGS)
    add_message(seeded, rid, written)
    body = propose(seeded, rid).json()
    assert codes(body) == ["blocked"] and "chuyển nhượng" in body["steps"][0]["message"]
    assert body["ready"] is False and body["review"] is None
    assert body["allocation_id"] is None
    got = body["refusal"]
    assert got["reason"] == "not_holders_vehicle"
    for draft in got["drafts"]:
        # The space the customer named; never Giang or Linh (PDPL).
        assert "S1-004" in draft["body"] and GIANGS in draft["body"]
        for name in ("Giang", "Linh", "S1-001"):
            assert name not in draft["body"]


def test_the_owner_naming_another_space_is_refused(seeded: TestClient) -> None:
    """#97: Giang's own scooter, asked for on Linh's S1-004: also a transfer."""
    rid = request_for(seeded, new_plate=GIANGS)
    add_message(seeded, rid, f"Em đổi xe ở chỗ S1-004 sang xe máy biển {GIANGS} từ hôm nay.")
    assert refusal(seeded, rid)["reason"] == "not_holders_vehicle"


def test_staff_picking_another_space_get_the_refusal(seeded: TestClient) -> None:
    """#97: staff pick Linh's S1-004 by hand: the refusal, not only an error."""
    rid = request_for(seeded, member="anh", new_plate=GIANGS)
    response = propose(seeded, rid, allocation_id=sid("allocation:s1-04"))
    assert response.status_code == 200, response.text
    got = response.json()["refusal"]
    assert got["reason"] == "not_holders_vehicle" and "S1-004" in got["drafts"][0]["body"]
    # A space of another company is still not this request's.
    other = propose(seeded, rid, allocation_id=sid("allocation:s1-02"))
    assert other.status_code == 422


def test_the_holders_own_space_is_unchanged(seeded: TestClient) -> None:
    """#97 leaves alone: the email names the holder's own space, or no space (the plate is
    on it already), and a colleague's vehicle asked for on that colleague's space (#85)."""
    for written in (f"đổi xe ở chỗ S1-001 sang {GIANGS}", f"đổi xe sang {GIANGS}"):
        rid = request_for(seeded, member="anh", new_plate=GIANGS)
        add_message(seeded, rid, written)
        body = propose(seeded, rid).json()
        assert codes(body) == ["same_vehicle"], written
        assert body["refusal"] is None
    add_vehicle(seeded)  # Giang's new Honda Lead
    rid = request_for(seeded, member="anh")
    add_message(seeded, rid, "đổi xe ở chỗ S1-001 sang 59-K1 777.88")
    body = propose(seeded, rid).json()
    assert body["ready"] is True and body["allocation_id"] == sid("allocation:s1-01")


def test_the_plate_on_the_space_comes_with_a_question(seeded: TestClient) -> None:
    """#97: the "new" plate is the one on S1-001 now: code drafts the reply that asks for the
    new vehicle, the customer's language first; no refusal."""
    body = propose(seeded, request_for(seeded, new_plate=GIANGS)).json()
    assert codes(body) == ["same_vehicle"] and body["refusal"] is None
    question = body["question"]
    assert question["reason"] == "same_vehicle"
    vi, en = question["drafts"]
    assert (vi["language"], en["language"]) == ("vi", "en")
    assert vi["body"].startswith("Kính gửi Đặng Hoàng Giang - Công ty TNHH Acme,")
    for draft in (vi, en):
        assert GIANGS in draft["body"] and "S1-001" in draft["body"]
    # The plate only (DC-41): the brand and model are never asked for.
    assert "biển số của xe mới" in vi["body"]
    assert "new vehicle's plate number." in en["body"]


def test_no_question_after_this_requests_change_or_with_a_refusal(seeded: TestClient) -> None:
    """#97: once staff approved this request's change the plate is on the space because of
    it (DC-88): nothing to ask. A refused change has no question either."""
    new = add_vehicle(seeded)
    rid = request_for(seeded)
    body = propose(seeded, rid).json()
    assert body["question"] is None
    approved = seeded.post(
        f"/api/v1/parking/allocations/{body['allocation_id']}/vehicle-change",
        json={
            "new_vehicle_id": new,
            "effective_date": body["effective_date"],
            "source_request_id": rid,
        },
        headers=HEADERS,
    )
    assert approved.status_code == 200, approved.text
    after = propose(seeded, rid).json()
    assert codes(after) == ["same_vehicle"] and after["done_changes"]
    assert after["question"] is None
    refused = request_for(seeded, member="anh", new_plate=GIANGS)
    add_message(seeded, refused, f"đổi xe ở chỗ S1-004 sang {GIANGS}")
    assert propose(seeded, refused).json()["question"] is None
