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
_CHECK_SENDER = StallAction(
    key="match_sender",
    label="Check the sender again",
    method="POST",
    path="/match-sender",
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
            "No active member uses this address, so the AI does not draft a reply. Add the "
            "address to the member in the Directory, then check again. If the sender is not "
            "a customer, handle the email yourself."
        ),
        reasons={
            statuses.REASON_NO_MEMBER_MATCH: "No member has this address.",
            statuses.REASON_MEMBER_DEACTIVATED: "The member or their company is deactivated.",
        },
        actions=[_CHECK_SENDER],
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


def get_stall_guide(status: str) -> StallGuide | None:
    """The guide for a stall status, or none when the status is not a stall."""
    return STALLS.get(status)


def is_stalled(status: str) -> bool:
    return status in STALLS
