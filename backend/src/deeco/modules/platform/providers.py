"""Sign-in providers (#19): one interface, one class per provider.

Every provider runs the OpenID Connect authorization code flow with PKCE; `state` is checked by
the router and `nonce` by `verified_email`. Provider tokens are used once, to read the verified
email, and then dropped. Token handling uses Authlib (code exchange) and joserfc (ID token
signature and claims), never hand-written crypto. Microsoft Entra arrives as a second class
with the same three methods.
"""

from dataclasses import dataclass
from typing import Any, Protocol

import httpx2
from authlib.integrations.httpx_client import OAuth2Client
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

# Reason codes end up in the error page URL; never put provider text there.
PROVIDER_ERROR = "provider_error"
INVALID_TOKEN = "invalid_token"
NO_EMAIL = "no_email"
EMAIL_UNVERIFIED = "email_unverified"


class SignInError(Exception):
    """A sign-in refused for `reason`, one of the reason codes above or the router's."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class VerifiedIdentity:
    email: str  # lower-case
    name: str


class AuthProvider(Protocol):
    name: str

    def authorization_url(
        self, *, redirect_uri: str, state: str, nonce: str, code_verifier: str
    ) -> str: ...

    def exchange_code(
        self, *, code: str, redirect_uri: str, code_verifier: str
    ) -> dict[str, Any]: ...

    def verified_email(self, tokens: dict[str, Any], *, nonce: str) -> VerifiedIdentity: ...


class GoogleProvider:
    """Google accounts (Workspace or personal), web OAuth client."""

    name = "google"
    DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"
    ISSUERS = ("https://accounts.google.com", "accounts.google.com")
    SCOPE = "openid email profile"

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        transport: httpx2.BaseTransport | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._transport = transport
        self._timeout = timeout_seconds
        self._metadata: dict[str, Any] | None = None
        self._keys: KeySet | None = None

    def _http(self) -> httpx2.Client:
        return httpx2.Client(transport=self._transport, timeout=self._timeout)

    def _oauth(self, redirect_uri: str) -> OAuth2Client:
        return OAuth2Client(
            client_id=self._client_id,
            client_secret=self._client_secret,
            scope=self.SCOPE,
            redirect_uri=redirect_uri,
            code_challenge_method="S256",
            transport=self._transport,
            timeout=self._timeout,
        )

    def _discovery(self) -> dict[str, Any]:
        if self._metadata is None:
            try:
                with self._http() as http:
                    response = http.get(self.DISCOVERY_URL)
                    response.raise_for_status()
                    self._metadata = response.json()
            except httpx2.HTTPError as exc:
                raise SignInError(PROVIDER_ERROR) from exc
        return self._metadata

    def _key_set(self, refresh: bool = False) -> KeySet:
        if self._keys is None or refresh:
            try:
                with self._http() as http:
                    response = http.get(self._discovery()["jwks_uri"])
                    response.raise_for_status()
                    self._keys = KeySet.import_key_set(response.json())
            except (httpx2.HTTPError, KeyError, ValueError, JoseError) as exc:
                raise SignInError(PROVIDER_ERROR) from exc
        return self._keys

    def authorization_url(
        self, *, redirect_uri: str, state: str, nonce: str, code_verifier: str
    ) -> str:
        endpoint = self._discovery()["authorization_endpoint"]
        with self._oauth(redirect_uri) as oauth:
            url, _ = oauth.create_authorization_url(
                endpoint,
                state=state,
                nonce=nonce,
                code_verifier=code_verifier,
                prompt="select_account",
            )
        return url

    def exchange_code(self, *, code: str, redirect_uri: str, code_verifier: str) -> dict[str, Any]:
        endpoint = self._discovery()["token_endpoint"]
        try:
            with self._oauth(redirect_uri) as oauth:
                return dict(oauth.fetch_token(endpoint, code=code, code_verifier=code_verifier))
        except Exception as exc:  # Authlib raises several types; the reason is all we keep.
            raise SignInError(PROVIDER_ERROR) from exc

    def _decode(self, id_token: str) -> dict[str, Any]:
        try:
            try:
                token = jwt.decode(id_token, self._key_set(), algorithms=["RS256"])
            except JoseError:
                # Google rotates its keys: fetch them again once before refusing.
                token = jwt.decode(id_token, self._key_set(refresh=True), algorithms=["RS256"])
        except (JoseError, ValueError) as exc:
            raise SignInError(INVALID_TOKEN) from exc
        return token.claims

    def verified_email(self, tokens: dict[str, Any], *, nonce: str) -> VerifiedIdentity:
        id_token = tokens.get("id_token")
        if not isinstance(id_token, str):
            raise SignInError(INVALID_TOKEN)
        claims = self._decode(id_token)
        registry = jwt.JWTClaimsRegistry(
            leeway=60,
            iss={"essential": True, "values": list(self.ISSUERS)},
            aud={"essential": True, "value": self._client_id},
            exp={"essential": True},
            nonce={"essential": True, "value": nonce},
        )
        try:
            registry.validate(claims)
        except JoseError as exc:
            raise SignInError(INVALID_TOKEN) from exc
        email = claims.get("email")
        if not isinstance(email, str) or not email:
            raise SignInError(NO_EMAIL)
        if claims.get("email_verified") is not True:
            raise SignInError(EMAIL_UNVERIFIED)
        name = claims.get("name")
        return VerifiedIdentity(email=email.lower(), name=name if isinstance(name, str) else "")
