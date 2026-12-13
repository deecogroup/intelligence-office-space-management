"""Cancel a space (US-12, #53): preview, cancel, the drafts and the daily job."""

import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.parking import daily, service
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
TODAY = tenant_today()


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


# Seed facts: C1-005 is the only free car space and car-em has no live allocation.
EM_CAR = sid("vehicle:car-em")
C1_05 = sid("space:C1-05")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def allocate(client: TestClient, start: date = TODAY) -> dict:
    body = {
        "vehicle_id": EM_CAR,
        "space_id": C1_05,
        "start_date": str(start),
        "confirm_short_notice": True,
    }
    response = client.post("/api/v1/parking/allocations", json=body, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def cancel(client: TestClient, allocation: dict, **body):
    return client.post(
        f"/api/v1/parking/allocations/{allocation['allocation_id']}/cancel",
        json={"company_id": allocation["company_id"]} | body,
        headers=HEADERS,
    )


def preview(client: TestClient, allocation: dict, end_date: date, **params):
    return client.get(
        f"/api/v1/parking/allocations/{allocation['allocation_id']}/cancel",
        params={"end_date": str(end_date), "company_id": allocation["company_id"]} | params,
        headers=HEADERS,
    )


def next_month(day: int) -> date:
    """A day of a month that starts after today."""
    return (TODAY.replace(day=1) + timedelta(days=40)).replace(day=day)


@pytest.mark.parametrize(("day", "basis"), [(10, "half"), (15, "half"), (16, "full")])
def test_preview_shows_the_final_month_and_the_card_lock(
    seeded: TestClient, day: int, basis: str
) -> None:
    allocation = allocate(seeded)
    end = next_month(day)
    shown = preview(seeded, allocation, end).json()
    assert shown["last_month"] == basis
    assert shown["card_locked_from"] == str(end + timedelta(days=1))
    assert shown["reason_required"] is False
    # Nothing is saved by a preview.
    assert shown["allocation"]["end_date"] is None


def test_cancel_ends_the_allocation_and_keeps_the_card_until_the_last_day(
    seeded: TestClient,
) -> None:
    allocation = allocate(seeded)
    end = next_month(10)
    response = cancel(seeded, allocation, end_date=str(end))
    assert response.status_code == 200, response.text
    done = response.json()
    ended = done["allocation"]
    assert (ended["end_date"], ended["end_reason"]) == (str(end), "cancelled")
    assert (ended["card_status"], ended["last_month"]) == ("active", "half")
    assert done["card_locked_from"] == str(end + timedelta(days=1))
    # Both languages, the dates and the fee basis from code.
    drafts = {d["language"]: d for d in done["drafts"]}
    assert set(drafts) == {"vi", "en"}
    assert f"{end:%d/%m/%Y}" in drafts["vi"]["body"]
    assert "nửa tháng" in drafts["vi"]["body"]
    assert "half a month" in drafts["en"]["body"]
    assert ended["plate"] in drafts["en"]["body"]


def test_the_preview_shows_the_confirmation_the_cancel_sends(seeded: TestClient) -> None:
    allocation = allocate(seeded)
    end = next_month(20)
    shown = preview(seeded, allocation, end).json()
    assert "a full month" in next(d for d in shown["drafts"] if d["language"] == "en")["body"]
    done = cancel(seeded, allocation, end_date=str(end)).json()
    assert shown["drafts"] == done["drafts"]


def test_a_past_last_day_needs_a_reason_and_locks_the_card_at_once(seeded: TestClient) -> None:
    allocation = allocate(seeded, start=TODAY - timedelta(days=30))
    yesterday = TODAY - timedelta(days=1)
    assert preview(seeded, allocation, yesterday).json()["reason_required"] is True
    refused = cancel(seeded, allocation, end_date=str(yesterday))
    assert refused.status_code == 422
    assert "reason" in refused.json()["detail"]
    done = cancel(seeded, allocation, end_date=str(yesterday), reason="Email arrived late")
    assert done.status_code == 200, done.text
    assert done.json()["allocation"]["card_status"] == "locked"


def test_an_allocation_of_another_company_is_refused(seeded: TestClient) -> None:
    allocation = allocate(seeded)
    other = sid("company:does-not-match")
    end = str(next_month(20))
    assert preview(seeded, allocation, next_month(20), company_id=other).status_code == 422
    refused = cancel(seeded, allocation, end_date=end, company_id=other)
    assert refused.status_code == 422
    assert "another company" in refused.json()["detail"]
    # Unchanged: it can still be cancelled for the right company.
    assert cancel(seeded, allocation, end_date=end).status_code == 200


def test_a_last_day_before_the_start_is_refused(seeded: TestClient) -> None:
    allocation = allocate(seeded, start=next_month(5))
    assert cancel(seeded, allocation, end_date=str(next_month(4))).status_code == 422


def test_an_ended_allocation_cannot_be_cancelled_again(seeded: TestClient) -> None:
    allocation = allocate(seeded, start=TODAY - timedelta(days=30))
    yesterday = str(TODAY - timedelta(days=1))
    assert cancel(seeded, allocation, end_date=yesterday, reason="late").status_code == 200
    assert cancel(seeded, allocation, end_date=yesterday, reason="again").status_code == 422


def test_the_daily_pass_locks_the_card_the_day_after_the_last_day(seeded: TestClient) -> None:
    allocation = allocate(seeded)
    assert cancel(seeded, allocation, end_date=str(TODAY)).status_code == 200
    engine = seeded.app.state.engine
    with Session(engine) as session:
        set_tenant(session, BEBEE)
        # On the last day itself nothing happens: the card works through the day.
        assert service.process_ended_allocations(session, BEBEE, today=TODAY) == 0
        # The day after, US-09's daily pass handles it (card locked, space offered).
        assert service.process_ended_allocations(session, BEBEE, TODAY + timedelta(days=1)) == 1
        # Once only.
        assert service.process_ended_allocations(session, BEBEE, TODAY + timedelta(days=2)) == 0
    rows = seeded.get(
        "/api/v1/parking/vehicles", params={"on_date": str(TODAY)}, headers=HEADERS
    ).json()
    row = next(r for r in rows if r["allocation_id"] == allocation["allocation_id"])
    assert row["card_status"] == "locked"


def test_the_daily_pass_runs_every_tenant_and_survives_a_failing_one(
    seeded: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    allocation = allocate(seeded, start=TODAY - timedelta(days=30))
    # Ended yesterday through a plain end in the future of then: still waiting for the pass.
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        row = service._open_allocation(session, BEBEE, uuid.UUID(allocation["allocation_id"]))
        row.end_date = TODAY - timedelta(days=1)
        session.commit()
    broken = parking_seed.seed_id(BEBEE, "tenant:broken")
    real = service.process_ended_allocations

    def flaky(session, tenant_id, today=None):
        if tenant_id == broken:
            raise RuntimeError("boom")
        return real(session, tenant_id, today)

    monkeypatch.setattr(service, "process_ended_allocations", flaky)
    done = daily.run_once(seeded.app.state.engine, [broken, BEBEE])
    assert broken not in done
    assert done[BEBEE][0] == 1
