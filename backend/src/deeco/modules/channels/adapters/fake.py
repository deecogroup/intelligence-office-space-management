"""In-memory mailbox with the same interface as the real adapters, for tests and local work."""

import itertools
import uuid
from collections import defaultdict
from datetime import UTC, datetime

from deeco.modules.channels.adapters import (
    AttachmentUnavailable,
    SendError,
    SendOutcomeUnknown,
)
from deeco.modules.channels.schemas import (
    ChannelAccountRead,
    ChannelMessage,
    OutgoingNew,
    OutgoingReply,
    PollResult,
    SentMessage,
)


class FakeMailbox:
    channel = "email"

    def __init__(self) -> None:
        self._messages: dict[str, list[ChannelMessage]] = defaultdict(list)
        self.poll_calls = 0
        # Every message the provider accepted, per account: (key, kind, message, sent).
        self.sent: list[tuple[str, str, OutgoingReply | OutgoingNew, SentMessage]] = []
        # Set to make the next send fail: `SendError` (refused, not sent), or
        # `SendOutcomeUnknown` (sent, but the answer is lost, as after a timeout).
        self.fail_next: SendError | SendOutcomeUnknown | None = None
        # Provider ids are unique, like Gmail's: a second mailbox (another demo run on the
        # same database) must not reuse the first one's, or a reply looks already stored.
        self._prefix = uuid.uuid4().hex[:8]
        self._ids = itertools.count(1)
        # Attachment bytes by (message id, attachment id), for the attachment scan (US-32).
        self.files: dict[tuple[str, str], bytes] = {}
        self.fetch_calls = 0

    def deliver(self, account_external_id: str, message: ChannelMessage) -> None:
        """Put a message in the mailbox, as if the provider had received it."""
        self._messages[account_external_id].append(message)

    def poll(self, account: ChannelAccountRead, since: datetime, limit: int) -> PollResult:
        self.poll_calls += 1
        found = sorted(
            (m for m in self._messages[account.external_id] if m.received_at >= since),
            key=lambda m: (m.received_at, m.external_message_id),
        )
        batch = found[:limit]
        return PollResult(
            messages=batch,
            next_cursor=batch[-1].received_at if batch else None,
            has_more=len(found) > limit,
        )

    def send_reply(self, account: ChannelAccountRead, reply: OutgoingReply) -> SentMessage:
        return self._send(account, "reply", reply, reply.thread_id)

    def send_new(self, account: ChannelAccountRead, message: OutgoingNew) -> SentMessage:
        return self._send(account, "new", message, None)

    def find_sent(
        self, account: ChannelAccountRead, idempotency_key: str, since: datetime
    ) -> SentMessage | None:
        for key, _, _, sent in self.sent:
            if key == idempotency_key and sent.sent_at >= since:
                return sent
        return None

    def fetch_attachment(
        self, account: ChannelAccountRead, external_message_id: str, attachment_id: str
    ) -> bytes:
        self.fetch_calls += 1
        data = self.files.get((external_message_id, attachment_id))
        if data is None:
            raise AttachmentUnavailable("not_found")
        return data

    def _send(
        self,
        account: ChannelAccountRead,
        kind: str,
        message: OutgoingReply | OutgoingNew,
        thread_id: str | None,
    ) -> SentMessage:
        failure, self.fail_next = self.fail_next, None
        if isinstance(failure, SendError):
            raise failure
        n = f"{self._prefix}-{next(self._ids)}"
        sent = SentMessage(
            external_message_id=f"sent-{n}",
            external_thread_id=thread_id or f"sent-thread-{n}",
            sent_at=datetime.now(UTC),
            external_ref=f"sent-{n}@{account.external_id}",
        )
        self.sent.append((message.idempotency_key, kind, message, sent))
        if failure is not None:
            raise failure
        return sent
