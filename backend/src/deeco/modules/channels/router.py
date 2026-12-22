import json
import uuid
from collections.abc import Callable
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response

from deeco.core.config import Settings
from deeco.core.database import SessionDep
from deeco.core.tenancy import TenantIdDep
from deeco.modules.channels import (
    approval,
    approval_all,
    availability,
    blocked_senders,
    drafting,
    help_assistant,
    holds,
    labelling,
    notifications,
    offers,
    reminders,
    replying,
    resume,
    service,
    stall_guide,
    vehicle_change,
    withdrawal,
)
from deeco.modules.channels.adapters import ChannelAdapter, gmail_http
from deeco.modules.channels.analysis import REQUEST_TYPES
from deeco.modules.channels.models import ASSIGNED_GROUPS
from deeco.modules.channels.schemas import (
    ApprovalAll,
    ApprovalAllChoices,
    ApprovalAllResult,
    ApprovalProposal,
    ApprovalResult,
    ApproveAllInput,
    ApproveInput,
    BlockedSenderInput,
    BlockedSenderRead,
    BlockResult,
    BlockSenderInput,
    ChannelAccountRead,
    DraftLanguageInput,
    HandleManuallyInput,
    HelpAnswer,
    HelpQuestion,
    HoldReleaseInput,
    OfferEmailPreview,
    RelabelInput,
    ReminderSettingInput,
    ReminderSettingRead,
    ReplyInput,
    RequestCount,
    RequestListItem,
    RequestRead,
    StaffRecipientsInput,
    StaffRecipientsRead,
    StallGuide,
    UnblockResult,
    VehicleChangeApproval,
    VehicleChangeApproveInput,
    VehicleChangeProposal,
)
from deeco.modules.channels.statuses import STATUSES
from deeco.modules.parking.schemas import CardAction, ConfirmationDraft, VehicleType
from deeco.modules.platform.auth import StaffUserDep

router = APIRouter(prefix="/requests", tags=["requests"])

StatusGroup = Literal["needs_staff", "waiting_on_customer", "closed"]
Status = Literal[STATUSES]  # type: ignore[valid-type]
# A request type, or "none" for a request the AI has not labelled yet.
TypeFilter = Literal[(*REQUEST_TYPES, service.NO_TYPE)]  # type: ignore[valid-type]
Search = Annotated[str | None, Query(max_length=100)]
# A group a request is assigned to (US-15), or "none" for requests with staff alone.
AssignedFilter = Literal[(*ASSIGNED_GROUPS, service.NOT_ASSIGNED)]  # type: ignore[valid-type]


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _mailboxes(request: Request) -> Callable[[ChannelAccountRead], ChannelAdapter | None]:
    """How the API reaches a request's mailbox to send (US-17): the signed-in Gmail client
    for the configured mailbox, none for any other. Tests set `app.state.mailboxes`."""
    override = getattr(request.app.state, "mailboxes", None)
    if override is not None:
        return override
    settings = _settings(request)
    if not gmail_http.gmail_configured(settings):
        return lambda account: None
    return gmail_http.adapter_for(settings)


@router.get("")
def list_requests(
    tenant_id: TenantIdDep,
    session: SessionDep,
    group: StatusGroup | None = None,
    status: Annotated[list[Status] | None, Query()] = None,
    type: Annotated[list[TypeFilter] | None, Query()] = None,
    q: Search = None,
    overdue: bool | None = None,
    assigned: AssignedFilter | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[RequestListItem]:
    """Repeat `status` and `type` to pick several (`type=none`: not labelled yet). `q`
    searches the request number, the sender and the company name. `overdue=true`: only
    requests flagged Overdue (US-18). `assigned=accounting`: only requests assigned to
    accounting; `assigned=none`: only requests with staff alone (US-15)."""
    return service.list_requests(
        session,
        tenant_id,
        group=group,
        status=status,
        types=type,
        search=q,
        overdue=overdue,
        assigned=assigned,
        offset=offset,
        limit=limit,
    )


# Before "/{request_id}", which would otherwise take this path.
@router.get("/counts")
def count_requests(
    tenant_id: TenantIdDep, session: SessionDep, q: Search = None
) -> list[RequestCount]:
    """Requests per status and type, for the queue's filter buttons."""
    return service.count_requests(session, tenant_id, search=q)


# Before "/{request_id}", which would otherwise take this path.
@router.post("/help-question")
def ask_help(
    data: HelpQuestion,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> HelpAnswer:
    """The "How to fix" panel's follow-up question (DC-85). Text only; changes nothing."""
    return help_assistant.ask(
        session,
        tenant_id,
        actor=str(user.id),
        question=data.question,
        guide_id=data.guide_id,
        guides=data.guides,
        settings=_settings(request),
    )


# Before "/{request_id}", which would otherwise take this path.
@router.get(
    "/label-corrections/export",
    response_class=Response,
    responses={200: {"content": {"application/x-ndjson": {}}}},
)
def export_label_corrections(
    tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> Response:
    """Staff relabels as candidate AI test set cases (JSON Lines). Mask before committing."""
    cases = labelling.export_label_corrections(session, tenant_id)
    body = "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases)
    return Response(
        content=body,
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="label-corrections.jsonl"'},
    )


# Before "/{request_id}", which would otherwise take this path.
# Before "/{request_id}", which would otherwise take these paths.
@router.get("/reminder-settings")
def list_reminder_settings(
    tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> list[ReminderSettingRead]:
    """US-18: when an untouched request is reminded, for `default` and every type."""
    return reminders.list_settings(session, tenant_id)


@router.put("/reminder-settings/{request_type}")
def set_reminder_setting(
    request_type: Literal[("default", *REQUEST_TYPES)],  # type: ignore[valid-type]
    data: ReminderSettingInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> list[ReminderSettingRead]:
    """Set the times for a type or `default`; both empty: follow the default again."""
    return reminders.set_setting(
        session,
        tenant_id,
        request_type,
        first_after_minutes=data.first_after_minutes,
        repeat_after_minutes=data.repeat_after_minutes,
        actor=user.id,
    )


@router.get("/staff-recipients")
def list_staff_recipients(
    request: Request, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> StaffRecipientsRead:
    """US-16: who gets the staff emails; `fallback` gets them while none is active."""
    return notifications.list_recipients(session, tenant_id, _mailboxes(request))


@router.put("/staff-recipients")
def set_staff_recipients(
    request: Request,
    data: StaffRecipientsInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> StaffRecipientsRead:
    """Replace the list; the next staff email uses it."""
    return notifications.set_recipients(
        session, tenant_id, data.recipients, actor=user.id, adapter_for=_mailboxes(request)
    )


@router.get("/blocked-senders")
def list_blocked_senders(
    tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> list[BlockedSenderRead]:
    """DC-82: addresses and domains whose mail is ignored at ingest, newest first."""
    return blocked_senders.list_blocked(session, tenant_id)


@router.get("/blocked-senders/match")
def match_blocked_sender(
    email: Annotated[str, Query(min_length=3, max_length=254)],
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> BlockedSenderRead | None:
    """The block that covers this address (itself or its domain), none when not blocked.
    The staff app warns before adding a member whose email is blocked."""
    return blocked_senders.find_block(session, tenant_id, email)


@router.post("/blocked-senders", status_code=201)
def block_sender(
    data: BlockedSenderInput, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> BlockResult:
    """Block an address (`name@example.com`) or a domain (`@example.com`), closing the open
    requests from it."""
    return blocked_senders.block(session, tenant_id, data.value, note=data.note, actor=user.id)


@router.delete("/blocked-senders/{blocked_id}")
def unblock_sender(
    blocked_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> UnblockResult:
    """Unblock: new mail from it becomes requests again, and the requests blocking closed
    for it (sender's last email in the past 30 days) are back in Unknown sender. Ignored
    mail stays ignored."""
    return blocked_senders.unblock(session, tenant_id, blocked_id, actor=user.id)


@router.get("/stall-guide")
def get_stall_guide() -> list[StallGuide]:
    """Every stall status with its guide, buttons and the events that resolve it (#38)."""
    return list(stall_guide.STALLS.values())


@router.get("/{request_id}")
def get_request(request_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> RequestRead:
    return service.get_request(session, tenant_id, request_id)


@router.post("/{request_id}/match-sender")
def match_sender(
    request_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> RequestRead:
    """Check an unknown sender again, after staff linked the address to a member."""
    return service.match_sender(session, tenant_id, request_id, actor=user.id)


@router.post("/{request_id}/block-sender")
def block_request_sender(
    request_id: uuid.UUID,
    data: BlockSenderInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RequestRead:
    """Unknown sender (DC-82): block the address or its domain and close the request."""
    return blocked_senders.block_request_sender(
        session, tenant_id, request_id, scope=data.scope, note=data.note, actor=user.id
    )


@router.post("/{request_id}/relabel")
def relabel_request(
    request_id: uuid.UUID,
    data: RelabelInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> RequestRead:
    return labelling.relabel_request(
        session,
        tenant_id,
        request_id,
        to_type=data.type,
        reason=data.reason,
        actor=user.id,
        settings=_settings(request),
    )


@router.post("/{request_id}/retry-label")
def retry_label(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> RequestRead:
    return labelling.retry_labelling(
        session, tenant_id, request_id, actor=user.id, settings=_settings(request)
    )


@router.post("/{request_id}/draft")
def redraft(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> RequestRead:
    """Draft the reply again (US-04), in the language of the latest customer email. The
    earlier draft stays in the history."""
    return drafting.redraft(
        session, tenant_id, request_id, actor=user.id, settings=_settings(request)
    )


@router.post("/{request_id}/draft/language")
def switch_draft_language(
    request_id: uuid.UUID,
    data: DraftLanguageInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> RequestRead:
    """Write the draft again in the other language (US-04). The earlier text stays in the
    history."""
    return drafting.switch_language(
        session,
        tenant_id,
        request_id,
        language=data.language,
        actor=user.id,
        settings=_settings(request),
    )


@router.post("/{request_id}/details-requested")
def mark_details_requested(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RequestRead:
    """Staff sent the question for missing details (US-06): the request shows Needs info
    until the customer replies. Sending (US-17) will call the same service."""
    return drafting.mark_details_requested(session, tenant_id, request_id, actor=user.id)


@router.post("/{request_id}/availability")
def check_availability(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RequestRead:
    """Check again for a free space (US-05). The stored result is a snapshot: a space may
    have been taken since the last check."""
    return availability.check_again(session, tenant_id, request_id, actor=user.id)


@router.post("/{request_id}/hold/confirm")
def confirm_hold(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RequestRead:
    """The customer confirmed the spaces held for them another way (US-24): the hold no
    longer ends and approval is unblocked."""
    return holds.confirm(session, tenant_id, request_id, actor=user.id)


@router.post("/{request_id}/hold/release")
def release_hold(
    request_id: uuid.UUID,
    data: HoldReleaseInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RequestRead:
    """Release the spaces held for the request (US-24); the reason is kept in the audit."""
    return holds.release(session, tenant_id, request_id, reason=data.reason, actor=user.id)


@router.get("/{request_id}/offer-email")
def preview_offer_email(
    request_id: uuid.UUID, vehicle_type: VehicleType, tenant_id: TenantIdDep, session: SessionDep
) -> OfferEmailPreview:
    """The "space held for you" email a waitlist offer would send this customer now (#72).
    Saves and sends nothing; staff offer with `POST /parking/waitlist/offer`."""
    return offers.preview_offered(session, tenant_id, request_id, vehicle_type)


@router.get("/{request_id}/vehicle-change")
def propose_vehicle_change(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    allocation_id: uuid.UUID | None = None,
    card_action: CardAction = "keep",
) -> VehicleChangeProposal:
    """The vehicle change a Change vehicle email proposes (US-10): the new plate found in
    Directory, the customer's space, the card and what is left for staff. Saves nothing;
    staff approve with `POST /requests/{request_id}/vehicle-change/approve`."""
    return vehicle_change.propose(
        session, tenant_id, request_id, allocation_id=allocation_id, card_action=card_action
    )


@router.post("/{request_id}/vehicle-change/approve")
def approve_vehicle_change(
    request_id: uuid.UUID,
    data: VehicleChangeApproveInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> VehicleChangeApproval:
    """Approve the vehicle change and send the confirmation (#94), as New space does. The
    change is saved before the reply is sent; a failed send keeps it and says so (`sent`
    false), and the same call again only sends. A past date or an unverified plate needs
    its `confirm_*` flag (422 `confirmation_required`)."""
    return vehicle_change.approve_and_send(
        session,
        tenant_id,
        request_id,
        data,
        actor=user.id,
        adapter_for=_mailboxes(request),
    )


@router.post("/{request_id}/resume")
def resume_request(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> RequestRead:
    """Continue a stalled request from the step that stopped it (#38). Nothing changes when
    the request is not stalled or the stall is not resolved yet."""
    return resume.resume_request(
        session, tenant_id, request_id, actor=user.id, settings=_settings(request)
    )


@router.post("/{request_id}/reply")
def send_reply(
    request_id: uuid.UUID,
    data: ReplyInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> RequestRead:
    """Send staff's reply (US-17): the AI draft as edited, or text written from scratch, to
    the customer who wrote, in the same thread. The same `idempotency_key` sends once."""
    return replying.send_staff_reply(
        session,
        tenant_id,
        request_id,
        body=data.body,
        outcome=data.outcome,
        idempotency_key=data.idempotency_key,
        actor=user.id,
        adapter_for=_mailboxes(request),
        draft_id=data.draft_id,
    )


@router.post("/{request_id}/close-approved")
def close_approved(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RequestRead:
    """DC-41 (one reply): staff saved the change on the review page (Adjust space, Cancel
    space, Change vehicle through Parking); the request closes and nothing is sent."""
    return replying.close_approved(session, tenant_id, request_id, done=True, actor=user.id)


@router.post("/{request_id}/handle-manually")
def handle_manually(
    request_id: uuid.UUID,
    data: HandleManuallyInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RequestRead:
    """Close a request dealt with outside the app (US-17); the note is required."""
    return replying.handle_manually(session, tenant_id, request_id, note=data.note, actor=user.id)


@router.get("/{request_id}/withdraw")
def preview_withdrawn(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> ConfirmationDraft:
    """The closing email (US-31) as it will be sent, for staff to read before closing."""
    return withdrawal.preview_withdrawn(session, tenant_id, request_id)


@router.post("/{request_id}/withdraw")
def close_withdrawn(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> RequestRead:
    """The customer no longer wants the request (US-31): send the closing email (thank you,
    write to the mailbox to ask again), release held spaces, leave the waitlist, close."""
    return withdrawal.close_withdrawn(
        session, tenant_id, request_id, actor=user.id, adapter_for=_mailboxes(request)
    )


@router.get("/{request_id}/approval")
def get_approval(
    request_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    vehicle_id: uuid.UUID | None = None,
    zone_id: uuid.UUID | None = None,
    start_date: date | None = None,
    card_code: Annotated[str | None, Query(max_length=40)] = None,
    new_vehicle_type: VehicleType | None = None,
    vehicle_index: Annotated[int | None, Query(ge=0)] = None,
) -> ApprovalProposal:
    """The Approve allocation screen for a New space request (US-07): the proposed vehicle,
    start date, free space, card and confirmation, worked out by code. The query values are
    staff's choices on the screen; the confirmation follows them. `zone_id`: the zone to take
    the space in (DC-98; none for any zone). `vehicle_index`: which vehicle of a request for
    several."""
    return approval.proposal(
        session,
        tenant_id,
        request_id,
        vehicle_id=vehicle_id,
        zone_id=zone_id,
        start_date=start_date,
        card_code=card_code,
        new_vehicle_type=new_vehicle_type,
        vehicle_index=vehicle_index,
    )


@router.post("/{request_id}/approval-all")
def get_approval_all(
    request_id: uuid.UUID,
    data: ApprovalAllChoices,
    tenant_id: TenantIdDep,
    session: SessionDep,
) -> ApprovalAll:
    """The approve-all screen for a request for several vehicles (DC-41): a line per
    vehicle and one confirmation. Reads only; POST carries staff's choices per line."""
    return approval_all.proposal_all(session, tenant_id, request_id, data)


@router.post("/{request_id}/approve-all")
def approve_all(
    request_id: uuid.UUID,
    data: ApproveAllInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> ApprovalAllResult:
    """Approve every line together (all or none) and send one confirmation (DC-41)."""
    return approval_all.approve_all(
        session,
        tenant_id,
        request_id,
        data,
        actor=user.id,
        actor_name=user.full_name,
        adapter_for=_mailboxes(request),
    )


@router.post("/{request_id}/approve")
def approve_allocation(
    request_id: uuid.UUID,
    data: ApproveInput,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    request: Request,
) -> ApprovalResult:
    """Approve the allocation and send the confirmation (US-07). The allocation is saved
    with its start date and card before the reply is sent; a failed send keeps it and says
    so (`sent` false). Refused with 409 and the next free space when the space was taken
    meanwhile; a start date earlier than tomorrow needs `confirm_short_notice`."""
    return approval.approve(
        session,
        tenant_id,
        request_id,
        data,
        actor=user.id,
        actor_name=user.full_name,
        adapter_for=_mailboxes(request),
    )
