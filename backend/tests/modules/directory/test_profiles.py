"""Company and member detail panels (#60): notice addresses and member identities."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/directory"


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def call(client: TestClient, method: str, path: str, body: dict | None = None):
    return client.request(method, f"{API}/{path}", json=body, headers=HEADERS)


def test_company_detail(seeded: TestClient) -> None:
    company = call(seeded, "GET", f"companies/{sid('company:acme')}").json()
    assert (company["name"], company["member_count"], company["vehicle_count"]) == (
        "Công ty TNHH Acme",
        5,
        5,
    )
    assert [(e["email"], e["label"], e["status"]) for e in company["emails"]] == [
        ("ketoan@acme.example", "Kế toán", "active"),
        ("vanphong@acme.example", "Văn phòng", "active"),
    ]
    missing = call(seeded, "GET", f"companies/{sid('company:nobody')}")
    assert (missing.status_code, missing.json()["detail"]) == (404, "Company not found.")


def test_add_and_remove_a_company_email(seeded: TestClient) -> None:
    path = f"companies/{sid('company:orchid')}/emails"
    added = call(seeded, "POST", path, {"email": " Billing@Orchid.example ", "label": "Billing"})
    assert added.status_code == 201
    email = added.json()
    assert (email["email"], email["status"]) == ("billing@orchid.example", "active")

    again = call(seeded, "POST", path, {"email": "billing@orchid.example"})
    assert (again.status_code, again.json()["detail"]) == (
        409,
        "The company already has this email address.",
    )
    assert call(seeded, "POST", path, {"email": "not an email"}).status_code == 422

    no_reason = call(seeded, "POST", f"{path}/{email['id']}/remove", {"reason": " "})
    assert no_reason.status_code == 422
    removed = call(seeded, "POST", f"{path}/{email['id']}/remove", {"reason": "Left the company"})
    assert removed.json()["status"] == "removed"
    twice = call(seeded, "POST", f"{path}/{email['id']}/remove", {"reason": "again"})
    assert (twice.status_code, twice.json()["detail"]) == (422, "Already removed.")

    # Removed addresses stay listed, after the active ones, and the address can come back.
    assert call(seeded, "POST", path, {"email": "billing@orchid.example"}).status_code == 201
    emails = call(seeded, "GET", f"companies/{sid('company:orchid')}").json()["emails"]
    assert [e["status"] for e in emails] == ["active", "removed"]


def test_an_email_of_another_company_cannot_be_removed_through_this_one(
    seeded: TestClient,
) -> None:
    lotus_email = sid("company-email:lotus-accounting")
    path = f"companies/{sid('company:acme')}/emails/{lotus_email}/remove"
    assert call(seeded, "POST", path, {"reason": "x"}).status_code == 404


def test_member_detail_and_identities(seeded: TestClient) -> None:
    member = sid("member:binh")
    detail = call(seeded, "GET", f"members/{member}").json()
    assert (detail["full_name"], detail["company_name"], detail["identities"]) == (
        "Trần Thị Bình",
        "Công ty TNHH Acme",
        [],
    )
    path = f"members/{member}/identities"
    zalo = call(seeded, "POST", path, {"channel": " Zalo ", "external_id": "0901234567"})
    assert zalo.status_code == 201
    assert (zalo.json()["channel"], zalo.json()["verified_by"]) == ("zalo", "staff")

    alias = call(seeded, "POST", path, {"channel": "email", "external_id": "Binh.Tran@Gmail.com"})
    assert alias.json()["external_id"] == "binh.tran@gmail.com"

    # Another member cannot take the same account; staff see who holds it.
    taken = call(
        seeded,
        "POST",
        f"members/{sid('member:em')}/identities",
        {"channel": "zalo", "external_id": "0901234567"},
    )
    assert (taken.status_code, taken.json()["detail"]) == (
        409,
        "This account is already linked to Trần Thị Bình (Công ty TNHH Acme).",
    )
    own = call(seeded, "POST", path, {"channel": "email", "external_id": "binh@acme.example"})
    assert own.json()["detail"] == "This is already the member's own email."
    others = call(seeded, "POST", path, {"channel": "email", "external_id": "anh@acme.example"})
    assert others.json()["detail"] == "This email belongs to Nguyễn Văn Anh (Công ty TNHH Acme)."
    bad = call(seeded, "POST", path, {"channel": "email", "external_id": "nope"})
    assert (bad.status_code, bad.json()["detail"]) == (422, "The email address is not valid.")

    removed = call(seeded, "POST", f"{path}/{zalo.json()['id']}/remove", {"reason": "New phone"})
    assert removed.json()["status"] == "removed"
    identities = call(seeded, "GET", f"members/{member}").json()["identities"]
    assert [(i["channel"], i["status"]) for i in identities] == [
        ("email", "active"),
        ("zalo", "removed"),
    ]


def test_a_deactivated_member_gets_no_new_identity(seeded: TestClient) -> None:
    response = call(
        seeded,
        "POST",
        f"members/{sid('member:nam')}/identities",
        {"channel": "zalo", "external_id": "0909"},
    )
    assert (response.status_code, response.json()["detail"]) == (422, "The member is deactivated.")


def test_another_tenant_sees_no_detail(seeded: TestClient) -> None:
    other = {"X-Tenant-Id": str(parking_seed.OTHER_TENANT_ID)}
    response = seeded.get(f"{API}/companies/{sid('company:acme')}", headers=other)
    assert response.status_code == 404
    response = seeded.get(f"{API}/members/{sid('member:anh')}", headers=other)
    assert response.status_code == 404
