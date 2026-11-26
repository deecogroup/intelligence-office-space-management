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


def test_company_crud(seeded: TestClient) -> None:
    companies = call(seeded, "GET", "companies").json()
    assert [(c["name"], c["member_count"], c["vehicle_count"]) for c in companies] == [
        ("Công ty CP Lotus", 4, 4),
        ("Công ty TNHH Acme", 5, 5),
        # The deactivated member is not counted.
        ("Công ty TNHH Orchid", 1, 0),
    ]
    created = call(seeded, "POST", "companies", {"name": "  Công ty Mới ", "unit": ""})
    assert created.status_code == 201
    company = created.json()
    assert (company["name"], company["unit"]) == ("Công ty Mới", None)
    duplicate = call(seeded, "POST", "companies", {"name": "công ty mới"})
    assert duplicate.status_code == 409

    path = f"companies/{company['id']}"
    updated = call(seeded, "PATCH", path, {"tax_code": "0300000000", "phone": "028 1234"})
    assert (updated.json()["tax_code"], updated.json()["name"]) == ("0300000000", "Công ty Mới")
    assert call(seeded, "PATCH", path, {"name": None}).status_code == 422
    assert call(seeded, "PATCH", path, {"name": "Công ty TNHH Acme"}).status_code == 409

    assert call(seeded, "POST", f"{path}/deactivate", {"reason": ""}).status_code == 422
    deactivated = call(seeded, "POST", f"{path}/deactivate", {"reason": "Chuyển đi"})
    assert deactivated.json()["deactivated_reason"] == "Chuyển đi"
    assert len(call(seeded, "GET", "companies").json()) == 3
    assert (
        len(
            seeded.get(
                f"{API}/companies", params={"include_inactive": True}, headers=HEADERS
            ).json()
        )
        == 4
    )
    assert call(seeded, "POST", f"{path}/reactivate").status_code == 200


def test_company_with_active_members_cannot_be_deactivated(seeded: TestClient) -> None:
    response = call(seeded, "POST", f"companies/{sid('company:acme')}/deactivate", {"reason": "x"})
    assert response.status_code == 422
    assert "5 active member(s)" in response.json()["detail"]


def test_member_crud(seeded: TestClient) -> None:
    body = {
        "company_id": sid("company:acme"),
        "full_name": "Trịnh Văn Mới",
        "email": "Moi@Acme.Example",
        "role": "member",
    }
    created = call(seeded, "POST", "members", body)
    assert created.status_code == 201
    member = created.json()
    assert member["email"] == "moi@acme.example"
    assert call(seeded, "POST", "members", body).status_code == 409
    assert call(seeded, "POST", "members", {**body, "email": "not-an-email"}).status_code == 422
    assert call(seeded, "POST", "members", {**body, "role": "owner"}).status_code == 422

    path = f"members/{member['id']}"
    moved = call(seeded, "PATCH", path, {"company_id": sid("company:lotus"), "phone": "0909"})
    assert moved.json()["company_id"] == sid("company:lotus")
    lotus = seeded.get(
        f"{API}/members", params={"company_id": sid("company:lotus")}, headers=HEADERS
    ).json()
    assert "Trịnh Văn Mới" in [m["full_name"] for m in lotus]
    assert call(seeded, "POST", f"{path}/deactivate", {"reason": "Nghỉ việc"}).status_code == 200


def test_member_email_is_optional(seeded: TestClient) -> None:
    # #26: the monthly parking list has no email column. Several members may have none.
    body = {"company_id": sid("company:acme"), "full_name": "Không Có Email"}
    first = call(seeded, "POST", "members", body)
    second = call(seeded, "POST", "members", {**body, "full_name": "Cũng Không Có"})
    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json()["email"] is None and second.json()["email"] is None

    # Staff add the email later; it is lower-cased and still unique per tenant.
    path = f"members/{first.json()['id']}"
    added = call(seeded, "PATCH", path, {"email": "Them@Acme.Example"})
    assert added.json()["email"] == "them@acme.example"
    duplicate = call(
        seeded, "PATCH", f"members/{second.json()['id']}", {"email": "them@acme.example"}
    )
    assert duplicate.status_code == 409
    # And can remove it again.
    assert call(seeded, "PATCH", path, {"email": None}).json()["email"] is None


def test_member_with_vehicles_cannot_be_deactivated(seeded: TestClient) -> None:
    response = call(seeded, "POST", f"members/{sid('member:anh')}/deactivate", {"reason": "x"})
    assert response.status_code == 422


def test_vehicle_crud_and_plate_rules(seeded: TestClient) -> None:
    body = {
        "member_id": sid("member:binh"),
        "plate": "51h 678 90",
        "vehicle_type": "scooter",
        "brand_model": "Honda Lead",
    }
    created = call(seeded, "POST", "vehicles", body)
    assert created.status_code == 201
    vehicle = created.json()
    assert (vehicle["plate"], vehicle["plate_raw"], vehicle["plate_verified"]) == (
        "51H67890",
        "51h 678 90",
        True,
    )
    # Same plate written differently is a duplicate.
    assert call(seeded, "POST", "vehicles", {**body, "plate": "51H-678.90"}).status_code == 409
    # An unusual plate needs confirming, and is then kept unverified.
    odd = {**body, "plate": "NG-001"}
    refused = call(seeded, "POST", "vehicles", odd)
    assert refused.status_code == 422 and "Vietnamese format" in refused.json()["detail"]
    confirmed = call(seeded, "POST", "vehicles", {**odd, "plate_confirmed": True}).json()
    assert confirmed["plate_verified"] is False

    found = seeded.get(f"{API}/vehicles", params={"search": "51h-678"}, headers=HEADERS).json()
    assert [v["plate_raw"] for v in found] == ["51h 678 90"]  # not 51G-678.90
    assert found[0]["company_name"] == "Công ty TNHH Acme"

    path = f"vehicles/{vehicle['id']}"
    updated = call(seeded, "PATCH", path, {"plate": "51H-678.91", "brand_model": "Honda SH"})
    assert (updated.json()["plate"], updated.json()["brand_model"]) == ("51H67891", "Honda SH")
    assert call(seeded, "POST", f"{path}/deactivate", {"reason": "Bán xe"}).status_code == 200
    assert call(seeded, "POST", f"{path}/reactivate").status_code == 200


def test_allocated_vehicle_rules(seeded: TestClient) -> None:
    path = f"vehicles/{sid('vehicle:car-anh')}"  # holds C1-01
    assert call(seeded, "PATCH", path, {"vehicle_type": "scooter"}).status_code == 422
    assert call(seeded, "PATCH", path, {"member_id": sid("member:binh")}).status_code == 422
    assert call(seeded, "PATCH", path, {"brand_model": "Toyota Vios G"}).status_code == 200
    blocked = call(seeded, "POST", f"{path}/deactivate", {"reason": "x"})
    assert blocked.status_code == 422 and "parking space" in blocked.json()["detail"]
    # Chi's allocation ended on 31 Oct, so the car can be deactivated.
    free = call(seeded, "POST", f"vehicles/{sid('vehicle:car-chi')}/deactivate", {"reason": "x"})
    assert free.status_code == 200


def test_other_tenant_cannot_change_bebee_rows(seeded: TestClient) -> None:
    other = {"X-Tenant-Id": str(parking_seed.OTHER_TENANT_ID)}
    response = seeded.patch(
        f"{API}/companies/{sid('company:acme')}", json={"phone": "1"}, headers=other
    )
    assert response.status_code == 404
