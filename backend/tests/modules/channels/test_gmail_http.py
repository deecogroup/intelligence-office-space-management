"""#41: the signed-in Gmail client, against a fake Google (httpx.MockTransport)."""

import json
import uuid

import httpx
import pytest

from deeco.core.config import Settings
from deeco.modules.channels.adapters import SendError, SendOutcomeUnknown, SendRateLimited
from deeco.modules.channels.adapters.gmail_http import (
    GmailApiError,
    GmailAuthError,
    GmailHttpApi,
    adapter_for,
    gmail_configured,
)
from deeco.modules.channels.schemas import ChannelAccountRead

MAILBOX = "bebee.parking@gmail.example"


class FakeGoogle:
    """Token endpoint, profile, list (two pages), get and send, with switchable failures."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.profile_email = MAILBOX
        self.token_status = 200
        self.tokens_issued = 0
        self.send_responses: list = []
        self.read_status: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if request.url.host == "oauth2.googleapis.com":
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            self.tokens_issued += 1
            return httpx.Response(
                200, json={"access_token": f"at-{self.tokens_issued}", "expires_in": 3600}
            )
        if path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": self.profile_email})
        if self.read_status and request.method == "GET":
            return httpx.Response(
                self.read_status.pop(0), json={"error": {"errors": [{"reason": "x"}]}}
            )
        if path.endswith("/messages") and request.method == "GET":
            if request.url.params.get("pageToken") == "p2":
                return httpx.Response(200, json={"messages": [{"id": "m3"}]})
            return httpx.Response(
                200, json={"messages": [{"id": "m1"}, {"id": "m2"}], "nextPageToken": "p2"}
            )
        if "/messages/" in path and request.method == "GET":
            assert request.url.params["format"] == "full"
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[1]})
        if path.endswith("/messages/send"):
            self.last_send = json.loads(request.content)
            if self.send_responses:
                item = self.send_responses.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            return httpx.Response(
                200, json={"id": "sent-1", "threadId": self.last_send.get("threadId", "t-new")}
            )
        return httpx.Response(404)


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def api(google) -> GmailHttpApi:
    return GmailHttpApi(
        mailbox=MAILBOX.upper(),
        client_id="cid",
        client_secret="secret",
        refresh_token="rt",
        http=httpx.Client(transport=httpx.MockTransport(google)),
    )


def test_lists_every_page_and_gets_full_messages(api, google) -> None:
    assert list(api.list_message_ids(MAILBOX, "after:1")) == ["m1", "m2", "m3"]
    assert api.get_message(MAILBOX, "m2") == {"id": "m2"}
    # One token for all calls, checked against the mailbox once.
    assert google.tokens_issued == 1
    assert sum(1 for _, p in google.calls if p.endswith("/profile")) == 1


def test_a_token_for_another_mailbox_is_refused(api, google) -> None:
    google.profile_email = "someone.else@gmail.example"
    with pytest.raises(GmailAuthError) as error:
        list(api.list_message_ids(MAILBOX, "after:1"))
    assert error.value.code == "wrong_mailbox"
    assert not any(p.endswith("/messages") for _, p in google.calls)


def test_calls_for_another_mailbox_are_refused(api) -> None:
    with pytest.raises(GmailAuthError):
        api.get_message("other@gmail.example", "m1")


def test_revoked_refresh_token(api, google) -> None:
    google.token_status = 400
    with pytest.raises(GmailAuthError) as error:
        api.get_message(MAILBOX, "m1")
    assert error.value.code == "invalid_grant"


def test_expired_access_token_is_refreshed_once(api, google) -> None:
    api.get_message(MAILBOX, "m1")
    google.read_status = [401]
    assert api.get_message(MAILBOX, "m2") == {"id": "m2"}
    assert google.tokens_issued == 2


def test_read_error_is_raised_for_the_poller_to_back_off(api, google) -> None:
    google.read_status = [503]
    with pytest.raises(GmailApiError) as error:
        api.get_message(MAILBOX, "m1")
    assert error.value.status == 503


def test_send_in_thread(api, google) -> None:
    assert api.send_message(MAILBOX, "cmF3", "t-1") == {"id": "sent-1", "threadId": "t-1"}
    assert google.last_send == {"raw": "cmF3", "threadId": "t-1"}


def test_send_new_message_without_thread(api, google) -> None:
    api.send_message(MAILBOX, "cmF3", None)
    assert google.last_send == {"raw": "cmF3"}


@pytest.mark.parametrize(
    ("response", "error", "code"),
    [
        (httpx.Response(429, json={}), SendRateLimited, "rate_limited"),
        (
            httpx.Response(403, json={"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}),
            SendRateLimited,
            "rate_limited",
        ),
        (
            httpx.Response(400, json={"error": {"errors": [{"reason": "invalidArgument"}]}}),
            SendError,
            None,
        ),
        (httpx.Response(500, json={}), SendOutcomeUnknown, "server_error"),
        (httpx.ReadTimeout("slow"), SendOutcomeUnknown, "timeout"),
        (httpx.ConnectError("down"), SendError, "connect_failed"),
        (httpx.RemoteProtocolError("cut"), SendOutcomeUnknown, "connection_lost"),
    ],
)
def test_send_failures_map_to_the_send_outcomes(api, google, response, error, code) -> None:
    google.send_responses = [response]
    with pytest.raises(error) as raised:
        api.send_message(MAILBOX, "cmF3", "t-1")
    if code:
        assert raised.value.code == code


def test_send_with_a_refused_token_refreshes_once_then_sends(api, google) -> None:
    api.get_message(MAILBOX, "m1")
    google.send_responses = [httpx.Response(401, json={})]
    assert api.send_message(MAILBOX, "cmF3", None)["id"] == "sent-1"
    assert google.tokens_issued == 2


def test_send_when_the_refresh_token_is_revoked_is_not_sent(api, google) -> None:
    google.token_status = 400
    with pytest.raises(SendError) as raised:
        api.send_message(MAILBOX, "cmF3", None)
    assert raised.value.code == "auth_invalid_grant"
    assert not any(p.endswith("/send") for _, p in google.calls)


def _settings(**fields) -> Settings:
    return Settings(_env_file=None, **fields)


def test_configured_needs_all_four_settings() -> None:
    full = {
        "gmail_mailbox": MAILBOX,
        "gmail_client_id": "cid",
        "gmail_client_secret": "s",
        "gmail_refresh_token": "rt",
    }
    assert gmail_configured(_settings(**full))
    assert not gmail_configured(_settings(**{**full, "gmail_refresh_token": None}))


def test_poller_gets_an_adapter_only_for_the_configured_mailbox() -> None:
    pick = adapter_for(
        _settings(
            gmail_mailbox=MAILBOX,
            gmail_client_id="c",
            gmail_client_secret="s",
            gmail_refresh_token="r",
        )
    )

    def account(address: str) -> ChannelAccountRead:
        return ChannelAccountRead(
            id=uuid.uuid4(),
            tenant_id=uuid.uuid4(),
            channel="email",
            external_id=address,
            display_name="x",
            status="active",
            secret_ref=None,
        )

    assert pick(account(MAILBOX.upper())) is not None
    assert pick(account("parking-demo-1@bebee.example")) is None
