"""Channel adapters: each turns one provider's messages into `ChannelMessage` (#41).

Adapters are pure readers: they store nothing and never change mailbox state. The
caller stores the cursor after a batch is saved, so an adapter stays stateless.
"""

from datetime import datetime
from typing import Protocol

from deeco.modules.channels.schemas import ChannelAccountRead, PollResult


class ChannelAdapter(Protocol):
    channel: str

    def poll(self, account: ChannelAccountRead, since: datetime, limit: int) -> PollResult:
        """Messages received at or after `since`, oldest first, at most `limit`."""
        ...


# Sending (`send_reply`, `send_new`) joins this interface with #41's send path (US-17).
