"""Request statuses: one list of 14, agreed 21 Nov 2026 (#38), and `space_held` (US-24 #70).

Groups are a fixed mapping in code, used by the staff queue. Only
`service.set_request_status` changes a request's status.
"""

NEW = "new"
NO_TEXT = "no_text"
UNKNOWN_SENDER = "unknown_sender"
NOT_LABELLED = "not_labelled"
NOT_AUTHORISED = "not_authorised"
NEEDS_REVIEW = "needs_review"
AI_DRAFT_READY = "ai_draft_ready"
NEEDS_INFO = "needs_info"
WAITING_FOR_REPLY = "waiting_for_reply"
# US-24: spaces are held for the customer until they confirm (or the hold ends).
SPACE_HELD = "space_held"
SENT = "sent"
HANDLED_MANUALLY = "handled_manually"
CLOSED_NO_REPLY = "closed_no_reply"
FORWARDED = "forwarded"
CLOSED = "closed"

STATUSES = (
    NEW,
    NO_TEXT,
    UNKNOWN_SENDER,
    NOT_LABELLED,
    NOT_AUTHORISED,
    NEEDS_REVIEW,
    AI_DRAFT_READY,
    NEEDS_INFO,
    WAITING_FOR_REPLY,
    SPACE_HELD,
    SENT,
    HANDLED_MANUALLY,
    CLOSED_NO_REPLY,
    FORWARDED,
    CLOSED,
)

GROUP_NEEDS_STAFF = "needs_staff"
GROUP_WAITING_ON_CUSTOMER = "waiting_on_customer"
GROUP_CLOSED = "closed"

GROUPS: dict[str, tuple[str, ...]] = {
    GROUP_NEEDS_STAFF: (
        NEW,
        NO_TEXT,
        UNKNOWN_SENDER,
        NOT_LABELLED,
        NOT_AUTHORISED,
        NEEDS_REVIEW,
        AI_DRAFT_READY,
    ),
    GROUP_WAITING_ON_CUSTOMER: (NEEDS_INFO, WAITING_FOR_REPLY, SPACE_HELD),
    GROUP_CLOSED: (SENT, HANDLED_MANUALLY, CLOSED_NO_REPLY, FORWARDED, CLOSED),
}

STATUS_GROUP = {status: group for group, members in GROUPS.items() for status in members}

# US-18: reminders per wait on staff; after the last one the request is Overdue.
MAX_REMINDERS = 2

# A customer message on one of these moves the request back to staff (`needs_review`).
REOPEN_ON_CUSTOMER_MESSAGE = (*GROUPS[GROUP_WAITING_ON_CUSTOMER], *GROUPS[GROUP_CLOSED])

# Why processing stopped; stored in `requests.status_reason`.
REASON_EMPTY_BODY = "empty_body"
REASON_CUSTOMER_REPLIED = "customer_replied"
# US-02: no active member has the sender's address, or the member is deactivated.
REASON_NO_MEMBER_MATCH = "no_member_match"
REASON_MEMBER_DEACTIVATED = "member_deactivated"
# History reason when an unknown-sender request resumes.
REASON_SENDER_MATCHED = "sender_matched"
# The sender's role does not allow the request (Directory `check_permission`).
REASON_ROLE_NOT_ALLOWED = "role_not_allowed"
# History reason when a `no_text` request resumes because a message with text arrived.
REASON_TEXT_RECEIVED = "text_received"
# The AI call gave up (US-03): no answer in time, or no valid answer.
REASON_AI_TIMEOUT = "ai_timeout"
REASON_AI_INVALID = "ai_invalid"
# History reasons when a `not_labelled` request continues (US-03).
REASON_LABEL_RETRIED = "label_retried"
REASON_STAFF_LABELLED = "staff_labelled"
# Staff sent the question for missing details (US-06): the request waits in `needs_info`.
REASON_DETAILS_REQUESTED = "details_requested"
# US-17: staff sent a reply from the app, or closed a request dealt with outside it.
REASON_REPLY_SENT = "reply_sent"
REASON_HANDLED_MANUALLY = "handled_manually"
# DC-82: closed because staff blocked the sender; back in `unknown_sender` when unblocked.
REASON_SENDER_BLOCKED = "sender_blocked"
REASON_SENDER_UNBLOCKED = "sender_unblocked"
# US-15: a request assigned to a group (accounting), and handed back to staff.
REASON_ASSIGNED = "assigned_to_group"
REASON_HANDED_BACK = "handed_back"
# US-24: the automatic reply told the customer spaces are held; the hold ended unconfirmed.
REASON_SPACE_HELD = "space_held"
REASON_HOLD_EXPIRED = "hold_expired"
# US-31: the customer no longer wants the request; staff closed it (`closed`).
REASON_CUSTOMER_WITHDREW = "customer_withdrew"
# DC-41 (one reply): the customer wrote again after the reply that confirmed the request;
# no second automatic reply, the request waits with staff.
REASON_TOLD_BEFORE = "customer_told_before"
# DC-41: staff approved the change; no email (the customer was told by the first reply).
REASON_APPROVED = "approved"
