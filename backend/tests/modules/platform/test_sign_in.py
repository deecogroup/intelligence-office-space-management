"""Staff sign-in through the routes, with a fake provider (spec #19 section 5.5 and test plan)."""

import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.main import create_app
from deeco.modules.platform import service
from deeco.modules.platform.auth import SESSION_COOKIE, SESSION_PURPOSE
from deeco.modules.platform.providers import (
    EMAIL_UNVERIFIED,
    INVALID_TOKEN,
    SignInError,
    VerifiedIdentity,
)

STAFF_TENANT = uuid.UUID("b7ac05db-664e-5fad-af7b-6e3812e93557")
SESSION_KEY = "test-session-key-" + "x" * 32


class FakeProvider:
    """Stands in for Google: checks the PKCE verifier and the nonce like a real provider."""

    name = "google"

    def __init__(self) -> None:
        self.identity = VerifiedIdentity(email="an@example.com", name="An")
        self.error: str | None = None
        self.token_nonce: str | None = None  # set to send back a different nonce
        self.nonce = ""
        self.code_verifier = ""
        self.redirect_uri = ""

    def authorization_url(
        self, *, redirect_uri: str, state: str, nonce: str, code_verifier: str
    ) -> str:
        self.nonce, self.code_verifier, self.redirect_uri = nonce, code_verifier, redirect_uri
        return f"https://idp.example/authorize?state={state}"

    def exchange_code(self, *, code: str, redirect_uri: str, code_verifier: str) -> dict[str, Any]:
        assert code_verifier == self.code_verifier
        assert redirect_uri == self.redirect_uri
        return {"id_token": "fake", "nonce": self.token_nonce or self.nonce}

    def verified_email(self, tokens: dict[str, Any], *, nonce: str) -> VerifiedIdentity:
        if tokens["nonce"] != nonce:
            raise SignInError(INVALID_TOKEN)
        if self.error:
            raise SignInError(self.error)
        return self.identity


@pytest.fixture
def database(migrated_database_url: str) -> Iterator[str]:
    engine = build_engine(migrated_database_url)
    with Session(engine) as session:
        set_tenant(session, STAFF_TENANT)
        service.add_staff_user(session, STAFF_TENANT, "An@Example.com", "An Nguyen")
        service.add_staff_user(session, STAFF_TENANT, "off@example.com", "Former Staff")
        service.set_staff_user_active(session, STAFF_TENANT, "off@example.com", False)
    engine.dispose()
    yield migrated_database_url


@pytest.fixture
def staging(database: str) -> Iterator[tuple[TestClient, FakeProvider]]:
    settings = Settings(
        _env_file=None,
        app_env="staging",
        database_url=database,
        app_base_url="https://testserver",
        auth_session_key=SESSION_KEY,
        auth_staff_tenant_id=STAFF_TENANT,
    )
    app = create_app(settings)
    fake = FakeProvider()
    app.state.sign_in.providers["google"] = fake
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        yield client, fake


def _start(client: TestClient) -> str:
    response = client.get("/api/v1/auth/login/google")
    assert response.status_code == 302
    assert response.headers["location"].startswith("https://idp.example/authorize")
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


def _sign_in(client: TestClient, state: str | None = None):
    started = _start(client)
    return client.get(f"/api/v1/auth/callback/google?code=abc&state={state or started}")


def _error(response) -> str:
    assert response.status_code == 303
    return parse_qs(urlsplit(response.headers["location"]).query)["sign_in_error"][0]


def test_allowed_user_signs_in_and_me_returns_them(staging, database: str) -> None:
    client, fake = staging
    response = _sign_in(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert client.cookies.get(SESSION_COOKIE)
    assert fake.redirect_uri == "https://testserver/api/v1/auth/callback/google"

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "an@example.com"
    assert client.get("/api/v1/platform/me").json()["email"] == "an@example.com"

    engine = build_engine(database)
    with Session(engine) as session:
        set_tenant(session, STAFF_TENANT)
        users = {u.email: u for u, _ in service.list_staff_users(session, STAFF_TENANT)}
    engine.dispose()
    assert users["an@example.com"].id == me.json()["id"]


def test_session_cookie_flags(staging) -> None:
    client, _ = staging
    response = _sign_in(client)
    cookie = next(
        c for c in response.headers.get_list("set-cookie") if c.startswith(SESSION_COOKIE + "=")
    )
    flags = cookie.lower()
    assert "httponly" in flags and "secure" in flags and "samesite=lax" in flags
    assert "path=/" in flags and "max-age=28800" in flags


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("unknown", "not_allowed"),
        ("inactive", "not_allowed"),
        ("unverified", EMAIL_UNVERIFIED),
        ("nonce", INVALID_TOKEN),
    ],
)
def test_refused_sign_ins_set_no_session(staging, change: str, reason: str) -> None:
    client, fake = staging
    if change == "unknown":
        fake.identity = VerifiedIdentity(email="stranger@example.com", name="")
    elif change == "inactive":
        fake.identity = VerifiedIdentity(email="off@example.com", name="")
    elif change == "unverified":
        fake.error = EMAIL_UNVERIFIED
    else:
        fake.token_nonce = "not-the-nonce-we-sent"
    response = _sign_in(client)
    assert _error(response) == reason
    assert not client.cookies.get(SESSION_COOKIE)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_state_mismatch_is_refused(staging) -> None:
    client, _ = staging
    assert _error(_sign_in(client, state="forged")) == "state_mismatch"
    assert not client.cookies.get(SESSION_COOKIE)


def test_callback_without_a_started_sign_in_is_refused(staging) -> None:
    client, _ = staging
    response = client.get("/api/v1/auth/callback/google?code=abc&state=anything")
    assert _error(response) == "state_mismatch"


def test_provider_error_text_is_not_reflected(staging) -> None:
    client, _ = staging
    state = _start(client)
    response = client.get(
        f"/api/v1/auth/callback/google?error=<script>alert(1)</script>&state={state}"
    )
    assert response.headers["location"] == "/?sign_in_error=provider_error"


def test_unknown_or_unconfigured_provider_is_refused(staging) -> None:
    client, _ = staging
    assert _error(client.get("/api/v1/auth/login/entra")) == "provider_unavailable"


def test_logout_ends_the_session(staging) -> None:
    client, _ = staging
    _sign_in(client)
    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.post("/api/v1/auth/logout").status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401


def test_cross_site_state_change_is_refused(staging) -> None:
    client, _ = staging
    _sign_in(client)
    refused = client.post("/api/v1/auth/logout", headers={"Origin": "https://evil.example"})
    assert refused.status_code == 403
    same_site = client.post("/api/v1/auth/logout", headers={"Origin": "https://testserver"})
    assert same_site.status_code == 204


def test_deactivated_user_loses_the_session(staging, database: str) -> None:
    client, _ = staging
    _sign_in(client)
    engine = build_engine(database)
    with Session(engine) as session:
        set_tenant(session, STAFF_TENANT)
        service.set_staff_user_active(session, STAFF_TENANT, "an@example.com", False)
    engine.dispose()
    assert client.get("/api/v1/auth/me").status_code == 401


def test_expired_or_tampered_session_is_refused(staging) -> None:
    client, _ = staging
    _sign_in(client)
    good = client.cookies.get(SESSION_COOKIE)
    user_id = client.get("/api/v1/auth/me").json()["id"]
    signer = client.app.state.sign_in.signer

    expired = signer.dumps(SESSION_PURPOSE, {"uid": user_id, "tid": str(STAFF_TENANT)}, -10)
    for value in (expired, good[:-2] + "xx", "not-a-cookie"):
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, value, domain="testserver")
        assert client.get("/api/v1/auth/me").status_code == 401


def test_staging_never_returns_the_dev_user(staging) -> None:
    client, _ = staging
    response = client.get("/api/v1/platform/me")
    assert response.status_code == 401
