"""Gmail adapter: reads the parking mailbox by Gmail's own receive time (`internalDate`).

It never relies on read state and never marks, labels or moves mail (#41 decision 3).
The HTTP client sits behind `GmailApi` so the adapter can be tested with recorded
responses; the signed-in client is added once BeBee's Google account type and sign-in
option (#41 open points) are decided.
"""

import base64
import html
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from email import policy as email_policy
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, parseaddr
from html.parser import HTMLParser
from typing import Protocol

from deeco.modules.channels import rich_text
from deeco.modules.channels.adapters import AttachmentUnavailable
from deeco.modules.channels.adapters.email_filter import ignored_reason
from deeco.modules.channels.schemas import (
    Attachment,
    ChannelAccountRead,
    ChannelMessage,
    EmailAttachment,
    OutgoingNew,
    OutgoingReply,
    PollResult,
    SentMessage,
)

CHANNEL = "email"
# Every send carries its idempotency key (ids only), so a send whose answer was lost can be
# found in sent mail (#41 "a lost answer is resolved without a second send").
SEND_KEY_HEADER = "X-Parking-Send-Key"
# Our own notices: the poller ignores mail carrying it (`ignored_reason` "own notice").
NOTICE_HEADER = "X-Parking-Platform"
# Headers kept in `channel_data`: threading and the ones the filter looks at.
_KEPT_HEADERS = (
    "message-id",
    "in-reply-to",
    "references",
    "auto-submitted",
    "x-auto-response-suppress",
    "x-autoreply",
    "x-autorespond",
    "precedence",
    "list-id",
    "x-parking-platform",
    "x-parking-send-key",
    "reply-to",
)
_REPLY_SUBJECT = re.compile(r"^\s*(re|tl|aw)\s*:", re.IGNORECASE)


class GmailApi(Protocol):
    def list_message_ids(self, mailbox: str, query: str) -> Iterable[str]:
        """Every message id matching `query` (all pages)."""
        ...

    def get_message(self, mailbox: str, message_id: str) -> dict:
        """One message in Gmail's `format=full` shape."""
        ...

    def send_message(self, mailbox: str, raw: str, thread_id: str | None) -> dict:
        """`messages.send`; returns Gmail's `{id, threadId, ...}`. Raises `SendError` when
        Gmail refused it and `SendOutcomeUnknown` when the answer was lost."""
        ...

    def get_attachment(self, mailbox: str, message_id: str, attachment_id: str) -> dict:
        """`messages.attachments.get`: Gmail's `{size, data}`, `data` base64url. Raises
        `AttachmentUnavailable` when Gmail cannot give it."""
        ...


class GmailAdapter:
    channel = CHANNEL

    def __init__(self, api: GmailApi) -> None:
        self._api = api

    def poll(self, account: ChannelAccountRead, since: datetime, limit: int) -> PollResult:
        # `after:` takes whole seconds; drafts, spam and trash are left out.
        query = f"after:{int(since.timestamp()) - 1} -in:draft -in:spam -in:trash"
        messages = []
        for message_id in self._api.list_message_ids(account.external_id, query):
            message = parse_message(self._api.get_message(account.external_id, message_id), account)
            if message.received_at >= since:
                messages.append(message)
        messages.sort(key=lambda m: (m.received_at, m.external_message_id))
        batch = messages[:limit]
        return PollResult(
            messages=batch,
            next_cursor=batch[-1].received_at if batch else None,
            has_more=len(messages) > limit,
        )

    def send_reply(self, account: ChannelAccountRead, reply: OutgoingReply) -> SentMessage:
        raw = build_reply_raw(
            sender=_from(account),
            to=reply.to,
            subject=reply_subject(reply.subject),
            body=reply.body,
            in_reply_to=reply.in_reply_to,
            references=reply.references,
            headers={SEND_KEY_HEADER: reply.idempotency_key},
        )
        return self._sent(self._api.send_message(account.external_id, raw, reply.thread_id))

    def send_new(self, account: ChannelAccountRead, message: OutgoingNew) -> SentMessage:
        raw = build_reply_raw(
            sender=_from(account),
            to=", ".join(message.to),
            subject=message.subject,
            body=message.body,
            headers={
                **message.headers,
                NOTICE_HEADER: "notice",
                SEND_KEY_HEADER: message.idempotency_key,
            },
            attachments=message.attachments,
        )
        return self._sent(self._api.send_message(account.external_id, raw, None))

    def find_sent(
        self, account: ChannelAccountRead, idempotency_key: str, since: datetime
    ) -> SentMessage | None:
        query = f"in:sent after:{int(since.timestamp()) - 1}"
        for message_id in self._api.list_message_ids(account.external_id, query):
            message = parse_message(self._api.get_message(account.external_id, message_id), account)
            headers = message.channel_data.get("headers", {})
            if headers.get(SEND_KEY_HEADER.lower()) == idempotency_key:
                return SentMessage(
                    external_message_id=message.external_message_id,
                    external_thread_id=message.external_thread_id,
                    sent_at=message.received_at,
                    external_ref=message.external_ref,
                )
        return None

    def fetch_attachment(
        self, account: ChannelAccountRead, external_message_id: str, attachment_id: str
    ) -> bytes:
        answer = self._api.get_attachment(account.external_id, external_message_id, attachment_id)
        data = answer.get("data")
        if not isinstance(data, str):
            raise AttachmentUnavailable("no_data")
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))

    @staticmethod
    def _sent(answer: dict) -> SentMessage:
        return SentMessage(
            external_message_id=answer["id"],
            external_thread_id=answer.get("threadId"),
            sent_at=datetime.now(UTC),
        )


def _from(account: ChannelAccountRead) -> str:
    return formataddr((account.display_name, account.external_id))


def reply_subject(subject: str | None) -> str:
    """`Re: <original>`, not stacked (`Re: Re: ...`)."""
    subject = (subject or "").strip()
    return subject if _REPLY_SUBJECT.match(subject) else f"Re: {subject}".rstrip()


def parse_message(raw: dict, account: ChannelAccountRead) -> ChannelMessage:
    """Turn a Gmail `format=full` message into the common shape."""
    payload = raw.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    sender_name, sender = parseaddr(headers.get("from", ""))
    sender = sender.strip().lower()
    subject = headers.get("subject")

    plain, html_body, attachments = _walk(payload)
    from_html = html_to_text(html_body) if html_body is not None else None
    if plain is not None and from_html is not None and _lines(from_html) > _lines(plain):
        # Some mail apps write a plain part that loses the lines the sender wrote (one
        # vehicle per line run together, cut at 76 characters); the HTML part keeps them.
        body_text, body_raw = from_html, html_body
    elif plain is not None:
        body_text, body_raw = plain, plain
    elif from_html is not None:
        body_text, body_raw = from_html, html_body
    else:
        body_text, body_raw = "", None

    direction = "out" if sender == account.external_id.lower() else "in"
    return ChannelMessage(
        channel=CHANNEL,
        external_message_id=raw["id"],
        external_thread_id=raw.get("threadId"),
        direction=direction,
        sender_external_id=sender,
        sender_name=sender_name or None,
        received_at=datetime.fromtimestamp(int(raw["internalDate"]) / 1000, tz=UTC),
        subject=subject,
        body_text=body_text.strip(),
        body_raw=body_raw,
        attachments=attachments,
        is_reply=bool(
            headers.get("in-reply-to")
            or headers.get("references")
            or (subject and _REPLY_SUBJECT.match(subject))
        ),
        external_ref=next(iter(message_ids(headers.get("message-id", ""))), None),
        reply_to_refs=_reply_refs(headers),
        ignored_reason=ignored_reason(headers, sender, subject, payload.get("mimeType")),
        channel_data={
            "headers": {name: headers[name] for name in _KEPT_HEADERS if name in headers},
            "label_ids": raw.get("labelIds", []),
            "to": [addr.lower() for _, addr in getaddresses([headers.get("to", "")]) if addr],
        },
    )


_MESSAGE_ID = re.compile(r"<([^<>\s]+)>")


def message_ids(value: str) -> list[str]:
    """RFC Message-IDs in a header, without angle brackets, in header order. A bare id
    without brackets (some clients send one) is taken as it is."""
    found = _MESSAGE_ID.findall(value)
    if not found and value.strip() and " " not in value.strip():
        found = [value.strip()]
    return found


def _reply_refs(headers: dict[str, str]) -> list[str]:
    """The messages this one answers, closest first: In-Reply-To, then References from
    the newest (last) to the oldest. Duplicates are dropped."""
    refs = message_ids(headers.get("in-reply-to", ""))
    refs += reversed(message_ids(headers.get("references", "")))
    return list(dict.fromkeys(refs))


def _walk(part: dict) -> tuple[str | None, str | None, list[Attachment]]:
    """First text/plain and text/html bodies, and attachment metadata, in a MIME tree."""
    plain = html_body = None
    attachments: list[Attachment] = []
    stack = [part]
    while stack:
        current = stack.pop(0)
        mime = (current.get("mimeType") or "").lower()
        body = current.get("body", {})
        if current.get("filename"):
            attachments.append(
                Attachment(
                    name=current["filename"],
                    content_type=mime or "application/octet-stream",
                    size=int(body.get("size", 0)),
                    provider_attachment_id=body.get("attachmentId"),
                )
            )
        elif mime == "text/plain" and plain is None and "data" in body:
            plain = _decode(body["data"])
        elif mime == "text/html" and html_body is None and "data" in body:
            html_body = _decode(body["data"])
        stack.extend(current.get("parts", []))
    return plain, html_body, attachments


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


class _TextExtractor(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _lines(text: str) -> int:
    """Line breaks in a body, blank lines included (CRLF counts once)."""
    return text.replace("\r\n", "\n").strip().count("\n")


def html_to_text(value: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(value)
    extractor.close()
    text = html.unescape("".join(extractor.parts))
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


# Sending: the MIME message for `messages.send`.


def build_reply_raw(
    *,
    sender: str,
    to: str,
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    references: Sequence[str] = (),
    headers: Mapping[str, str] | None = None,
    attachments: Sequence[EmailAttachment] = (),
) -> str:
    """The `raw` field for Gmail's `messages.send`: a UTF-8 MIME message, base64url.

    Vietnamese diacritics must survive the send (US-04): the body is UTF-8 (`charset=utf-8`)
    and the subject is RFC 2047 encoded, never ASCII-folded. Text is normalised to NFC, so
    a decomposed accent is sent as one character. `in_reply_to` and `references` are RFC
    Message-IDs without brackets, so the reply stays in the customer's thread.

    `attachments` (US-20: the monthly vehicle list PDF) are added after the text parts, which
    turns the message into `multipart/mixed` with the text/plain + text/html as its first part.
    """
    message = EmailMessage(policy=email_policy.SMTP)
    message["From"] = sender
    message["To"] = to
    message["Subject"] = unicodedata.normalize("NFC", subject)
    if in_reply_to:
        message["In-Reply-To"] = f"<{in_reply_to}>"
    refs = [*references]
    if in_reply_to and in_reply_to not in refs:
        refs.append(in_reply_to)
    if refs:
        message["References"] = " ".join(f"<{r}>" for r in refs)
    for name, value in (headers or {}).items():
        message[name] = value
    # Quoted-printable keeps the message seven-bit, so no relay can mangle the accents.
    # DC-71: a plain part and an HTML part from the same text (`rich_text`), so the mail
    # client shows bold and italic and the paragraphs fill the window.
    text = unicodedata.normalize("NFC", body)
    message.set_content(rich_text.to_plain(text), charset="utf-8", cte="quoted-printable")
    message.add_alternative(
        rich_text.to_html(text), subtype="html", charset="utf-8", cte="quoted-printable"
    )
    for att in attachments:
        maintype, _, subtype = att.content_type.partition("/")
        message.add_attachment(
            att.content,
            maintype=maintype or "application",
            subtype=subtype or "octet-stream",
            filename=att.filename,
        )
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
