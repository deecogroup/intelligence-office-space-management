"""Platform routes: the current staff user and staff sign-in (#19, spec section 5.5).

Sign-in, per provider (`google`; `entra` later):
1. `GET /auth/login/{provider}` sets a short signed flow cookie (state, nonce, PKCE verifier)
   and redirects to the provider.
2. `GET /auth/callback/{provider}` checks state, exchanges the code, verifies the ID token and
   its nonce, matches the verified email against the active staff users of the staff tenant,
   and sets the session cookie. One staff user per email, whichever provider.
3. Failures redirect to the staff app with a fixed reason code (`?sign_in_error=`), never
   provider text, and set no session cookie.
"""

import hmac
import logging
import secrets
import uuid

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import RedirectResponse

from deeco.core.database import SessionDep
from deeco.core.tenancy import set_tenant
from deeco.modules.platform import service
from deeco.modules.platform.auth import (
    SESSION_COOKIE,
    SESSION_PURPOSE,
    SignInConfig,
    StaffUserDep,
    check_origin,
    sign_in_config,
)
from deeco.modules.platform.providers import SignInError
from deeco.modules.platform.schemas import StaffUser

logger = logging.getLogger("deeco.platform.auth")

router = APIRouter(prefix="/platform", tags=["platform"])
auth_router = APIRouter(prefix="/auth", tags=["auth"])

FLOW_COOKIE = "__Secure-deeco_sign_in"
FLOW_PURPOSE = "flow"
FLOW_SECONDS = 600
FLOW_PATH = "/api/v1/auth"
SUCCESS_PATH = "/"
ERROR_PATH = "/?sign_in_error="

# Reason codes added here; the providers add theirs (providers.py).
PROVIDER_UNAVAILABLE = "provider_unavailable"
STATE_MISMATCH = "state_mismatch"
NOT_ALLOWED = "not_allowed"


@router.get("/me")
def me(user: StaffUserDep) -> StaffUser:
    return user


def _redirect_uri(request: Request, config: SignInConfig, provider: str) -> str:
    base = config.base_url or str(request.base_url).rstrip("/")
    return f"{base}/api/v1/auth/callback/{provider}"


def _fail(provider: str, reason: str, email: str | None = None) -> RedirectResponse:
    # PDPL: the domain is enough to tell staff accounts from strangers; no full email in logs.
    domain = email.rsplit("@", 1)[-1] if email and "@" in email else "-"
    logger.warning(
        "sign-in refused provider=%s reason=%s email_domain=%s", provider, reason, domain
    )
    response = RedirectResponse(ERROR_PATH + reason, status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=True, httponly=True)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True)
    return response


@auth_router.get("/login/{provider}")
def login(provider: str, request: Request) -> Response:
    config = sign_in_config(request)
    auth_provider = config.providers.get(provider)
    if auth_provider is None or not config.ready or config.signer is None:
        return _fail(provider, PROVIDER_UNAVAILABLE)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)  # 86 characters, within PKCE's 43 to 128
    try:
        url = auth_provider.authorization_url(
            redirect_uri=_redirect_uri(request, config, provider),
            state=state,
            nonce=nonce,
            code_verifier=code_verifier,
        )
    except SignInError as exc:
        return _fail(provider, exc.reason)
    flow = config.signer.dumps(
        FLOW_PURPOSE, {"p": provider, "s": state, "n": nonce, "v": code_verifier}, FLOW_SECONDS
    )
    response = RedirectResponse(url, status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        FLOW_COOKIE,
        flow,
        max_age=FLOW_SECONDS,
        path=FLOW_PATH,
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@auth_router.get("/callback/{provider}")
def callback(
    provider: str,
    request: Request,
    session: SessionDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    config = sign_in_config(request)
    auth_provider = config.providers.get(provider)
    tenant_id = config.staff_tenant_id
    if auth_provider is None or config.signer is None or tenant_id is None:
        return _fail(provider, PROVIDER_UNAVAILABLE)
    flow = config.signer.loads(FLOW_PURPOSE, request.cookies.get(FLOW_COOKIE))
    if (
        flow is None
        or flow.get("p") != provider
        or not state
        or not hmac.compare_digest(state, str(flow.get("s", "")))
    ):
        return _fail(provider, STATE_MISMATCH)
    if error or not code:
        return _fail(provider, "provider_error")
    try:
        tokens = auth_provider.exchange_code(
            code=code,
            redirect_uri=_redirect_uri(request, config, provider),
            code_verifier=str(flow["v"]),
        )
        identity = auth_provider.verified_email(tokens, nonce=str(flow["n"]))
    except SignInError as exc:
        return _fail(provider, exc.reason)

    set_tenant(session, tenant_id)
    user = service.find_active_staff_user(session, tenant_id, identity.email)
    if user is None:
        return _fail(provider, NOT_ALLOWED, identity.email)
    service.record_sign_in(session, tenant_id, uuid.UUID(user.id))
    logger.info("sign-in succeeded provider=%s user_id=%s", provider, user.id)

    value = config.signer.dumps(
        SESSION_PURPOSE, {"uid": user.id, "tid": str(tenant_id)}, config.session_seconds
    )
    response = RedirectResponse(SUCCESS_PATH, status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=True, httponly=True)
    response.set_cookie(
        SESSION_COOKIE,
        value,
        max_age=config.session_seconds,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@auth_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request) -> Response:
    check_origin(request)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True)
    return response


@auth_router.get("/me")
def auth_me(user: StaffUserDep) -> StaffUser:
    return user
