"""The stall guide (#38): what staff see when a request stops before the AI can help.

Processing stops at the first problem: no text, unknown sender, not labelled, not
authorised. Each stall has a guide for staff, buttons that call existing endpoints, and the
events that resolve it by themselves. It is a fixed registry in code, not a table and not
AI text. `resume.resume_request` continues a stalled request from the step that stopped it.

Staff-facing text only; customer-facing text lives in `templates.py` in both languages.
"""

from deeco.modules.channels import statuses
from deeco.modules.channels.schemas import StallAction, StallGuide

# Buttons. `path` is relative to `/api/v1/requests/{id}`; the staff app fills in the id.
# The staff app opens the Add member form with the sender's name and email, saves the
# member in Directory, then calls the endpoint so the request continues at once.
_ADD_MEMBER = StallAction(
    key="add_member",
    label="Add as member",
    method="POST",
    path="/match-sender",
    needs_input=True,
    reasons=[statuses.REASON_NO_MEMBER_MATCH],
)
# The address is a deactivated member's: the staff app reactivates the member in Directory
# (after staff confirm), then calls the endpoint. Not offered when the company is
# deactivated; reactivating a company is a Directory decision.
_REACTIVATE_MEMBER = StallAction(
    key="reactivate_member",
    label="Reactivate member",
    method="POST",
    path="/match-sender",
    needs_input=True,
    reasons=[statuses.REASON_MEMBER_DEACTIVATED],
)
# Not a customer (spam, vendors, newsletters): the staff app asks to confirm, with the
# address, the choice of the whole domain and an optional note, then calls the endpoint;
# the request closes and later mail from the sender is ignored at ingest (DC-82).
_BLOCK_SENDER = StallAction(
    key="block_sender",
    label="Block sender",
    method="POST",
    path="/block-sender",
    needs_input=True,
)
_RETRY_LABEL = StallAction(
    key="retry_label",
    label="Ask the AI again",
    method="POST",
    path="/retry-label",
)
_SET_TYPE = StallAction(
    key="relabel",
    label="Set the type yourself",
    method="POST",
    path="/relabel",
    needs_input=True,
)
_RESUME = StallAction(key="resume", label="Continue", method="POST", path="/resume")

STALLS: dict[str, StallGuide] = {
    statuses.NO_TEXT: StallGuide(
        status=statuses.NO_TEXT,
        title="No text",
        guide=(
            "The email has no text the AI can read, for example only attachments. Open the "
            "email and reply yourself, or wait: a reply with text continues the request."
        ),
        reasons={statuses.REASON_EMPTY_BODY: "The email body is empty."},
        actions=[_RESUME],
        resolved_by=["customer_reply_with_text"],
    ),
    statuses.UNKNOWN_SENDER: StallGuide(
        status=statuses.UNKNOWN_SENDER,
        title="Unknown sender",
        guide=(
            "No active member uses this address, so the AI does not draft a reply. If the "
            "sender works for a customer company, add them as a member, or reactivate them "
            "when they were deactivated: the request then continues. If the sender is not a "
            "customer (spam, a vendor, a newsletter), block the sender: the request closes and "
            "later emails from the address, or its whole domain, are ignored. Otherwise "
            "handle the email yourself."
        ),
        reasons={
            statuses.REASON_NO_MEMBER_MATCH: "No member has this address.",
            statuses.REASON_MEMBER_DEACTIVATED: "The member or their company is deactivated.",
        },
        actions=[_ADD_MEMBER, _REACTIVATE_MEMBER, _BLOCK_SENDER],
        # Directory events (#23); Channels resumes, Directory never calls Channels.
        resolved_by=[
            "identity_added",
            "member_created",
            "member_email_changed",
            "member_reactivated",
        ],
    ),
    statuses.NOT_LABELLED: StallGuide(
        status=statuses.NOT_LABELLED,
        title="Not labelled",
        guide=(
            "The AI could not label this request, so no reply was drafted. Ask the AI "
            "again, or set the type yourself."
        ),
        reasons={
            statuses.REASON_AI_TIMEOUT: "The AI did not answer in time.",
            statuses.REASON_AI_INVALID: "The AI's answer could not be used.",
        },
        actions=[_RETRY_LABEL, _SET_TYPE],
        resolved_by=["label_retried"],
    ),
    statuses.NOT_AUTHORISED: StallGuide(
        status=statuses.NOT_AUTHORISED,
        title="Not authorised",
        guide=(
            "The sender's role does not allow this request. Check with the company's "
            "administrator, then handle the request yourself."
        ),
        reasons={statuses.REASON_ROLE_NOT_ALLOWED: "The sender's role does not allow this."},
        actions=[],
        resolved_by=["member_role_changed"],
    ),
}


def get_stall_guide(status: str, reason: str | None = None) -> StallGuide | None:
    """The guide for a stall status, or none when the status is not a stall. With a
    `reason`, only the buttons for that reason."""
    guide = STALLS.get(status)
    if guide is None or reason is None:
        return guide
    actions = [a for a in guide.actions if not a.reasons or reason in a.reasons]
    return guide.model_copy(update={"actions": actions})


def is_stalled(status: str) -> bool:
    return status in STALLS
