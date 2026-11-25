"""Quoted reply history: cut for the AI and for the conversation, the message stored whole."""

from deeco.modules.channels import service
from deeco.modules.channels.quoting import quoted_part_removed, strip_quoted

# A Gmail reply as a customer sends it: the new text, then the email it answers.
GMAIL_REPLY = (
    "Tui tên là Trần Quốc Bảo\n"
    "biển số xe là 123456789\n"
    "\n"
    "On Wed, Nov 25, 2026 at 8:27 PM Quoc Bao <customer@tenant-co.example> wrote:\n"
    "\n"
    ">\n"
    "> Hello,\n"
    ">\n"
    "> Tui muốn đặt một chỗ giữ xe máy bắt đầu từ ngày mai.\n"
    ">\n"
    "> Xe tui là xe AirBlade màu xám.\n"
    ">\n"
)
NEW_TEXT = "Tui tên là Trần Quốc Bảo\nbiển số xe là 123456789"


def test_gmail_reply_keeps_only_the_new_text() -> None:
    assert strip_quoted(GMAIL_REPLY) == NEW_TEXT


def test_wrapped_wrote_line() -> None:
    wrapped = (
        "Biển số 51F-123.45 ạ.\n\n"
        "On Wed, Nov 25, 2026 at 8:27 PM Quoc Bao <customer@tenant-co.example>\n"
        "wrote:\n\n> Earlier text\n"
    )
    assert strip_quoted(wrapped) == "Biển số 51F-123.45 ạ."


def test_vietnamese_gmail_header() -> None:
    text = "Dạ em gửi biển số.\n\nVào Th 4, 25 thg 11, 2026 lúc 20:27 Quoc Bao đã viết:\n> Xin chào"
    assert strip_quoted(text) == "Dạ em gửi biển số."


def test_nothing_quoted_is_unchanged() -> None:
    assert strip_quoted("Xin đăng ký một chỗ đậu xe.") == "Xin đăng ký một chỗ đậu xe."


def test_windows_line_endings_are_not_a_quote() -> None:
    # Gmail sends CRLF line endings; an email that quotes nothing has no "earlier text".
    assert quoted_part_removed("Hello,\r\n\r\nTui muốn đặt chỗ.  \r\n") is None
    assert quoted_part_removed(GMAIL_REPLY.replace("\n", "\r\n")) == NEW_TEXT


def test_conversation_gets_the_new_text_and_the_message_stays_whole(
    account, session, make_message
) -> None:
    first = make_message(body_text="Xin đăng ký một chỗ đậu xe.")
    result = service.ingest(session, account, first)
    service.ingest(
        session,
        account,
        make_message(
            external_thread_id=first.external_thread_id,
            is_reply=True,
            subject="Re: Đăng ký chỗ đậu xe",
            body_text=GMAIL_REPLY,
        ),
    )
    messages = service.get_request(session, account.tenant_id, result.request_id).messages
    original, reply = messages
    assert original.body_new is None  # it quotes nothing
    assert reply.body_new == NEW_TEXT
    assert reply.body_text == GMAIL_REPLY  # stored as received
