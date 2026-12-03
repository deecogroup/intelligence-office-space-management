"""POST /api/v1/imports and /imports/report (#79), on PostgreSQL with the seed."""

import json
from collections.abc import Iterator
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.main import create_app
from deeco.modules.directory.models import Member
from deeco.modules.parking import seed as parking_seed

from .conftest import BEBEE, book

HEADERS = {"X-Tenant-Id": str(BEBEE)}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CONTENT = book(
    (
        "Members",
        [
            ["Company*", "Full name*", "Email"],
            ["Công ty TNHH Acme", "Lý Văn Tâm", "tam@acme.example"],
            ["Công ty TNHH Acme", "Lý Văn Sáu", "not an email"],
        ],
    ),
    ("Notes", [["How to fill in"]]),
)


@pytest.fixture
def seeded_url(pg_url: str) -> str:
    engine = create_engine(pg_url)
    with Session(engine) as session:
        parking_seed.seed(session)
    engine.dispose()
    return pg_url


@pytest.fixture
def client(seeded_url: str) -> Iterator[TestClient]:
    app = create_app(Settings(_env_file=None, app_env="local", database_url=seeded_url))
    with TestClient(app) as test_client:
        yield test_client


def upload(client: TestClient, path: str, content: bytes = CONTENT, **params):
    files = {"file": ("members.xlsx", content, XLSX)}
    return client.post(path, headers=HEADERS, files=files, params=params)


def test_check_then_load(client: TestClient, seeded_url: str) -> None:
    checked = upload(client, "/api/v1/imports")
    assert checked.status_code == 200
    report = checked.json()
    assert report["dry_run"] is True
    members = next(s for s in report["sheets"] if s["name"] == "Members")
    assert members["counts"] == {"new": 1, "error": 1}
    assert next(s for s in report["sheets"] if s["name"] == "Notes")["status"] == "skipped"

    loaded = upload(client, "/api/v1/imports", dry_run="false").json()
    members = next(s for s in loaded["sheets"] if s["name"] == "Members")
    assert members["loaded"] == 1

    engine = create_engine(seeded_url)
    with Session(engine) as session:
        set_tenant(session, BEBEE)
        tam = session.scalar(
            select(Member).where(Member.tenant_id == BEBEE, Member.email == "tam@acme.example")
        )
        # The signed-in staff user is the actor (the dev user locally).
        assert tam.created_by == "dev-staff"
    engine.dispose()


def test_one_kind(client: TestClient) -> None:
    report = upload(client, "/api/v1/imports", kind="members").json()
    assert [s["name"] for s in report["sheets"]] == ["Members"]
    assert upload(client, "/api/v1/imports", kind="spaces").status_code == 422


def test_report_download(client: TestClient) -> None:
    response = upload(client, "/api/v1/imports/report")
    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX
    assert "members%20-%20checked.xlsx" in response.headers["content-disposition"]
    sheet = load_workbook(BytesIO(response.content))["Members"]
    assert [c.value for c in sheet[1]][-2:] == ["Status", "Messages"]
    assert [c.value for c in sheet[2]][-2:] == ["New", None]
    assert [c.value for c in sheet[3]][-2:] == [
        "Error",
        "Email 'not an email' is not a valid email address.",
    ]

    bad = upload(client, "/api/v1/imports/report", content=b"nope")
    assert bad.status_code == 422
    assert bad.json() == {"detail": "The file cannot be read. Send an Excel file (.xlsx)."}


def test_staff_sign_in_is_required(seeded_url: str) -> None:
    app = create_app(Settings(_env_file=None, app_env="production", database_url=seeded_url))
    with TestClient(app) as client:
        assert upload(client, "/api/v1/imports").status_code == 401
        assert upload(client, "/api/v1/imports/report").status_code == 401


def test_corrections_are_checked_loaded_and_kept_in_the_download(
    client: TestClient, seeded_url: str
) -> None:
    """#79: a cell corrected on the check screen is written into the file before reading."""
    checked = upload(client, "/api/v1/imports").json()
    members = next(s for s in checked["sheets"] if s["name"] == "Members")
    email = next(c for c in members["columns"] if c["field"] == "email")
    assert email == {"field": "email", "label": "Email", "column": 3, "choices": []}
    full_name = next(
        c
        for c in upload(client, "/api/v1/imports").json()["sheets"][0]["columns"]
        if c["field"] == "full_name"
    )
    assert full_name["column"] == 2

    fix = json.dumps([{"sheet": "Members", "row": 3, "column": 3, "value": " sau@acme.example "}])
    files = {"file": ("members.xlsx", CONTENT, XLSX)}
    data = {"edits": fix}
    rechecked = client.post("/api/v1/imports", headers=HEADERS, files=files, data=data).json()
    members = next(s for s in rechecked["sheets"] if s["name"] == "Members")
    assert members["counts"] == {"new": 2}
    assert members["rows"][1]["cells"]["email"] == "sau@acme.example"

    report = client.post("/api/v1/imports/report", headers=HEADERS, files=files, data=data)
    sheet = load_workbook(BytesIO(report.content))["Members"]
    assert [c.value for c in sheet[3]][2] == "sau@acme.example"
    assert [c.value for c in sheet[3]][-2] == "New"

    loaded = client.post(
        "/api/v1/imports", headers=HEADERS, files=files, data=data, params={"dry_run": "false"}
    ).json()
    assert next(s for s in loaded["sheets"] if s["name"] == "Members")["loaded"] == 2


def test_bad_corrections_are_refused(client: TestClient) -> None:
    files = {"file": ("members.xlsx", CONTENT, XLSX)}

    def check(edits) -> dict:
        data = {"edits": edits if isinstance(edits, str) else json.dumps(edits)}
        return client.post("/api/v1/imports", headers=HEADERS, files=files, data=data).json()

    assert check("not json")["errors"] == ["The corrections cannot be read. Upload the file again."]
    assert check([{"sheet": "Members", "row": 1, "column": 1, "value": "x"}])["errors"] == [
        "The corrections cannot be read. Upload the file again."
    ]
    assert check([{"sheet": "Gone", "row": 2, "column": 1, "value": "x"}])["errors"] == [
        "The file has no sheet named Gone."
    ]
    # A value that looks like a formula stays text.
    report = check([{"sheet": "Members", "row": 2, "column": 2, "value": "=1+1"}])
    members = next(s for s in report["sheets"] if s["name"] == "Members")
    assert members["rows"][0]["cells"]["full_name"] == "=1+1"
