"""Channel adapters: each turns one provider's messages into `ChannelMessage` (#41), and
sends replies and new messages through the same channel account.

Reading never changes mailbox state; the caller stores the cursor after a batch is saved,
so an adapter stays stateless. Sending is not idempotent by itself: `outbound.py` owns the
idempotency key and calls `send_*` at most once per key unless the send is known to have
failed. Every send carries its key (`SEND_KEY_HEADER` for email), so `find_sent` can tell
whether a send whose answer was lost went out.
"""

from datetime import datetime
from typing import Protocol

from deeco.modules.channels.schemas import (
    ChannelAccountRead,
    OutgoingNew,
    OutgoingReply,
    PollResult,
    SentMessage,
)


class SendError(Exception):
    """The provider refused the send; nothing went out. `code` is short, never text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SendRateLimited(SendError):
    def __init__(self) -> None:
        super().__init__("rate_limited")


class SendOutcomeUnknown(Exception):
    """The request may have reached the provider (for example a timeout after it left)."""

    def __init__(self, code: str = "timeout") -> None:
        super().__init__(code)
        self.code = code


class AttachmentUnavailable(Exception):
    """The provider could not give an attachment (gone, refused, not connected). `code` is
    short, never text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ChannelAdapter(Protocol):
    channel: str

    def poll(self, account: ChannelAccountRead, since: datetime, limit: int) -> PollResult:
        """Messages received at or after `since`, oldest first, at most `limit`."""
        ...

    def send_reply(self, account: ChannelAccountRead, reply: OutgoingReply) -> SentMessage:
        """Reply in the same thread, from the account's own address, to the sender only.
        Raises `SendError` (not sent) or `SendOutcomeUnknown` (maybe sent)."""
        ...

    def send_new(self, account: ChannelAccountRead, message: OutgoingNew) -> SentMessage:
        """A new message (staff notices, monthly notices: US-16, US-20)."""
        ...

    def find_sent(
        self, account: ChannelAccountRead, idempotency_key: str, since: datetime
    ) -> SentMessage | None:
        """A message sent at or after `since` that carries this key, if any."""
        ...

    def fetch_attachment(
        self, account: ChannelAccountRead, external_message_id: str, attachment_id: str
    ) -> bytes:
        """The bytes of one attachment of a received message (US-32: the attachment scan).
        Raises `AttachmentUnavailable` when the provider cannot give it."""
        ...
