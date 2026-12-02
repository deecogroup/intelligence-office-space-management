"""DC-71: the light markup of customer emails, and its plain and HTML parts."""

import base64
import email
from email import policy

from deeco.modules.channels import rich_text
from deeco.modules.channels.adapters.gmail import build_reply_raw
from deeco.modules.channels.schemas import EmailAttachment

TEXT = (
    "Dear Customer,\n\n"
    "**We currently have a car parking space available.** Please note that all parking "
    "requests are subject to confirmation by BeBee staff.\n\n"
    "Monthly fee per space (10% VAT added):\n"
    "- Car: VND 1,200,000 + VAT VND 120,000 = **VND 1,320,000 per month**\n\n"
    "*If we do not receive your confirmation by that time, the space will be released.*\n\n"
    "Kind regards,\nBeBee Parking"
)


def test_plain_text_drops_the_marks() -> None:
    plain = rich_text.to_plain(TEXT)
    assert "*" not in plain
    assert plain.startswith(
        "Dear Customer,\n\nWe currently have a car parking space available. Please note"
    )
    assert "- Car: VND 1,200,000 + VAT VND 120,000 = VND 1,320,000 per month" in plain
    assert "If we do not receive your confirmation by that time, the space will be released." in (
        plain
    )


def test_html_has_bold_italic_and_a_list() -> None:
    html = rich_text.to_html(TEXT)
    assert "<strong>We currently have a car parking space available.</strong>" in html
    assert "<strong>VND 1,320,000 per month</strong>" in html
    assert "<em>If we do not receive your confirmation by that time" in html
    assert "<ul" in html
    assert "<li>Car: VND 1,200,000 + VAT VND 120,000 = <strong>" in html
    assert "**" not in html and "*If" not in html


def test_html_escapes_the_text() -> None:
    html = rich_text.to_html("Plate <51A-123.45> & more")
    assert "&lt;51A-123.45&gt; &amp; more" in html
    assert "<51A" not in html


def test_a_line_broken_mid_sentence_is_joined() -> None:
    text = "We currently have a car parking space\navailable for you."
    assert rich_text.to_plain(text) == "We currently have a car parking space available for you."
    assert "space available for you." in rich_text.to_html(text)


def test_the_sign_off_keeps_its_line_break() -> None:
    assert rich_text.to_plain("Kind regards,\nBeBee Parking") == "Kind regards,\nBeBee Parking"
    assert "Kind regards,<br>BeBee Parking" in rich_text.to_html("Kind regards,\nBeBee Parking")


def test_the_reply_has_a_plain_and_an_html_part() -> None:
    raw = build_reply_raw(
        sender="parking@bebee.example",
        to="customer@tenant-co.example",
        subject="Re: Parking space",
        body=TEXT,
        in_reply_to="abc@mail.example",
        references=[],
    )
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
    assert message.get_content_type() == "multipart/alternative"
    plain = message.get_body(preferencelist=("plain",))
    html = message.get_body(preferencelist=("html",))
    assert plain is not None and html is not None
    assert plain.get_content_charset() == html.get_content_charset() == "utf-8"
    plain_text = plain.get_content().replace("\r\n", "\n")
    assert "We currently have a car parking space available." in plain_text
    assert "**" not in plain_text
    assert "<strong>We currently have a car parking space available.</strong>" in (
        html.get_content()
    )


def test_an_attachment_is_added_as_a_mixed_part() -> None:
    # US-20: a PDF attachment turns the message into multipart/mixed with the text as the
    # first (alternative) part and the file as an attachment.
    pdf = b"%PDF-1.4 fake pdf bytes"
    raw = build_reply_raw(
        sender="parking@bebee.example",
        to="customer@tenant-co.example",
        subject="Parking fee notice",
        body=TEXT,
        attachments=[
            EmailAttachment(
                filename="danh-sach-xe.pdf", content=pdf, content_type="application/pdf"
            )
        ],
    )
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
    assert message.get_content_type() == "multipart/mixed"
    # The text body still carries both the plain and HTML alternatives.
    assert message.get_body(preferencelist=("plain",)) is not None
    assert message.get_body(preferencelist=("html",)) is not None
    attachments = list(message.iter_attachments())
    assert len(attachments) == 1
    part = attachments[0]
    assert part.get_content_type() == "application/pdf"
    assert part.get_filename() == "danh-sach-xe.pdf"
    assert part.get_content() == pdf
