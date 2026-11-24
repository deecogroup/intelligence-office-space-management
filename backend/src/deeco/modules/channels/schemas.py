import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Direction = Literal["in", "out"]


class Attachment(BaseModel):
    """Metadata only; files are not downloaded in version 1."""

    name: str
    content_type: str
    size: int
    provider_attachment_id: str | None = None


class ChannelMessage(BaseModel):
    """The common message shape every adapter returns (#41). No email-only fields:
    provider fields live in `channel_data`."""

    channel: str
    external_message_id: str
    external_thread_id: str | None
    direction: Direction
    # The raw sender: for email the `From` address, trimmed and lower-cased.
    sender_external_id: str
    sender_name: str | None = None
    # The provider's own receive (or send) time, UTC.
    received_at: datetime
    subject: str | None = None
    body_text: str = ""
    body_raw: str | None = None
    attachments: list[Attachment] = Field(default_factory=list)
    # True when the adapter sees reply markers (email: In-Reply-To, References or "Re:").
    # Only a reply joins the request that owns its thread.
    is_reply: bool = False
    # The id other messages use to answer this one (email: the RFC Message-ID).
    external_ref: str | None = None
    # Refs of the messages this one answers, closest first (email: In-Reply-To, then
    # References newest first). Picks the request when one thread holds several.
    reply_to_refs: list[str] = Field(default_factory=list)
    # Set by the adapter's filter for automatic mail; no request is created.
    ignored_reason: str | None = None
    channel_data: dict = Field(default_factory=dict)

    @property
    def has_text(self) -> bool:
        return bool(self.body_text.strip())


class ChannelAccountRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    channel: str
    external_id: str
    display_name: str
    status: str
    secret_ref: str | None


class PollResult(BaseModel):
    """Messages received at or after `since`, oldest first. `next_cursor` is the receive
    time of the last message returned; `has_more` means the limit was reached."""

    messages: list[ChannelMessage]
    next_cursor: datetime | None
    has_more: bool = False


IngestOutcome = Literal["created", "added", "duplicate", "ignored"]


class IngestResult(BaseModel):
    outcome: IngestOutcome
    request_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    reopened: bool = False


class RequestListItem(BaseModel):
    id: uuid.UUID
    request_number: int
    status: str
    status_group: str
    status_reason: str | None
    sender_external_id: str
    sender_name: str | None
    # The matched Directory member and company (US-02); empty for an unknown sender.
    member_id: uuid.UUID | None
    company_id: uuid.UUID | None
    subject: str | None
    has_text: bool
    received_at: datetime
    last_message_at: datetime
    message_count: int


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    direction: Direction
    sender_external_id: str
    sender_name: str | None
    received_at: datetime
    subject: str | None
    body_text: str
    has_text: bool
    attachments: list[Attachment]


class StatusChange(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    reason: str | None
    created_by: str
    created_at: datetime


class RequestRead(BaseModel):
    id: uuid.UUID
    request_number: int
    status: str
    status_group: str
    status_reason: str | None
    sender_external_id: str
    member_id: uuid.UUID | None
    company_id: uuid.UUID | None
    created_at: datetime
    closed_at: datetime | None
    messages: list[MessageRead]
    history: list[StatusChange]
