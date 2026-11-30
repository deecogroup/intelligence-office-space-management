"""Who is calling: the `current_staff_user` dependency (#17 stub, real sign-in from #19).

- `APP_ENV=local`: the fixed dev user, so local work needs no provider. Never anywhere else.
- Elsewhere: the signed session cookie set by the sign-in callback (`router.py`). No cookie,
  a bad or expired cookie, or a deactivated user answers 401.

Routes keep depending on `StaffUserDep`; they do not change.

CSRF: the session cookie is `SameSite=Lax`, so browsers do not send it on cross-site POST,
PUT, PATCH or DELETE. In addition, a state-changing request whose `Origin` header names
another host is refused (403).
"""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.platform import service
from deeco.modules.platform.cookies import CookieSigner
from deeco.modules.platform.providers import AuthProvider, GoogleProvider
from deeco.modules.platform.schemas import StaffUser

logger = logging.getLogger("deeco.platform.auth")

# Fixed identity for local development only.
DEV_STAFF_USER = StaffUser(id="dev-staff", email="dev@example.com", full_name="Local Developer")

# `__Host-`: the browser accepts it only with Secure, Path=/ and no Domain.
SESSION_COOKIE = "__Host-deeco_session"
SESSION_PURPOSE = "session"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass
class SignInConfig:
    """Everything sign-in needs, built once from settings (`build_sign_in`)."""

    signer: CookieSigner | None
    staff_tenant_id: uuid.UUID | None
    session_seconds: int
    base_url: str | None
    providers: dict[str, AuthProvider] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.signer is not None and self.staff_tenant_id is not None


def build_sign_in(settings: Settings) -> SignInConfig:
    signer = None
    if settings.auth_session_key is not None:
        previous = settings.auth_session_previous_key
        signer = CookieSigner(
            settings.auth_session_key.get_secret_value(),
            previous.get_secret_value() if previous else None,
        )
    providers: dict[str, AuthProvider] = {}
    if settings.auth_google_client_id and settings.auth_google_client_secret:
        providers["google"] = GoogleProvider(
            settings.auth_google_client_id, settings.auth_google_client_secret.get_secret_value()
        )
    return SignInConfig(
        signer=signer,
        staff_tenant_id=settings.auth_staff_tenant_id,
        session_seconds=settings.auth_session_hours * 3600,
        base_url=settings.app_base_url.rstrip("/") if settings.app_base_url else None,
        providers=providers,
    )


def sign_in_config(request: Request) -> SignInConfig:
    return request.app.state.sign_in


def check_origin(request: Request) -> None:
    """Refuse a state-changing request sent from another site's page."""
    if request.method in SAFE_METHODS:
        return
    origin = request.headers.get("origin")
    if origin is None:
        return  # not a browser cross-site request; SameSite already keeps the cookie away
    if urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-site request")


def _unauthenticated() -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")


def current_staff_user(request: Request) -> StaffUser:
    if request.app.state.settings.app_env == "local":
        return DEV_STAFF_USER
    config = sign_in_config(request)
    if config.signer is None:
        raise _unauthenticated()
    check_origin(request)
    data = config.signer.loads(SESSION_PURPOSE, request.cookies.get(SESSION_COOKIE))
    if data is None:
        raise _unauthenticated()
    try:
        user_id = uuid.UUID(str(data["uid"]))
        tenant_id = uuid.UUID(str(data["tid"]))
    except (KeyError, ValueError):
        raise _unauthenticated() from None
    # A session of its own, so binding the staff tenant here never changes the tenant the
    # request's own session works in.
    with Session(request.app.state.engine) as session:
        set_tenant(session, tenant_id)
        user = service.get_active_staff_user(session, tenant_id, user_id)
    if user is None:
        raise _unauthenticated()
    return user


StaffUserDep = Annotated[StaffUser, Depends(current_staff_user)]
