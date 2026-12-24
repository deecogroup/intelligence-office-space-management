import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from deeco.modules.channels.analysis import Extracted, PlateValue, RequestType
from deeco.modules.directory.schemas import PermissionResult
from deeco.modules.parking.schemas import (
    CardAction,
    ConfirmationDraft,
    MonthBasis,
    ParkedVehicle,
    RequestVehicleChange,
    SpaceCandidate,
    SpaceHoldRead,
    VehicleChangePreview,
    VehicleChangeRead,
    VehicleSummary,
    WaitlistEntryRead,
    ZoneFree,
)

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


class OutgoingReply(BaseModel):
    """A reply in the thread of one received message (#41, US-17). `to` is that message's
    sender, never anyone else; `in_reply_to` and `references` keep the provider's thread."""

    to: str
    subject: str
    body: str
    thread_id: str | None
    in_reply_to: str | None = None
    references: list[str] = Field(default_factory=list)
    idempotency_key: str


class EmailAttachment(BaseModel):
    """A file attached to an outgoing email (US-20: the monthly vehicle list as a PDF)."""

    filename: str
    content: bytes
    # MIME type, e.g. "application/pdf". Split on "/" into maintype/subtype when building.
    content_type: str = "application/octet-stream"


class OutgoingNew(BaseModel):
    """A new message: staff notices (US-16) and monthly notices (US-20)."""

    to: list[str]
    subject: str
    body: str
    idempotency_key: str
    headers: dict[str, str] = Field(default_factory=dict)
    attachments: list[EmailAttachment] = Field(default_factory=list)


class SentMessage(BaseModel):
    external_message_id: str
    external_thread_id: str | None
    sent_at: datetime
    # The id other messages use to answer this one (email: the RFC Message-ID).
    external_ref: str | None = None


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


# What the AI is still doing on a request: reading it (labelling), writing the draft, or
# reading an attached file before the draft (US-32).
AiPending = Literal["reading", "drafting", "scanning"]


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
    company_name: str | None = None
    subject: str | None
    has_text: bool
    received_at: datetime
    last_message_at: datetime
    message_count: int
    # US-03: the label, and whether the AI or staff set it.
    type: str | None = None
    type_source: str | None = None
    # US-03: the AI summary in the customer's language, and the English line for staff.
    summary: str | None = None
    summary_en: str | None = None
    # US-18: no staff action after the last reminder; "Overdue" on the queue.
    overdue: bool = False
    reminder_count: int = 0
    waiting_on_staff_since: datetime | None = None
    # The AI is still working on it (`service.ai_pending`): "AI checking" on the queue.
    ai_pending: AiPending | None = None
    # US-15: the group it is assigned to besides staff (`accounting`), and since when.
    assigned_group: str | None = None
    assigned_at: datetime | None = None


class ReplyInput(BaseModel):
    """US-17: the reply staff send. `idempotency_key` is made once per editor, so a double
    click or a retry sends one email."""

    body: str = Field(min_length=1, max_length=20000)
    outcome: Literal["waiting_for_reply", "sent"] = "waiting_for_reply"
    idempotency_key: str = Field(min_length=8, max_length=100)
    draft_id: uuid.UUID | None = None


class HandleManuallyInput(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


class RequestCount(BaseModel):
    """How many requests have this status and type; `type` none: not labelled yet."""

    status: str
    type: str | None
    # US-18: Overdue requests are counted apart, so the Overdue filter has its count too.
    overdue: bool = False
    # US-15: and so are requests assigned to a group, for the "Assigned to accounting" count.
    assigned_group: str | None = None
    count: int


class ReminderSettingRead(BaseModel):
    """When an untouched request is reminded (US-18), in minutes. `inherited`: the type
    has no times of its own and uses `default` (for `default`: the code default)."""

    request_type: str
    first_after_minutes: int
    repeat_after_minutes: int
    inherited: bool


class ReminderSettingInput(BaseModel):
    """Both empty: the type follows the default again."""

    first_after_minutes: int | None = Field(default=None, ge=1, le=7 * 24 * 60)
    repeat_after_minutes: int | None = Field(default=None, ge=1, le=7 * 24 * 60)


class StaffRecipientRead(BaseModel):
    """An address that gets the staff emails (US-16 #57)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    label: str | None
    active: bool


class StaffRecipientsRead(BaseModel):
    """The tenant's staff email list. `fallback` is the parking mailbox, which gets the
    emails while no address is active (none when the tenant has no mailbox)."""

    recipients: list[StaffRecipientRead]
    fallback: str | None


class StaffRecipientInput(BaseModel):
    email: EmailStr
    label: str | None = Field(default=None, max_length=100)
    active: bool = True

    @field_validator("label")
    @classmethod
    def _blank_label(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


class StaffRecipientsInput(BaseModel):
    """The whole list: addresses left out are removed."""

    recipients: list[StaffRecipientInput] = Field(max_length=20)


class BlockedSenderRead(BaseModel):
    """A blocked address or domain (DC-82). `value` is `name@example.com` for an address
    and `example.com` for a domain; `created_by` is the staff user who blocked it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    value: str
    kind: Literal["address", "domain"]
    note: str | None
    created_by: str
    created_at: datetime


class BlockResult(BlockedSenderRead):
    """The new entry, and the open requests from it that blocking closed."""

    closed_request_ids: list[uuid.UUID]


class UnblockResult(BaseModel):
    """DC-82: the requests blocking had closed (sender's last email in the past 30 days)
    that are back with staff, in `unknown_sender` (or continuing, when the sender is an
    active member by now)."""

    reopened_request_ids: list[uuid.UUID]


def _blank_note(value: str | None) -> str | None:
    return value.strip() or None if value is not None else None


class BlockedSenderInput(BaseModel):
    """An address (`name@example.com`) or a domain (`@example.com` or `example.com`)."""

    value: str = Field(min_length=1, max_length=254)
    note: str | None = Field(default=None, max_length=500)

    _note = field_validator("note")(_blank_note)


class BlockSenderInput(BaseModel):
    """Block an unknown sender from their request (DC-82): the address alone, or every
    address at its domain."""

    scope: Literal["address", "domain"] = "address"
    note: str | None = Field(default=None, max_length=500)

    _note = field_validator("note")(_blank_note)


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
    # US-17, sent replies: the staff member who sent it, the AI draft it started from (none
    # when written from scratch) and whether staff changed the draft before sending.
    sent_by: str | None = None
    reply_draft_id: uuid.UUID | None = None
    edited_from_draft: bool | None = None
    # The message without the earlier emails it quotes ("On ... wrote:" and `>` lines), for
    # the conversation; none when it quotes nothing.
    body_new: str | None = None


class StatusChange(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    reason: str | None
    created_by: str
    created_at: datetime


class AttachmentRowRead(BaseModel):
    """One vehicle read from an attached file (US-32 #99), checked by code. `problems`:
    `plate_format` (not a Vietnamese plate), `date_invalid` (no such date), `date_past`."""

    owner_name: str | None = None
    plate: str | None = None
    plate_normalized: str | None = None
    start_date: date | None = None
    start_date_text: str | None = None
    brand: str | None = None
    vehicle_type: str | None = None
    problems: list[str] = Field(default_factory=list)


class AttachmentScanRead(BaseModel):
    """What was read from one attached file (US-32 #99). `status`: `pending` (being read),
    `found` (rows; `decision` `continue` once code put them in the request's details),
    `nothing_found`, `unreadable` (`reason`: `too_large`,
    `password`, `damaged`, `xls`, `too_many_files`, `ai_invalid`, `ai_refused`, `no_file`)
    or `failed` (the mailbox or the AI could not be reached, `reason`)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    attachment_index: int
    name: str
    kind: str
    status: str
    reason: str | None
    rows: list[AttachmentRowRead]
    fields_found: list[str]
    rows_cut: int
    scanned_at: datetime | None
    decision: str | None
    decided_by: str | None
    decided_at: datetime | None


class RequestRead(BaseModel):
    id: uuid.UUID
    request_number: int
    status: str
    status_group: str
    status_reason: str | None
    sender_external_id: str
    member_id: uuid.UUID | None
    # The sender's role in Directory ("administrator" or "member"); None when unknown.
    member_role: str | None = None
    company_id: uuid.UUID | None
    company_name: str | None = None
    # Who a reply greets ("<sender name> - <company>", `greeting.addressee`): the staff app
    # puts it in a confirmation's "Dear Customer," so it shows what will be sent.
    greeting_name: str | None = None
    created_at: datetime
    closed_at: datetime | None
    # US-17: why staff closed it without a reply from the app.
    handled_note: str | None = None
    messages: list[MessageRead]
    history: list[StatusChange]
    # US-03 labelling: the current label and details, every AI run (newest first) and every
    # staff relabel (oldest first, so the old labels stay visible).
    type: str | None = None
    type_source: str | None = None
    language: str | None = None
    summary: str | None = None
    summary_en: str | None = None
    extracted: Extracted | None = None
    ai_results: list["AiResultRead"] = Field(default_factory=list)
    corrections: list["LabelCorrectionRead"] = Field(default_factory=list)
    # US-04: every reply draft, newest first; at most one has status `current`.
    drafts: list["ReplyDraftRead"] = Field(default_factory=list)
    # US-05: the latest free-space check (New space requests only), and what the check
    # waits for when it cannot run yet (`vehicle_type`).
    availability: "AvailabilityCheckRead | None" = None
    # The latest check for each vehicle type the request asks for, in the email's order
    # ("3 motorbikes and 2 cars" has two). `availability` is the newest of them.
    availability_checks: list["AvailabilityCheckRead"] = Field(default_factory=list)
    availability_pending: Literal["vehicle_type"] | None = None
    # US-06: the template details the type needs, in template order, and those still
    # missing (the checklist on the request, and what the question asks for).
    details_required: list[str] = Field(default_factory=list)
    details_missing: list[str] = Field(default_factory=list)
    # #38: the stall guide when processing stopped (no text, unknown sender, not labelled,
    # not authorised); `status_reason` says which of its `reasons` applies.
    stall: "StallGuide | None" = None
    # Unknown sender: the Directory member the address belongs to when that member or their
    # company is deactivated, so staff can reactivate them; empty otherwise.
    deactivated_sender: "DeactivatedSender | None" = None
    # US-07: allocations staff approved from this request (Approve allocation screen).
    allocations: list[ParkedVehicle] = Field(default_factory=list)
    # US-08: the waitlist entries the request joined (or found the customer on), one per
    # vehicle still without a space (DC-81), oldest first, each with its current place in
    # the queue; `position` is empty once the entry has left the queue.
    waitlist: list[WaitlistEntryRead] = Field(default_factory=list)
    # US-24: the spaces held for this request until the customer confirms, if any.
    hold: "RequestHoldRead | None" = None
    # US-31: the latest customer email takes the request back, or declines the spaces held
    # (the AI's reading, `service.customer_withdrew`). Only on an open request. Staff
    # confirm with "Close as withdrawn" (`POST /requests/{id}/withdraw`).
    withdrawn: bool = False
    # US-18: reminders sent in the current wait on staff; Overdue after the last one.
    overdue: bool = False
    reminder_count: int = 0
    last_reminder_at: datetime | None = None
    waiting_on_staff_since: datetime | None = None
    # The AI is still working on it (`service.ai_pending`); the page checks back meanwhile.
    ai_pending: AiPending | None = None
    # US-32: what was read from the customers' attached files, oldest email first.
    attachment_scans: list[AttachmentScanRead] = Field(default_factory=list)
    # US-15: the group it is assigned to besides staff (`accounting`), since when, and the
    # note the group wrote when it handed the request back.
    assigned_group: str | None = None
    assigned_at: datetime | None = None
    handback_note: str | None = None


class RequestHoldRead(BaseModel):
    """US-24 (#70): the spaces held for a request. `confirmed`: the customer said yes (read
    by the AI from their reply, or marked by staff), so the hold no longer ends and staff
    may approve. DC-100: a hold code confirmed itself (`answered_by` `system`) ends at
    `expires_at`, 2 working days after the reply. Times are UTC; the staff app shows them in
    Vietnam time."""

    spaces: list[SpaceHoldRead]
    expires_at: datetime
    # When the reminder goes out: to staff for a hold code confirmed (DC-100, after 1 working
    # day), to the customer for an unconfirmed one (4 working hours before the end).
    reminder_at: datetime
    # When the customer was told the card is ready; only for a hold code confirmed itself.
    card_ready_at: datetime | None = None
    confirmed: bool
    answer: Literal["confirm", "decline", "unclear"] | None = None
    # `ai`, or the staff member who marked the answer.
    answered_by: str | None = None
    answered_at: datetime | None = None


class HoldReleaseInput(BaseModel):
    """Staff release the spaces held for a request (US-24); the reason goes in the audit."""

    reason: str = Field(min_length=1, max_length=500)


class StallAction(BaseModel):
    """A button on the stall guide; it calls an existing endpoint under
    `/api/v1/requests/{id}`."""

    key: str
    label: str
    method: Literal["POST"]
    path: str
    # True when the button needs input first (for example the type and a reason).
    needs_input: bool = False
    # The `status_reason` values the button is for; empty: every reason.
    reasons: list[str] = Field(default_factory=list)


class DeactivatedSender(BaseModel):
    """The deactivated member an unknown sender's address belongs to (Directory)."""

    member_id: uuid.UUID
    full_name: str
    company_id: uuid.UUID
    company_name: str
    member_deactivated: bool
    company_deactivated: bool


class HelpGuideRef(BaseModel):
    """A guide the staff app holds: what the model picks from (DC-85)."""

    id: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=120)
    why: str = Field(default="", max_length=240)


class HelpQuestion(BaseModel):
    """A follow-up question in the "How to fix" panel (DC-85)."""

    question: str = Field(min_length=1, max_length=500)
    guide_id: str | None = Field(default=None, max_length=60)
    guides: list[HelpGuideRef] = Field(min_length=1, max_length=60)


class HelpAnswer(BaseModel):
    """The guide to show, or none; the staff app holds the steps, in both languages."""

    guide_id: str | None
    # False when the AI could not answer: the app shows a fixed line instead.
    ai_available: bool
    # True when the staff user has used today's questions: the app shows a fixed line.
    limited: bool = False


class StallGuide(BaseModel):
    status: str
    title: str
    guide: str
    # `status_reason` value to the line shown to staff.
    reasons: dict[str, str]
    actions: list[StallAction]
    # Events that resolve the stall without staff (for reference in the staff app).
    resolved_by: list[str]


class AiResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    trigger: str
    status: str
    reason: str | None
    error_type: str | None
    model: str | None
    prompt_version: str
    type: str | None
    created_at: datetime


class LabelCorrectionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    from_type: str | None
    from_source: str | None
    to_type: str
    reason: str
    created_by: str
    created_at: datetime


class RelabelInput(BaseModel):
    type: RequestType
    reason: str = Field(max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Give a reason for the new label.")
        return value


class ReplyDraftRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    language: str
    detected_language: str | None
    language_note: str | None
    trigger: str
    instruction: str
    status: str
    subject: str | None
    body: str | None
    reason: str | None
    error_type: str | None
    model: str | None
    prompt_version: str
    created_by: str
    created_at: datetime
    replaced_at: datetime | None


class DraftLanguageInput(BaseModel):
    language: Literal["vi", "en"]


class AvailabilityCheckRead(BaseModel):
    """A snapshot from Parking's `check_availability`; approval (US-07) checks again."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    trigger: Literal["labelled", "details_updated", "staff"]
    vehicle_type: Literal["car", "scooter"]
    start_date: date
    # `earliest`: no start date could be read, so the first date a card can be ready.
    start_date_source: Literal["requested", "earliest"]
    free_count: int
    candidates: list[SpaceCandidate]
    checked_at: datetime
    created_by: str
    # How many vehicles of this type the request asks for (several in one email), from the
    # request's details; None on a check read on its own.
    requested_count: int | None = None
    # The company's lease for this type, worked out when the request is read (not stored):
    # how many spaces it allows and the most the company holds from the start date. None:
    # no limit set.
    space_limit: int | None = None
    space_used: int | None = None


# US-07: approve an allocation from a New space request


class NewVehicleSuggestion(BaseModel):
    """The vehicle to create in Directory when the new plate is not there yet, for the
    owner the request names (`approval.owner_of`). Staff create it (with `plate_confirmed`
    for an unverified plate). No `member_id`: the owner is not known yet (the `owner` check
    says why), and approving is blocked."""

    member_id: uuid.UUID | None
    owner_name: str | None = None
    owner_email: str | None = None
    plate: str
    plate_verified: bool
    brand_model: str | None
    vehicle_type: Literal["car", "scooter"] | None


class RegisteredPlate(BaseModel):
    """Who the email's plate is registered to in Directory, shown so staff can compare it
    with the email (another company, or another brand and model)."""

    plate: str
    vehicle_type: Literal["car", "scooter"]
    brand_model: str | None
    member_name: str
    company_name: str
    # True when it is a vehicle of the requesting company.
    same_company: bool


class ApprovalVehicle(BaseModel):
    """A vehicle of the requesting company, from Directory."""

    id: uuid.UUID
    plate: str
    vehicle_type: Literal["car", "scooter"]
    brand_model: str | None
    member_name: str
    # The owner in Directory (None on the screen of an approved vehicle).
    member_id: uuid.UUID | None = None
    # Already holds a space today or from a later start: cannot get a second one.
    has_space: bool


class ApprovalCheck(BaseModel):
    """One line of "Checks before approving". `block` turns Approve off; `confirm` needs
    staff to confirm before approving (a start date too soon)."""

    key: str
    level: Literal["ok", "block", "confirm", "note"]
    text: str


class ApprovalReply(BaseModel):
    """The confirmation, built by code from the choices on the screen (no AI wording)."""

    language: Literal["vi", "en"]
    to: str
    subject: str
    body: str


class ApprovalDraft(BaseModel):
    """The request's current AI draft (US-04), offered in the reply box beside the
    confirmation. Its values were filled in by code when it was drafted."""

    id: uuid.UUID
    language: Literal["vi", "en"]
    subject: str | None
    body: str


class EmailVehicle(BaseModel):
    """One vehicle of a request for several (`Extracted.vehicles`), as the approval screen
    lists them: staff approve them one at a time."""

    index: int
    vehicle_type: Literal["car", "scooter"] | None
    vehicle_owner: str | None
    owner_email: str | None = None
    owner_is_sender: bool = False
    vehicle_model: str | None
    plate_text: str | None
    # Approved already: an allocation from this request holds this plate.
    approved: bool
    # The same plate is written for another vehicle of the email.
    duplicate_plate: bool = False


class ApprovalProposal(BaseModel):
    """What the Approve allocation screen shows. Computed by code at the time of the call:
    spaces and cards are checked again on approval."""

    request_id: uuid.UUID
    request_number: int
    status: str
    company_id: uuid.UUID | None
    company_name: str | None
    sender: str
    asked_at: datetime
    plate_text: str | None
    vehicle_type: Literal["car", "scooter"] | None
    vehicle: ApprovalVehicle | None
    # The company's vehicles, for picking another one (the plate may be typed differently).
    vehicles: list[ApprovalVehicle]
    # The plate is in no company's vehicles yet: approving adds it for the sender, from
    # what the email says (staff may change the type and the brand and model).
    vehicle_to_create: NewVehicleSuggestion | None = None
    # The plate in the email is already in Directory: whose it is.
    plate_registered: RegisteredPlate | None = None
    # Whose the vehicle is (DC-41): Directory's owner of the vehicle picked, or the owner the
    # request names for a new vehicle. None while the owner is not known (`owner` check).
    owner_name: str | None = None
    owner_email: str | None = None
    start_date: date
    # `requested`: read from the email; `earliest`: none could be read; `staff`: changed here.
    start_date_source: Literal["requested", "earliest", "staff"]
    earliest_start_date: date
    first_month: MonthBasis
    free_count: int
    # DC-98: staff pick a zone (None: any zone), never a space. `zones` lists the zones of
    # the vehicle's type with their free count; `space` is the space code took there (held
    # for this request or its waitlist entry first, else the first free one), which the
    # reply names and the approve call sends back as `space_id`.
    zones: list[ZoneFree] = Field(default_factory=list)
    zone_id: uuid.UUID | None = None
    space: SpaceCandidate | None = None
    space_id: uuid.UUID | None
    cards_in_stock: int
    card_code: str | None
    # `stock`: the next card in stock; `staff`: typed by staff (taken from stock or added).
    card_source: Literal["stock", "staff"] | None
    checks: list[ApprovalCheck]
    reply: ApprovalReply | None
    ai_draft: ApprovalDraft | None = None
    approved: list[ParkedVehicle]
    # A request for several vehicles: each of them, and the one this screen is for. Empty
    # and None for one vehicle.
    email_vehicles: list[EmailVehicle] = Field(default_factory=list)
    vehicle_index: int | None = None


class ApprovalAllLineChoice(BaseModel):
    """Staff's choices for one vehicle on the approve-all screen (DC-41)."""

    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0)
    vehicle_id: uuid.UUID | None = None
    new_vehicle_type: Literal["car", "scooter"] | None = None
    # DC-98: the zone picked for this vehicle; None for any zone.
    zone_id: uuid.UUID | None = None
    card_code: str | None = Field(default=None, max_length=40)


class ApprovalAllChoices(BaseModel):
    """The approve-all screen's choices so far; it reads only."""

    model_config = ConfigDict(extra="forbid")

    start_date: date | None = None
    lines: list[ApprovalAllLineChoice] = Field(default_factory=list, max_length=20)
    # Vehicles staff took off: the email named no plate for them (`ApprovalLine.removable`).
    removed: list[int] = Field(default_factory=list, max_length=20)
    # Vehicles staff leave for later (`ApprovalLine.can_wait`): not approved now, and the
    # request stays open for them.
    later: list[int] = Field(default_factory=list, max_length=20)


class ApprovalLine(BaseModel):
    """One vehicle of the approve-all screen: what the email says, and its proposal
    (vehicle, space, card, checks), worked out like the one-vehicle screen. `approved` on
    the proposal is set when this vehicle is approved already."""

    index: int
    vehicle_owner: str | None
    owner_email: str | None = None
    vehicle_model: str | None
    plate_text: str | None
    duplicate_plate: bool
    already_approved: ParkedVehicle | None
    proposal: ApprovalProposal
    # The email gave no plate for it (the customer named more vehicles than they
    # described), so staff may take it off this approval.
    removable: bool = False
    # No space it could take now (no vehicle type yet, or every free space of its type is
    # on another line), so staff may leave it for later and approve the others.
    can_wait: bool = False


class ApprovalAll(BaseModel):
    """Approve every vehicle of a request at once (DC-41): one start date, a space and a
    card per vehicle, and one confirmation listing them all."""

    request_id: uuid.UUID
    request_number: int
    status: str
    company_name: str | None
    sender: str
    asked_at: datetime
    start_date: date
    start_date_source: Literal["requested", "earliest", "staff"]
    earliest_start_date: date
    first_month: MonthBasis
    cards_in_stock: int
    lines: list[ApprovalLine]
    # Checks for the whole approval (sender, lease for all the vehicles, start date).
    checks: list[ApprovalCheck]
    reply: ApprovalReply | None
    ai_draft: ApprovalDraft | None = None
    approved: list[ParkedVehicle]
    # The vehicles staff took off, as the email gives them (no plate).
    removed: list[EmailVehicle] = Field(default_factory=list)
    # The vehicles staff left for later: not on this approval, still waiting for a space.
    later: list[EmailVehicle] = Field(default_factory=list)


class ApproveAllLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0)
    vehicle_id: uuid.UUID | None = None
    new_vehicle: "NewVehicleInput | None" = None
    space_id: uuid.UUID
    card_code: str = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def _one_vehicle(self) -> "ApproveAllLine":
        if (self.vehicle_id is None) == (self.new_vehicle is None):
            raise ValueError("Give either vehicle_id or new_vehicle.")
        return self


class ApproveAllInput(BaseModel):
    """Approve the vehicles together. DC-41 (one reply): nothing is sent to the customer, so
    `reply_body`, `idempotency_key` and `draft_id` are accepted and not used. Lines already
    approved are kept as they are (a retry)."""

    model_config = ConfigDict(extra="forbid")

    start_date: date
    lines: list[ApproveAllLine] = Field(min_length=1, max_length=20)
    # Vehicles staff took off (no plate in the email): not approved, and not waiting.
    removed: list[int] = Field(default_factory=list, max_length=20)
    confirm_short_notice: bool = False
    reply_body: str | None = Field(default=None, max_length=20000)
    idempotency_key: str | None = Field(default=None, max_length=100)
    draft_id: uuid.UUID | None = None


class ApprovalAllResult(BaseModel):
    """DC-41: `sent` is always false (approving sends no email)."""

    request: RequestRead
    allocations: list[ParkedVehicle]
    sent: bool = False
    send_error: str | None = None


class NewVehicleInput(BaseModel):
    """The vehicle to add to Directory on approval, for the owner the request names.
    `plate_confirmed`: staff checked a plate that does not match the Vietnamese format."""

    model_config = ConfigDict(extra="forbid")

    plate: str = Field(min_length=1, max_length=40)
    vehicle_type: Literal["car", "scooter"]
    brand_model: str | None = Field(default=None, max_length=200)
    plate_confirmed: bool = False


class ApproveInput(BaseModel):
    """Approve the allocation. DC-41 (one reply): nothing is sent to the customer, so
    `reply_body`, `idempotency_key` and `draft_id` are accepted and not used."""

    model_config = ConfigDict(extra="forbid")

    # One of the two: a vehicle already in Directory, or the new one to add.
    vehicle_id: uuid.UUID | None = None
    new_vehicle: NewVehicleInput | None = None
    space_id: uuid.UUID
    start_date: date
    card_code: str = Field(min_length=1, max_length=40)
    confirm_short_notice: bool = False
    reply_body: str | None = Field(default=None, max_length=20000)
    idempotency_key: str | None = Field(default=None, max_length=100)
    draft_id: uuid.UUID | None = None
    # Which vehicle of a request for several (`EmailVehicle.index`); None for one vehicle.
    vehicle_index: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_vehicle(self) -> "ApproveInput":
        if (self.vehicle_id is None) == (self.new_vehicle is None):
            raise ValueError("Give either vehicle_id or new_vehicle.")
        return self


class ApprovalResult(BaseModel):
    """The saved allocation. DC-41: `sent` is always false (approving sends no email)."""

    request: RequestRead
    allocation: ParkedVehicle
    sent: bool = False
    send_error: str | None = None


# Change vehicle (US-10)


class VehicleChangeApproveInput(BaseModel):
    """#94: approve a vehicle change from its request. DC-41 (one reply): nothing is sent
    to the customer, so `reply_body`, `idempotency_key` and `outcome` are accepted and not
    used. Approving again changes nothing twice."""

    model_config = ConfigDict(extra="forbid")

    allocation_id: uuid.UUID
    new_vehicle_id: uuid.UUID
    effective_date: date
    card_action: CardAction = "keep"
    new_card_id: uuid.UUID | None = None
    confirm_past_date: bool = False
    confirm_unverified_plate: bool = False
    reply_body: str | None = Field(default=None, max_length=20000)
    idempotency_key: str | None = Field(default=None, max_length=100)
    outcome: Literal["sent", "waiting_for_reply"] = "sent"


class VehicleChangeApproval(BaseModel):
    """The saved change. DC-41: `sent` is always false (approving sends no email)."""

    request: RequestRead
    change: VehicleChangeRead
    sent: bool = False
    send_error: str | None = None


ProposalStepCode = Literal[
    "unknown_sender",
    "plate_missing",
    "plate_unverified",
    "create_vehicle",
    "not_authorised",
    "no_allocation",
    "choose_allocation",
    "effective_date_missing",
    "effective_date_ambiguous",
    "effective_date_suggested",
    "blocked",
    "confirm",
    # DC-84: the "new" plate is the vehicle on the space now (just approved, or misread).
    "same_vehicle",
    # #85: the email names an owner who is not an active member of the sender's company.
    "owner_unknown",
]


class ProposalStep(BaseModel):
    """Something staff do or check before approving, in the order they come."""

    code: ProposalStepCode
    message: str


class OfferEmailPreview(BaseModel):
    """#72: the "space held for you" email a waitlist offer would send now. Fixed text,
    built in code; nothing is saved or sent."""

    to: str
    language: Literal["vi", "en"]
    body: str
    # The last day to confirm: today plus the tenant's offer hold days.
    hold_until: date


RefusalReason = Literal["not_in_company", "not_allowed", "not_holders_vehicle", "other_type"]


class VehicleChangeRefusal(BaseModel):
    """#95: the change cannot be done, and the reply that tells the customer why. Written by
    code (`vehicle_refusal.py`), the customer's language first; it never names another
    member or company. Staff check it and send it with the usual staff reply."""

    reason: RefusalReason
    drafts: list[ConfirmationDraft]


class VehicleChangeQuestion(BaseModel):
    """#97: the change needs an answer from the customer first, and the reply that asks it.
    `same_vehicle`: the "new" plate is already the vehicle on the space, so the reply asks
    for the new vehicle's plate. Written by code like a refusal; staff send it and the
    request waits for the customer's answer."""

    reason: Literal["same_vehicle"]
    drafts: list[ConfirmationDraft]


class VehicleChangeProposal(BaseModel):
    """What the AI's reading of a Change vehicle email proposes (US-10). Built by code from
    the request's checked details, Directory and Parking; it never changes data. Staff
    approve it with `POST /parking/allocations/{allocation_id}/vehicle-change`."""

    request_id: uuid.UUID
    # The new plate as the email gives it, checked by Directory's format check.
    plate: PlateValue | None
    brand_model: str | None
    # The effective date (the email's start date), only when code read it without doubt.
    effective_date: date | None
    effective_date_text: str | None
    effective_date_candidates: list[date]
    new_vehicle: VehicleSummary | None
    vehicle_to_create: NewVehicleSuggestion | None
    permission: PermissionResult | None
    # The holder's current and future spaces; staff choose when there are several.
    allocations: list[ParkedVehicle]
    allocation_id: uuid.UUID | None
    # Parking's review for the chosen space and date: card, stock, why it is refused.
    review: VehicleChangePreview | None
    # What is left before approving; empty when staff can approve as proposed.
    steps: list[ProposalStep]
    ready: bool
    # DC-88: the changes staff already approved from this request, as Parking saved them.
    # A change made in the admin portal is never listed here.
    done_changes: list[RequestVehicleChange] = []
    # #95: set when code refuses the change (another company's plate, a member asking for a
    # vehicle not theirs, another person's vehicle, another type), with the reply to send.
    refusal: VehicleChangeRefusal | None = None
    # #97: set when the customer must answer first (the plate is the one on the space now),
    # with the reply that asks; never with a refusal or after this request's change.
    question: VehicleChangeQuestion | None = None


# Defined above NewVehicleInput, which it refers to.
ApproveAllLine.model_rebuild()
