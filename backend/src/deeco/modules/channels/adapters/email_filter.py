"""Automatic mail that never becomes a request (US-01, spec in #41).

A plain list in code with a test per rule: add a pattern here when staff see a new kind
of automatic mail. `ignored_reason` returns a short code, never message text.
"""

import re
from collections.abc import Mapping

# Our own notices carry this header (send_new, US-16 and US-20).
OWN_NOTICE_HEADER = "x-parking-platform"

_AUTO_RESPONSE_HEADERS = ("x-auto-response-suppress", "x-autoreply", "x-autorespond")
_BULK_PRECEDENCE = {"bulk", "junk", "list"}
_SYSTEM_SENDERS = re.compile(r"^(mailer-daemon|postmaster)@", re.IGNORECASE)
_DELIVERY_REPORT_TYPES = ("multipart/report", "message/delivery-status")

# Out-of-office and delivery-failure subjects, English and Vietnamese (with and without
# diacritics, since customers' mail clients differ).
_AUTO_SUBJECTS = re.compile(
    r"^\s*("
    r"automatic reply|auto(matic)?[- ]?reply|autoreply|out of (the )?office|"
    r"undeliverable|undelivered mail|delivery status notification|"
    r"mail delivery (failed|failure|subsystem)|returned mail|delivery failure|"
    r"tự động trả lời|tu dong tra loi|trả lời tự động|tra loi tu dong|"
    r"vắng mặt|vang mat|không gửi được|khong gui duoc"
    r")",
    re.IGNORECASE,
)

OWN_NOTICE = "own_notice"
AUTO_SUBMITTED = "auto_submitted"
AUTO_RESPONSE_HEADER = "auto_response_header"
BULK = "bulk"
MAILING_LIST = "mailing_list"
BOUNCE_SENDER = "bounce_sender"
DELIVERY_REPORT = "delivery_report"
AUTO_SUBJECT = "auto_subject"


def ignored_reason(
    headers: Mapping[str, str], sender: str, subject: str | None, content_type: str | None
) -> str | None:
    """Why this email is automatic, or None for mail a person wrote.

    `headers` must have lower-case names.
    """
    if OWN_NOTICE_HEADER in headers:
        return OWN_NOTICE
    auto_submitted = headers.get("auto-submitted")
    if auto_submitted is not None and auto_submitted.strip().lower() != "no":
        return AUTO_SUBMITTED
    if any(name in headers for name in _AUTO_RESPONSE_HEADERS):
        return AUTO_RESPONSE_HEADER
    if headers.get("precedence", "").strip().lower() in _BULK_PRECEDENCE:
        return BULK
    if "list-id" in headers:
        return MAILING_LIST
    if _SYSTEM_SENDERS.match(sender):
        return BOUNCE_SENDER
    if content_type and content_type.split(";")[0].strip().lower() in _DELIVERY_REPORT_TYPES:
        return DELIVERY_REPORT
    if subject and _AUTO_SUBJECTS.match(subject):
        return AUTO_SUBJECT
    return None
