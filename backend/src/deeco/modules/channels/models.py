"""Channels tables: the #38 data model (channel accounts, requests, messages, status
history) and the two #41 helper tables US-01 needs (poll state, ignored messages).

Channel-neutral: shared columns never hold email-only fields; provider fields go in
`channel_data`. Every table except `channel_accounts` has row-level security by
`tenant_id` (set up in the migration). `channel_accounts` is the endpoint registry the
poller reads across tenants before it knows the tenant, so it holds no personal data and
no secret (only the Key Vault secret name).
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from deeco.core.database import Base
from deeco.core.tenancy import TenantRow
from deeco.modules.channels.statuses import STATUSES

Json = JSON().with_variant(JSONB(), "postgresql")

ACCOUNT_STATUSES = ("active", "disabled")
DIRECTIONS = ("in", "out")
# US-15: groups a request can be assigned to besides staff (migration 0026).
ASSIGNED_GROUPS = ("accounting",)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class ChannelAccount(TenantRow, Base):
    """One of BeBee's endpoints. Version 1: one row, the parking mailbox."""

    __tablename__ = "channel_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_channel_accounts_tenant_id_id"),
        # Across tenants: an incoming message carries only the endpoint id.
        UniqueConstraint("channel", "external_id", name="uq_channel_accounts_channel"),
        CheckConstraint(_in("status", ACCOUNT_STATUSES), name="status"),
    )

    # email, zalo, slack, teams: checked in code, not a database enum.
    channel: Mapped[str] = mapped_column(Text)
    # The endpoint's own id; for email the mailbox address, lower-cased.
    external_id: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="active")
    # Key Vault secret name, never the secret itself.
    secret_ref: Mapped[str | None] = mapped_column(Text)


# US-24: what the customer said to the spaces held for them.
HOLD_ANSWERS = ("confirm", "decline", "unclear")


class Request(TenantRow, Base):
    __tablename__ = "requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_requests_tenant_id_id"),
        UniqueConstraint("tenant_id", "request_number", name="uq_requests_tenant_id_number"),
        CheckConstraint(_in("status", STATUSES), name="status"),
        CheckConstraint(
            f"assigned_group IS NULL OR {_in('assigned_group', ASSIGNED_GROUPS)}",
            name="assigned_group",
        ),
        CheckConstraint(
            f"hold_answer IS NULL OR {_in('hold_answer', HOLD_ANSWERS)}", name="hold_answer"
        ),
        Index("ix_requests_tenant_id_status", "tenant_id", "status"),
        Index("ix_requests_tenant_id_assigned_group", "tenant_id", "assigned_group"),
    )

    # Per-tenant counter shown to staff ("#12").
    request_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, server_default="new")
    # Why processing stopped (stall statuses only), e.g. empty_body.
    status_reason: Mapped[str | None] = mapped_column(Text)
    # Filled by US-03 labelling.
    type: Mapped[str | None] = mapped_column(Text)
    type_source: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    summary_en: Mapped[str | None] = mapped_column(Text)
    extracted: Mapped[dict | None] = mapped_column(Json)
    # Raw sender of the first message; matched member fields are filled by US-02.
    sender_external_id: Mapped[str] = mapped_column(Text)
    # Directory ids: plain uuid columns until Directory and Platform users merge (#38).
    member_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    company_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    last_customer_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_staff_action_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # US-15: the group the request is with besides staff (`accounting`: a fee dispute the
    # recheck cannot settle), since when, and the note when the group handed it back.
    assigned_group: Mapped[str | None] = mapped_column(Text)
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handback_note: Mapped[str | None] = mapped_column(Text)
    # US-18 stale reminders: when the request last started waiting on staff (created, last
    # staff action, or back from waiting on the customer); empty while it is not with staff.
    # The reminders sent in this wait; 2 is "Overdue" on the queue.
    waiting_on_staff_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminder_count: Mapped[int] = mapped_column(Integer, server_default="0")
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handled_note: Mapped[str | None] = mapped_column(Text)
    # US-24: the customer's answer to the spaces held for them (`confirm`, `decline`,
    # `unclear`), who gave it (`ai`: read from their email; otherwise the staff member who
    # marked it), when, and the email it was read from. Cleared when a new hold starts.
    hold_answer: Mapped[str | None] = mapped_column(Text)
    hold_answered_by: Mapped[str | None] = mapped_column(Text)
    hold_answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hold_answer_message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)


class RequestMessage(TenantRow, Base):
    """Append-only, except that the send path later fills `sent_by` and
    `outbound_message_id`."""

    __tablename__ = "request_messages"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_request_messages_tenant_id_id"),
        # The dedupe key.
        UniqueConstraint(
            "channel_account_id",
            "external_message_id",
            name="uq_request_messages_channel_account_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "channel_account_id"],
            ["channel_accounts.tenant_id", "channel_accounts.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("direction", DIRECTIONS), name="direction"),
        Index("ix_request_messages_request_id", "request_id"),
        Index("ix_request_messages_thread", "channel_account_id", "external_thread_id"),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    channel: Mapped[str] = mapped_column(Text)
    channel_account_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    direction: Mapped[str] = mapped_column(Text)
    external_message_id: Mapped[str] = mapped_column(Text)
    external_thread_id: Mapped[str | None] = mapped_column(Text)
    # Always stored, even when no member matches (US-02).
    sender_external_id: Mapped[str] = mapped_column(Text)
    sender_name: Mapped[str | None] = mapped_column(Text)
    # Directory identity matched by US-02; empty for an unknown sender.
    member_identity_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # Received time for `in`, sent time for `out`; the provider's own time.
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    subject: Mapped[str | None] = mapped_column(Text)
    body_text: Mapped[str] = mapped_column(Text, server_default="")
    body_raw: Mapped[str | None] = mapped_column(Text)
    has_text: Mapped[bool] = mapped_column(Boolean)
    # Metadata only: name, content type, size, provider attachment id.
    attachments: Mapped[list] = mapped_column(Json, default=list)
    channel_data: Mapped[dict] = mapped_column(Json, default=dict)
    sent_by: Mapped[str | None] = mapped_column(Text)
    outbound_message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)


class RequestStatusHistory(TenantRow, Base):
    __tablename__ = "request_status_history"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_request_status_history_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        Index("ix_request_status_history_request_id", "request_id"),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)


class ChannelPollState(Base):
    """Poll cursor and health per account (#41); the cursor stays out of channel_accounts."""

    __tablename__ = "channel_poll_state"
    __table_args__ = (
        # One row per account, so the account id is this table's id (#20 asks for
        # unique (tenant_id, id) on every table).
        UniqueConstraint(
            "tenant_id", "channel_account_id", name="uq_channel_poll_state_tenant_id_account"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "channel_account_id"],
            ["channel_accounts.tenant_id", "channel_accounts.id"],
            ondelete="RESTRICT",
        ),
    )

    channel_account_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # Largest provider receive time in the last saved batch.
    cursor: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A short error code, never message text.
    last_error: Mapped[str | None] = mapped_column(Text)
    error_count: Mapped[int] = mapped_column(Integer, server_default="0")


class InboundIgnored(Base):
    """Messages that never become requests (automatic replies, own notices). No body."""

    __tablename__ = "inbound_ignored"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_inbound_ignored_tenant_id_id"),
        UniqueConstraint(
            "channel_account_id",
            "external_message_id",
            name="uq_inbound_ignored_channel_account_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "channel_account_id"],
            ["channel_accounts.tenant_id", "channel_accounts.id"],
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    channel_account_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    external_message_id: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


LLM_CALL_STATUSES = ("ok", "invalid", "error")


class LlmCall(TenantRow, Base):
    """One row per `llm.py` call (#41): tokens, latency and outcome per tenant. Never the
    prompt, the email or the model's answer; the answer is stored with the request."""

    __tablename__ = "llm_calls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_llm_calls_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["request_messages.tenant_id", "request_messages.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", LLM_CALL_STATUSES), name="status"),
        Index("ix_llm_calls_tenant_id_created_at", "tenant_id", "created_at"),
        Index("ix_llm_calls_request_id", "request_id"),
    )

    # Empty for calls that belong to no request (for example a notice draft).
    request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    task: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cache_read_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cache_write_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text)
    # A short code (timeout, rate_limited, schema, ...), never message text.
    error_type: Mapped[str | None] = mapped_column(Text)
    # Grounding checks that removed a value the email does not contain (#41).
    not_found_count: Mapped[int] = mapped_column(Integer, server_default="0")


AI_RESULT_STATUSES = ("ok", "invalid", "error")
# `reply`: a customer reply on a labelled request is read again (US-04: the latest email
# sets the language).
AI_TRIGGERS = ("ingest", "retry", "relabel", "reply")


class RequestAiResult(TenantRow, Base):
    """One row per AI run on a request (#38 `request_ai_results`, US-03): the model's own
    answer and what the code checks kept, with model and prompt version. Failed runs are
    kept too, so staff see why a request is not labelled."""

    __tablename__ = "request_ai_results"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_request_ai_results_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["request_messages.tenant_id", "request_messages.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", AI_RESULT_STATUSES), name="status"),
        CheckConstraint(_in("trigger", AI_TRIGGERS), name="trigger"),
        Index("ix_request_ai_results_request_id", "request_id", "created_at"),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The customer message the run read (the latest one with text).
    message_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    task: Mapped[str] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    # ai_timeout or ai_invalid when the run failed (#38 status reasons).
    reason: Mapped[str | None] = mapped_column(Text)
    error_type: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    type: Mapped[str | None] = mapped_column(Text)
    # The model's answer as returned, and the details after the code checks.
    output: Mapped[dict | None] = mapped_column(Json)
    extracted: Mapped[dict | None] = mapped_column(Json)


class LabelCorrection(TenantRow, Base):
    """A staff relabel (US-03). Append-only: the old label stays here as history, and each
    row is a candidate case for the AI test set once masked and reviewed."""

    __tablename__ = "label_corrections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_label_corrections_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "ai_result_id"],
            ["request_ai_results.tenant_id", "request_ai_results.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("trim(reason) <> ''", name="reason_not_blank"),
        Index("ix_label_corrections_request_id", "request_id"),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The AI result whose label staff corrected; empty when there was none (not labelled).
    ai_result_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    from_type: Mapped[str | None] = mapped_column(Text)
    from_source: Mapped[str | None] = mapped_column(Text)
    to_type: Mapped[str] = mapped_column(Text)
    # Staff may leave it out (0047).
    reason: Mapped[str | None] = mapped_column(Text)


DRAFT_LANGUAGES = ("vi", "en")
# `reply`: written again after a customer reply changed the details (US-06, 0015).
DRAFT_TRIGGERS = ("auto", "staff", "language_switch", "reply")
# `sent`: staff sent it (US-17), possibly edited; the sent text is on the message.
DRAFT_STATUSES = ("current", "replaced", "failed", "sent")


class ReplyDraft(TenantRow, Base):
    """An AI reply draft (US-04 #45). At most one `current` draft per request; a new draft
    (another language, or drafted again) marks the old one `replaced`, so earlier text stays
    as history. A failed call is kept as `failed` with no body; the current draft stays."""

    __tablename__ = "reply_drafts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_reply_drafts_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["request_messages.tenant_id", "request_messages.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("language", DRAFT_LANGUAGES), name="language"),
        CheckConstraint(_in("trigger", DRAFT_TRIGGERS), name="trigger"),
        CheckConstraint(_in("status", DRAFT_STATUSES), name="status"),
        CheckConstraint("status = 'failed' OR body IS NOT NULL", name="body_unless_failed"),
        Index("ix_reply_drafts_request_id", "request_id", "created_at"),
        Index(
            "uq_reply_drafts_one_current",
            "tenant_id",
            "request_id",
            unique=True,
            postgresql_where=text("status = 'current'"),
            sqlite_where=text("status = 'current'"),
        ),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The customer message the draft answers (the latest one with text).
    message_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The language of the draft: vi or en only.
    language: Mapped[str] = mapped_column(Text)
    # What labelling found (vi, en or other) when the draft was made.
    detected_language: Mapped[str | None] = mapped_column(Text)
    # `language_not_supported`: the customer wrote another language, so the draft is English.
    language_note: Mapped[str | None] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(Text)
    # A key from `replies.INSTRUCTIONS`, never free text.
    instruction: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    subject: Mapped[str | None] = mapped_column(Text)
    # The text staff see, with every value already filled in by code.
    body: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    error_type: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # US-08: the place on the waitlist the text tells the customer (code wrote it), so the
    # fixed waitlist email is not sent as well (migration 0031).
    waitlist_position: Mapped[int | None] = mapped_column(Integer)


AVAILABILITY_TRIGGERS = ("labelled", "details_updated", "staff")
AVAILABILITY_VEHICLE_TYPES = ("car", "scooter")
# `requested`: the start date in the email; `earliest`: none could be read, so the first
# date a card can be ready (Parking's `earliest_start_date`).
AVAILABILITY_START_SOURCES = ("requested", "earliest")


class RequestWaitlistEntry(TenantRow, Base):
    """A Parking waitlist entry a request joined, or found when the customer was already
    waiting (US-08; one per vehicle still without a space, DC-81). Kept after the entry
    leaves the queue: Parking's entry says whether it still waits. A plain entry id; Parking
    owns the entry."""

    __tablename__ = "request_waitlist_entries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_request_waitlist_entries_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "request_id",
            "entry_id",
            name="uq_request_waitlist_entries_tenant_id_request_id_entry_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            name="fk_request_waitlist_entries_tenant_id_requests",
            ondelete="RESTRICT",
        ),
        Index("ix_request_waitlist_entries_request_id", "request_id"),
        Index("ix_request_waitlist_entries_entry_id", "entry_id"),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    entry_id: Mapped[uuid.UUID] = mapped_column(Uuid)


class RequestAvailabilityCheck(TenantRow, Base):
    """A free-space check for a New space request (US-05 #46). Append-only: each check is a
    snapshot from Parking's `check_availability`, newest wins. Approval (US-07) checks
    again, since a space may be taken in between."""

    __tablename__ = "request_availability_checks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_request_availability_checks_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("trigger", AVAILABILITY_TRIGGERS), name="trigger"),
        CheckConstraint(_in("vehicle_type", AVAILABILITY_VEHICLE_TYPES), name="vehicle_type"),
        CheckConstraint(_in("start_date_source", AVAILABILITY_START_SOURCES), name="start_source"),
        CheckConstraint("free_count >= 0", name="free_count"),
        Index("ix_request_availability_checks_request_id", "request_id", "checked_at"),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    trigger: Mapped[str] = mapped_column(Text)
    vehicle_type: Mapped[str] = mapped_column(Text)
    start_date: Mapped[date] = mapped_column(Date)
    start_date_source: Mapped[str] = mapped_column(Text)
    free_count: Mapped[int] = mapped_column(Integer)
    # Parking's `SpaceCandidate` list (at most 10): space and zone ids, zone name, number.
    candidates: Mapped[list] = mapped_column(Json, default=list)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


OUTBOUND_KINDS = ("reply", "new")
OUTBOUND_STATUSES = ("sending", "sent", "failed", "unknown")


class OutboundMessage(TenantRow, Base):
    """One send per idempotency key (#41): a double click, a retry or a worker restart
    delivers one email. `unknown` means the provider may have sent it (the answer was
    lost); the retry looks for it in sent mail before sending again."""

    __tablename__ = "outbound_messages"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_outbound_messages_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_outbound_messages_tenant_id_idempotency_key"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "channel_account_id"],
            ["channel_accounts.tenant_id", "channel_accounts.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reply_draft_id"],
            ["reply_drafts.tenant_id", "reply_drafts.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("kind", OUTBOUND_KINDS), name="kind"),
        CheckConstraint(_in("status", OUTBOUND_STATUSES), name="status"),
        CheckConstraint("attempts >= 0", name="attempts"),
        Index("ix_outbound_messages_request_id", "request_id"),
    )

    # Empty for staff and monthly notices (`kind` new).
    request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    channel_account_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # A short error code, never message text.
    last_error: Mapped[str | None] = mapped_column(Text)
    external_message_id: Mapped[str | None] = mapped_column(Text)
    external_thread_id: Mapped[str | None] = mapped_column(Text)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The AI draft a staff reply started from (US-17); empty when written from scratch.
    reply_draft_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)


# `default` applies to every type without its own row (and to requests not labelled yet).
REMINDER_DEFAULT_TYPE = "default"


class RequestReminderSetting(TenantRow, Base):
    """When an untouched request is reminded (US-18 #59), per tenant and request type.
    Without a row the code defaults in `reminders.py` apply. Calendar minutes."""

    __tablename__ = "request_reminder_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_request_reminder_settings_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "request_type", name="uq_request_reminder_settings_tenant_id_type"
        ),
        CheckConstraint("first_after_minutes > 0", name="first_after"),
        CheckConstraint("repeat_after_minutes > 0", name="repeat_after"),
    )

    # A request type (`analysis.REQUEST_TYPES`) or `default`; checked in code.
    request_type: Mapped[str] = mapped_column(Text)
    # First reminder this long after the request started waiting on staff.
    first_after_minutes: Mapped[int] = mapped_column(Integer)
    # The second (last) reminder this long after the first; the request is then Overdue.
    repeat_after_minutes: Mapped[int] = mapped_column(Integer)


class StaffNotificationRecipient(TenantRow, Base):
    """Who gets the staff emails (US-16 #57), per tenant. Without an active row the
    parking mailbox gets them. `email` is stored lower-cased."""

    __tablename__ = "staff_notification_recipients"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_staff_notification_recipients_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "email", name="uq_staff_notification_recipients_tenant_id_email"
        ),
        CheckConstraint("email = lower(trim(email)) AND email <> ''", name="email"),
    )

    email: Mapped[str] = mapped_column(Text)
    # What the address is, for staff ("Parking desk"); optional.
    label: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


NOTIFICATION_STATUSES = ("waiting", "pending", "sent", "failed")


class StaffNotification(TenantRow, Base):
    """One staff email (US-16 #57). `waiting`: a follow-up waiting for the details to be
    read again; `pending`: written, not sent yet (retried); `sent`; `failed`: given up.
    `event_type` is checked in code (`notifications.EVENT_TYPES`)."""

    __tablename__ = "staff_notifications"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_staff_notifications_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_staff_notifications_tenant_id_idempotency_key",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "outbound_message_id"],
            ["outbound_messages.tenant_id", "outbound_messages.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", NOTIFICATION_STATUSES), name="status"),
        CheckConstraint("attempts >= 0", name="attempts"),
        CheckConstraint(
            "status = 'waiting' OR (subject IS NOT NULL AND body IS NOT NULL)", name="content"
        ),
        Index("ix_staff_notifications_tenant_id_status", "tenant_id", "status"),
        Index("ix_staff_notifications_request_id", "request_id"),
    )

    event_type: Mapped[str] = mapped_column(Text)
    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The customer message a follow-up is about.
    message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    idempotency_key: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    # English staff email; empty while `waiting`.
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    # The addresses of the last attempt.
    recipients: Mapped[list | None] = mapped_column(Json)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    outbound_message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


BLOCKED_SENDER_KINDS = ("address", "domain")


class BlockedSender(TenantRow, Base):
    """An address or a whole domain staff blocked (DC-82): its mail is stored in
    `inbound_ignored` (`blocked_sender`) at ingest and never becomes a request. `value` is
    lower case: `name@example.com` for an address, `example.com` for a domain.
    `created_by` is the staff user who blocked it."""

    __tablename__ = "blocked_senders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_blocked_senders_tenant_id_id"),
        UniqueConstraint("tenant_id", "value", name="uq_blocked_senders_tenant_id_value"),
        CheckConstraint(_in("kind", BLOCKED_SENDER_KINDS), name="kind"),
        CheckConstraint("value = lower(trim(value)) AND value <> ''", name="value"),
    )

    value: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)


class HelpQuestion(TenantRow, Base):
    """A question the help assistant sent to the AI and the guide it picked (DC-85). It is
    both the saved answer (the next staff member asking the same thing gets it without an AI
    call) and the daily count per staff user (`created_by`). The question text is not kept:
    `question_key` is a hash of the cleaned-up question and the guide ids."""

    __tablename__ = "help_questions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_help_questions_tenant_id_id"),
        Index("ix_help_questions_tenant_id_question_key", "tenant_id", "question_key"),
        Index(
            "ix_help_questions_tenant_id_created_by_created_at",
            "tenant_id",
            "created_by",
            "created_at",
        ),
    )

    question_key: Mapped[str] = mapped_column(Text)
    guide_id: Mapped[str | None] = mapped_column(Text)


# US-32 (#99): what code and the AI read from a customer's attached file.
SCAN_KINDS = ("spreadsheet", "csv", "image", "pdf")
SCAN_STATUSES = ("pending", "found", "nothing_found", "unreadable", "failed")
SCAN_DECISIONS = ("continue", "ignore")


class AttachmentScan(TenantRow, Base):
    """One attached file of a customer email, scanned for the vehicle details (US-32 #99):
    owner name, plate, start date and brand, one row per vehicle. The file itself is never
    kept; it is read from the mailbox when scanned. Code puts a `found` file's rows in the
    request's details once it has a type (`decision` `continue`, by `system`); until then
    no automatic reply goes out, so it does not ask for details the file gave."""

    __tablename__ = "attachment_scans"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_attachment_scans_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "message_id", "attachment_index", name="uq_attachment_scans_file"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["request_messages.tenant_id", "request_messages.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("kind", SCAN_KINDS), name="kind"),
        CheckConstraint(_in("status", SCAN_STATUSES), name="status"),
        CheckConstraint(f"decision IS NULL OR {_in('decision', SCAN_DECISIONS)}", name="decision"),
        Index("ix_attachment_scans_request_id", "request_id"),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    message_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The file's place in `request_messages.attachments`.
    attachment_index: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    # A short code when nothing could be read (`too_large`, `password`, `damaged`, `xls`,
    # `fetch_failed`, `ai_timeout`, ...); never file text.
    reason: Mapped[str | None] = mapped_column(Text)
    # One per vehicle: owner_name, plate, start_date, brand, vehicle_type and problems.
    rows: Mapped[list] = mapped_column(Json, default=list)
    # Which of the four fields any row has.
    fields_found: Mapped[list] = mapped_column(Json, default=list)
    # Rows past the limit, not read.
    rows_cut: Mapped[int] = mapped_column(Integer, server_default="0")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
