"""GoogleProvider against a fake Google (httpx MockTransport): PKCE, code exchange and the
ID token checks (signature, issuer, audience, expiry, nonce, verified email)."""

import base64
import hashlib
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey

from deeco.modules.platform.providers import (
    EMAIL_UNVERIFIED,
    INVALID_TOKEN,
    NO_EMAIL,
    GoogleProvider,
    SignInError,
)

CLIENT_ID = "client-123.apps.googleusercontent.com"
NONCE = "nonce-abc"
AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
JWKS = "https://www.googleapis.com/oauth2/v3/certs"

KEY = RSAKey.generate_key(2048, parameters={"kid": "google-1"})
OTHER_KEY = RSAKey.generate_key(2048, parameters={"kid": "google-1"})


def _claims(**changes: Any) -> dict[str, Any]:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "1234567890",
        "email": "An@Example.com",
        "email_verified": True,
        "name": "An Nguyen",
        "nonce": NONCE,
        "iat": now,
        "exp": now + 600,
    }
    claims.update(changes)
    return {k: v for k, v in claims.items() if v is not None}


def _token(claims: dict[str, Any], key=KEY, alg: str = "RS256") -> str:
    header = {"alg": alg, "kid": "google-1"} if alg == "RS256" else {"alg": alg}
    return jwt.encode(header, claims, key)


class FakeGoogle:
    def __init__(self) -> None:
        self.id_token = _token(_claims())
        self.token_form: dict[str, list[str]] = {}

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url == GoogleProvider.DISCOVERY_URL:
            return httpx2.Response(
                200,
                json={
                    "authorization_endpoint": AUTHORIZE,
                    "token_endpoint": TOKEN,
                    "jwks_uri": JWKS,
                },
            )
        if url == JWKS:
            return httpx2.Response(200, json={"keys": [KEY.as_dict(private=False)]})
        if url == TOKEN:
            self.token_form = parse_qs(request.content.decode())
            return httpx2.Response(
                200,
                json={
                    "access_token": "access",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "id_token": self.id_token,
                },
            )
        return httpx2.Response(404)


@pytest.fixture
def google() -> tuple[GoogleProvider, FakeGoogle]:
    fake = FakeGoogle()
    provider = GoogleProvider(CLIENT_ID, "secret", transport=httpx2.MockTransport(fake.handler))
    return provider, fake


def test_authorization_url_uses_pkce_state_and_nonce(google) -> None:
    provider, _ = google
    verifier = "v" * 64
    url = provider.authorization_url(
        redirect_uri="https://app.example/api/v1/auth/callback/google",
        state="state-1",
        nonce=NONCE,
        code_verifier=verifier,
    )
    assert url.startswith(AUTHORIZE)
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    expected_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    assert query["response_type"] == "code"
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == "https://app.example/api/v1/auth/callback/google"
    assert set(query["scope"].split()) == {"openid", "email", "profile"}
    assert query["state"] == "state-1"
    assert query["nonce"] == NONCE
    assert query["code_challenge"] == expected_challenge
    assert query["code_challenge_method"] == "S256"


def test_code_exchange_sends_the_verifier_and_the_email_is_verified(google) -> None:
    provider, fake = google
    tokens = provider.exchange_code(
        code="code-1", redirect_uri="https://app.example/cb", code_verifier="v" * 64
    )
    assert fake.token_form["code"] == ["code-1"]
    assert fake.token_form["code_verifier"] == ["v" * 64]
    identity = provider.verified_email(tokens, nonce=NONCE)
    assert identity.email == "an@example.com"
    assert identity.name == "An Nguyen"


# Tokens are built when each test runs, not at collection: a long test session must not let
# the valid ones expire and fail for the wrong reason.
BAD_TOKENS = {
    "unverified_email": (lambda: _token(_claims(email_verified=False)), EMAIL_UNVERIFIED),
    "no_email": (lambda: _token(_claims(email=None, email_verified=None)), NO_EMAIL),
    "other_nonce": (lambda: _token(_claims(nonce="other")), INVALID_TOKEN),
    "no_nonce": (lambda: _token(_claims(nonce=None)), INVALID_TOKEN),
    "other_audience": (lambda: _token(_claims(aud="someone-else")), INVALID_TOKEN),
    "other_issuer": (lambda: _token(_claims(iss="https://evil.example")), INVALID_TOKEN),
    "expired": (lambda: _token(_claims(exp=int(time.time()) - 3600)), INVALID_TOKEN),
    "other_key": (lambda: _token(_claims(), key=OTHER_KEY), INVALID_TOKEN),
    "hs256": (
        lambda: _token(_claims(), key=OctKey.import_key(b"k" * 32), alg="HS256"),
        INVALID_TOKEN,
    ),
    "not_a_jwt": (lambda: "not-a-jwt", INVALID_TOKEN),
}


@pytest.mark.parametrize("case", sorted(BAD_TOKENS))
def test_bad_id_tokens_are_refused(google, case: str) -> None:
    provider, _ = google
    make_token, reason = BAD_TOKENS[case]
    with pytest.raises(SignInError) as refused:
        provider.verified_email({"id_token": make_token()}, nonce=NONCE)
    assert refused.value.reason == reason


def test_missing_id_token_is_refused(google) -> None:
    provider, _ = google
    with pytest.raises(SignInError) as refused:
        provider.verified_email({"access_token": "a"}, nonce=NONCE)
    assert refused.value.reason == INVALID_TOKEN
