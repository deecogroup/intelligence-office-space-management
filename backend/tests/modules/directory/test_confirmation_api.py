"""The API contract the Directory page relies on to ask staff for confirmation."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def member_url(key: str) -> str:
    return f"/api/v1/directory/members/{parking_seed.seed_id(BEBEE, f'member:{key}')}"


def test_demoting_the_last_administrator(seeded: TestClient) -> None:
    url, body = member_url("anh"), {"role": "member"}
    refused = seeded.patch(url, json=body, headers=HEADERS)
    assert (refused.status_code, refused.json()["code"]) == (422, "confirmation_required")
    confirmed = seeded.patch(url, json={**body, "confirm_no_administrator": True}, headers=HEADERS)
    assert (confirmed.status_code, confirmed.json()["role"]) == (200, "member")


def test_deactivating_the_last_administrator(seeded: TestClient) -> None:
    url, body = f"{member_url('mai')}/deactivate", {"reason": "Nghỉ việc"}
    refused = seeded.post(url, json=body, headers=HEADERS)
    assert (refused.status_code, refused.json()["code"]) == (422, "confirmation_required")
    confirmed = seeded.post(url, json={**body, "confirm_no_administrator": True}, headers=HEADERS)
    assert confirmed.status_code == 200


def test_editing_the_last_administrator_otherwise_needs_no_confirmation(
    seeded: TestClient,
) -> None:
    body = {"phone": "0909", "role": "administrator"}
    assert seeded.patch(member_url("anh"), json=body, headers=HEADERS).status_code == 200


def test_other_refusals_carry_no_code(seeded: TestClient) -> None:
    refused = seeded.post(f"{member_url('binh')}/deactivate", json={"reason": "x"}, headers=HEADERS)
    assert refused.status_code == 422 and "code" not in refused.json()
