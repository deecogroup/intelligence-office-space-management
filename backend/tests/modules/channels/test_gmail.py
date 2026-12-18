import base64
import uuid
from datetime import UTC, datetime, timedelta

from deeco.modules.channels.adapters.gmail import GmailAdapter, html_to_text, parse_message
from deeco.modules.channels.schemas import ChannelAccountRead

MAILBOX = "parking@bebee.example"
ACCOUNT = ChannelAccountRead(
    id=uuid.uuid4(),
    tenant_id=uuid.uuid4(),
    channel="email",
    external_id=MAILBOX,
    display_name="BeBee parking",
    status="active",
    secret_ref=None,
)
T0 = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def gmail_message(
    message_id: str = "18c1",
    *,
    received: datetime = T0,
    sender: str = '"Nguyễn Văn A" <Customer@Tenant-Co.example>',
    subject: str = "Đăng ký chỗ đậu xe",
    headers: dict | None = None,
    parts: list | None = None,
    mime: str = "multipart/alternative",
) -> dict:
    all_headers = {"From": sender, "To": MAILBOX, "Subject": subject, **(headers or {})}
    return {
        "id": message_id,
        "threadId": "thr-1",
        "labelIds": ["INBOX", "UNREAD"],
        "internalDate": str(int(received.timestamp() * 1000)),
        "payload": {
            "mimeType": mime,
            "headers": [{"name": k, "value": v} for k, v in all_headers.items()],
            "parts": parts
            if parts is not None
            else [
                {"mimeType": "text/plain", "body": {"data": _b64("Xin chào, đăng ký xe.")}},
                {"mimeType": "text/html", "body": {"data": _b64("<p>Xin chào</p>")}},
            ],
        },
    }


def test_parse_takes_sender_time_and_ids_from_gmail() -> None:
    message = parse_message(gmail_message(), ACCOUNT)
    assert message.external_message_id == "18c1"
    assert message.external_thread_id == "thr-1"
    assert message.sender_external_id == "customer@tenant-co.example"
    assert message.sender_name == "Nguyễn Văn A"
    assert message.received_at == T0
    assert message.direction == "in"
    assert message.body_text == "Xin chào, đăng ký xe."
    assert message.has_text
    assert not message.is_reply
    assert message.ignored_reason is None


def test_reply_headers_mark_a_reply() -> None:
    message = parse_message(
        gmail_message(headers={"In-Reply-To": "<a@mail>", "References": "<a@mail>"}), ACCOUNT
    )
    assert message.is_reply
    assert message.channel_data["headers"]["in-reply-to"] == "<a@mail>"
    assert parse_message(gmail_message(subject="Re: Đăng ký"), ACCOUNT).is_reply


def test_message_ids_are_read_for_thread_matching() -> None:
    message = parse_message(
        gmail_message(
            headers={
                "Message-ID": "<new@tenant-co.example>",
                "In-Reply-To": "<b@bebee.example>",
                # Folded over two lines, as long References headers are.
                "References": "<a@bebee.example> <x@tenant-co.example>\r\n <b@bebee.example>",
            }
        ),
        ACCOUNT,
    )
    assert message.external_ref == "new@tenant-co.example"
    # Closest first, without repeats.
    assert message.reply_to_refs == ["b@bebee.example", "x@tenant-co.example", "a@bebee.example"]


def test_mail_without_message_ids_has_no_refs() -> None:
    message = parse_message(gmail_message(), ACCOUNT)
    assert (message.external_ref, message.reply_to_refs) == (None, [])


def test_html_only_body_is_converted_to_text() -> None:
    raw = gmail_message(
        parts=[{"mimeType": "text/html", "body": {"data": _b64("<div>Xe&nbsp;51A</div><br>Hi")}}]
    )
    message = parse_message(raw, ACCOUNT)
    assert message.body_text == "Xe 51A\n\nHi"
    assert message.body_raw == "<div>Xe&nbsp;51A</div><br>Hi"


def test_a_plain_part_that_lost_its_lines_gives_way_to_the_html_part() -> None:
    # The sender wrote one vehicle per line; their mail app's plain part ran them together
    # and cut at 76 characters (staging #66). Gmail shows the HTML part.
    plain = (
        "Đăng ký thẻ xe từ 25/12/2026 HONDA - BKS: 76E1-59803 Võ Thị A Janus - BKS:\r\n"
        "76G1-45799 Đào Thị B"
    )
    html = (
        "<div>Đăng ký thẻ xe từ 25/12/2026</div><div><br></div>"
        "<div>HONDA - BKS: 76E1-59803 Võ Thị A</div><div><br></div>"
        "<div>Janus - BKS: 76G1-45799 Đào Thị B</div>"
    )
    raw = gmail_message(
        parts=[
            {"mimeType": "text/plain", "body": {"data": _b64(plain)}},
            {"mimeType": "text/html", "body": {"data": _b64(html)}},
        ]
    )
    message = parse_message(raw, ACCOUNT)
    assert message.body_text == (
        "Đăng ký thẻ xe từ 25/12/2026\n\n"
        "HONDA - BKS: 76E1-59803 Võ Thị A\n\n"
        "Janus - BKS: 76G1-45799 Đào Thị B"
    )
    assert message.body_raw == html


def test_a_plain_part_with_its_lines_is_kept() -> None:
    plain = "Xin chào,\r\n\r\nĐăng ký xe 51A-123.45.\r\n\r\nCảm ơn"
    html = "<div>Xin chào,</div><div>Đăng ký xe 51A-123.45.</div><div>Cảm ơn</div>"
    raw = gmail_message(
        parts=[
            {"mimeType": "text/plain", "body": {"data": _b64(plain)}},
            {"mimeType": "text/html", "body": {"data": _b64(html)}},
        ]
    )
    message = parse_message(raw, ACCOUNT)
    assert message.body_text == plain


def test_attachments_only_mail_has_no_text() -> None:
    raw = gmail_message(
        mime="multipart/mixed",
        parts=[
            {
                "mimeType": "image/jpeg",
                "filename": "giay-to-xe.jpg",
                "body": {"attachmentId": "att-1", "size": 2048},
            }
        ],
    )
    message = parse_message(raw, ACCOUNT)
    assert not message.has_text
    assert message.attachments[0].name == "giay-to-xe.jpg"
    assert message.attachments[0].provider_attachment_id == "att-1"


def test_mail_from_the_mailbox_is_outgoing() -> None:
    message = parse_message(gmail_message(sender=f"BeBee <{MAILBOX}>"), ACCOUNT)
    assert message.direction == "out"


def test_automatic_reply_is_flagged() -> None:
    message = parse_message(gmail_message(headers={"Auto-Submitted": "auto-replied"}), ACCOUNT)
    assert message.ignored_reason == "auto_submitted"


def test_html_to_text_drops_styles() -> None:
    assert html_to_text("<style>p{}</style><p>A</p><p>B</p>") == "A\n\nB"


class RecordedGmail:
    """Recorded Gmail responses, newest first as Gmail lists them."""

    def __init__(self, messages: list[dict]) -> None:
        self.messages = {m["id"]: m for m in messages}
        self.queries: list[str] = []

    def list_message_ids(self, mailbox: str, query: str):
        assert mailbox == MAILBOX
        self.queries.append(query)
        return sorted(self.messages, key=lambda i: -int(self.messages[i]["internalDate"]))

    def get_message(self, mailbox: str, message_id: str) -> dict:
        return self.messages[message_id]


def test_poll_returns_oldest_first_from_since_and_never_changes_the_mailbox() -> None:
    api = RecordedGmail(
        [gmail_message(f"m{i}", received=T0 + timedelta(minutes=i)) for i in range(5)]
    )
    result = GmailAdapter(api).poll(ACCOUNT, T0 + timedelta(minutes=1), limit=3)
    assert [m.external_message_id for m in result.messages] == ["m1", "m2", "m3"]
    assert result.next_cursor == T0 + timedelta(minutes=3)
    assert result.has_more
    assert api.queries == [
        f"after:{int((T0 + timedelta(minutes=1)).timestamp()) - 1} -in:draft -in:spam -in:trash"
    ]
