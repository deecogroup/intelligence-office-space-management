import pytest

from deeco.modules.channels.adapters import email_filter as f

PERSON = "customer@tenant-co.example"


@pytest.mark.parametrize(
    ("headers", "sender", "subject", "content_type", "reason"),
    [
        ({"x-parking-platform": "notice"}, "parking@bebee.example", "Notice", None, f.OWN_NOTICE),
        ({"auto-submitted": "auto-replied"}, PERSON, "Hello", None, f.AUTO_SUBMITTED),
        ({"auto-submitted": "auto-generated"}, PERSON, "Hello", None, f.AUTO_SUBMITTED),
        ({"x-auto-response-suppress": "All"}, PERSON, "Hello", None, f.AUTO_RESPONSE_HEADER),
        ({"x-autoreply": "yes"}, PERSON, "Hello", None, f.AUTO_RESPONSE_HEADER),
        ({"x-autorespond": "yes"}, PERSON, "Hello", None, f.AUTO_RESPONSE_HEADER),
        ({"precedence": "bulk"}, PERSON, "Hello", None, f.BULK),
        ({"precedence": "junk"}, PERSON, "Hello", None, f.BULK),
        ({"precedence": "list"}, PERSON, "Hello", None, f.BULK),
        ({"list-id": "<news.example>"}, PERSON, "Hello", None, f.MAILING_LIST),
        ({}, "MAILER-DAEMON@googlemail.com", "Failure", None, f.BOUNCE_SENDER),
        ({}, "postmaster@tenant-co.example", "Failure", None, f.BOUNCE_SENDER),
        ({}, PERSON, "Hello", "multipart/report; report-type=delivery-status", f.DELIVERY_REPORT),
        ({}, PERSON, "Automatic reply: Parking", None, f.AUTO_SUBJECT),
        ({}, PERSON, "Out of Office: back Monday", None, f.AUTO_SUBJECT),
        ({}, PERSON, "Undeliverable: Re: Parking", None, f.AUTO_SUBJECT),
        ({}, PERSON, "Delivery Status Notification (Failure)", None, f.AUTO_SUBJECT),
        ({}, PERSON, "Tự động trả lời: Đăng ký xe", None, f.AUTO_SUBJECT),
        ({}, PERSON, "Tu dong tra loi: Dang ky xe", None, f.AUTO_SUBJECT),
    ],
)
def test_automatic_mail_is_ignored(headers, sender, subject, content_type, reason) -> None:
    assert f.ignored_reason(headers, sender, subject, content_type) == reason


@pytest.mark.parametrize(
    ("headers", "subject"),
    [
        ({}, "Đăng ký chỗ đậu xe"),
        ({"auto-submitted": "no"}, "Parking request"),
        ({"precedence": "normal"}, "Re: Parking request"),
        ({}, "Question about my automatic reply settings"),
        ({}, None),
    ],
)
def test_mail_a_person_wrote_is_kept(headers, subject) -> None:
    assert f.ignored_reason(headers, PERSON, subject, "text/plain") is None
