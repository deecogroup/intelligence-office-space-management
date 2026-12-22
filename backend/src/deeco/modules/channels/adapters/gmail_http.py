"""The signed-in Gmail client behind `gmail.GmailApi` (#41): OAuth for the one parking mailbox.

Sign-in (spec option A): the mailbox owner approves our app once with
`scripts/gmail_authorize.py`; we keep only the refresh token (Key Vault in Azure, `.env`
locally) and trade it for short-lived access tokens here. The mailbox password is never
used. Scopes are read and send only (`gmail.readonly`, `gmail.send`): the app cannot
delete, move or label mail.

Every access token is checked against the configured mailbox (`users/me/profile`), so a
token for another account is refused before any mail is read or sent.

Errors on send map to the send path's outcomes (`outbound.py`): `SendError` when Gmail
refused it or the connection never opened (nothing went out), `SendRateLimited`, and
`SendOutcomeUnknown` when the request may have reached Gmail (a timeout after it left, or
a server error); the retry then looks in sent mail first. Logs hold status codes and ids
only, never addresses or text.
"""

import logging
import time
from collections.abc import Callable, Iterable

import httpx

from deeco.core.config import Settings
from deeco.modules.channels.adapters import (
    AttachmentUnavailable,
    SendError,
    SendOutcomeUnknown,
    SendRateLimited,
)
from deeco.modules.channels.adapters.gmail import GmailAdapter
from deeco.modules.channels.schemas import ChannelAccountRead

logger = logging.getLogger("deeco.channels.gmail")

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
)
# Refresh a little before Google's expiry, so a call never starts with a dying token.
_EXPIRY_MARGIN_SECONDS = 60
_RATE_LIMIT_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded"}


class GmailAuthError(Exception):
    """The refresh token was refused (revoked or expired), or it belongs to another
    mailbox. `code` is short: `invalid_grant`, `wrong_mailbox`, `token_error`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class GmailApiError(Exception):
    """Gmail answered a read with an error. The poller backs off and tries again."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


class GmailHttpApi:
    def __init__(
        self,
        *,
        mailbox: str,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        timeout: float = 30.0,
        http: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.mailbox = mailbox.strip().lower()
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._http = http or httpx.Client(timeout=timeout)
        self._clock = clock
        self._access_token: str | None = None
        self._expires_at = 0.0

    # GmailApi

    def list_message_ids(self, mailbox: str, query: str) -> Iterable[str]:
        self._check_mailbox(mailbox)
        page: str | None = None
        while True:
            params = {"q": query, "maxResults": "500"}
            if page:
                params["pageToken"] = page
            body = self._read("GET", "/messages", params=params)
            for message in body.get("messages", []):
                yield message["id"]
            page = body.get("nextPageToken")
            if not page:
                return

    def get_message(self, mailbox: str, message_id: str) -> dict:
        self._check_mailbox(mailbox)
        return self._read("GET", f"/messages/{message_id}", params={"format": "full"})

    def get_attachment(self, mailbox: str, message_id: str, attachment_id: str) -> dict:
        self._check_mailbox(mailbox)
        try:
            return self._read(
                "GET", f"/messages/{message_id}/attachments/{attachment_id}", params={}
            )
        except GmailAuthError as exc:
            raise AttachmentUnavailable(f"auth_{exc.code}") from exc
        except GmailApiError as exc:
            raise AttachmentUnavailable(f"http_{exc.status}") from exc
        except httpx.TransportError as exc:
            raise AttachmentUnavailable("connection") from exc

    def send_message(self, mailbox: str, raw: str, thread_id: str | None) -> dict:
        self._check_mailbox(mailbox)
        payload: dict[str, str] = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
        try:
            token = self._token()
        except GmailAuthError as exc:
            raise SendError(f"auth_{exc.code}") from exc
        for attempt in (1, 2):
            try:
                response = self._http.post(
                    f"{API_URL}/messages/send",
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # The connection never opened: nothing reached Gmail.
                raise SendError("connect_failed") from exc
            except httpx.TimeoutException as exc:
                raise SendOutcomeUnknown("timeout") from exc
            except httpx.TransportError as exc:
                raise SendOutcomeUnknown("connection_lost") from exc
            if response.status_code == 401 and attempt == 1:
                # Gmail refused the token, so nothing was sent: refresh once and try again.
                try:
                    token = self._refresh()
                except GmailAuthError as exc:
                    raise SendError(f"auth_{exc.code}") from exc
                continue
            return self._send_result(response)
        raise SendError("unauthorized")

    # Tokens

    def _token(self) -> str:
        if self._access_token is None or self._clock() >= self._expires_at:
            return self._refresh()
        return self._access_token

    def _refresh(self) -> str:
        try:
            response = self._http.post(
                TOKEN_URL,
                data={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "refresh_token": self._refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        except httpx.HTTPError as exc:
            raise GmailAuthError("token_error") from exc
        if response.status_code != 200:
            code = _error_code(response) or f"http_{response.status_code}"
            logger.warning(
                "gmail token refresh refused status=%s error=%s", response.status_code, code
            )
            raise GmailAuthError("invalid_grant" if code == "invalid_grant" else "token_error")
        body = response.json()
        self._access_token = body["access_token"]
        self._expires_at = (
            self._clock() + int(body.get("expires_in", 3600)) - _EXPIRY_MARGIN_SECONDS
        )
        self._check_profile()
        return self._access_token

    def _check_profile(self) -> None:
        """The token must belong to the configured mailbox, checked on every new token."""
        response = self._http.get(
            f"{API_URL}/profile", headers={"Authorization": f"Bearer {self._access_token}"}
        )
        if response.status_code != 200:
            self._access_token = None
            raise GmailAuthError("token_error")
        if response.json().get("emailAddress", "").strip().lower() != self.mailbox:
            self._access_token = None
            logger.error("gmail token belongs to another mailbox; refusing to use it")
            raise GmailAuthError("wrong_mailbox")

    # Requests

    def _read(self, method: str, path: str, *, params: dict[str, str]) -> dict:
        token = self._token()
        for attempt in (1, 2):
            response = self._http.request(
                method,
                f"{API_URL}{path}",
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code == 401 and attempt == 1:
                token = self._refresh()
                continue
            if response.status_code != 200:
                code = _error_code(response) or "error"
                logger.warning("gmail read failed status=%s error=%s", response.status_code, code)
                raise GmailApiError(response.status_code, code)
            return response.json()
        raise GmailApiError(401, "unauthorized")

    def _send_result(self, response: httpx.Response) -> dict:
        status = response.status_code
        if status == 200:
            return response.json()
        code = _error_code(response) or f"http_{status}"
        logger.warning("gmail send failed status=%s error=%s", status, code)
        if status == 429 or (status == 403 and code in _RATE_LIMIT_REASONS):
            raise SendRateLimited()
        if status >= 500:
            # Gmail may have accepted it before failing; the retry looks in sent mail first.
            raise SendOutcomeUnknown("server_error")
        raise SendError(code if code.startswith("http_") else f"http_{status}_{code}")

    def _check_mailbox(self, mailbox: str) -> None:
        if mailbox.strip().lower() != self.mailbox:
            raise GmailAuthError("wrong_mailbox")


def _error_code(response: httpx.Response) -> str | None:
    """Google's short error reason (`invalid_grant`, `rateLimitExceeded`), never the text."""
    try:
        body = response.json()
    except ValueError:
        return None
    error = body.get("error")
    if isinstance(error, str):
        return error
    if isinstance(error, dict):
        reasons = [e.get("reason") for e in error.get("errors", []) if e.get("reason")]
        return reasons[0] if reasons else error.get("status")
    return None


def gmail_configured(settings: Settings) -> bool:
    return bool(
        settings.gmail_mailbox
        and settings.gmail_client_id
        and settings.gmail_client_secret
        and settings.gmail_refresh_token
    )


def gmail_adapter(settings: Settings) -> GmailAdapter:
    """The Gmail adapter for the configured mailbox. Raises when Gmail is not configured."""
    if not gmail_configured(settings):
        raise GmailAuthError("not_configured")
    assert settings.gmail_client_secret and settings.gmail_refresh_token
    return GmailAdapter(
        GmailHttpApi(
            mailbox=settings.gmail_mailbox or "",
            client_id=settings.gmail_client_id or "",
            client_secret=settings.gmail_client_secret.get_secret_value(),
            refresh_token=settings.gmail_refresh_token.get_secret_value(),
            timeout=settings.gmail_timeout_seconds,
        )
    )


def adapter_for(settings: Settings) -> Callable[[ChannelAccountRead], GmailAdapter | None]:
    """For the poller: the configured mailbox's adapter; none for any other account (for
    example the demo mailboxes in a local database), which the poller then skips."""
    adapter = gmail_adapter(settings)
    mailbox = (settings.gmail_mailbox or "").strip().lower()

    def pick(account: ChannelAccountRead) -> GmailAdapter | None:
        if account.channel != "email" or account.external_id.strip().lower() != mailbox:
            return None
        return adapter

    return pick
