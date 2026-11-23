"""In-memory mailbox with the same interface as the real adapters, for tests and local work."""

from collections import defaultdict
from datetime import datetime

from deeco.modules.channels.schemas import ChannelAccountRead, ChannelMessage, PollResult


class FakeMailbox:
    channel = "email"

    def __init__(self) -> None:
        self._messages: dict[str, list[ChannelMessage]] = defaultdict(list)
        self.poll_calls = 0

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
