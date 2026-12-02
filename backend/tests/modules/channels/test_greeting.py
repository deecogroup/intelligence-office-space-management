"""The greeting names the member and company, filled in by code (the AI never sees them)."""

from deeco.modules.channels import greeting


def test_the_generic_greeting_becomes_the_member_and_company() -> None:
    body = "Dear Customer,\n\nThank you for your request.\n\nKind regards,\nBeBee Parking"
    assert greeting.personal(body, "Nguyễn Minh Tuấn", "Công ty ABC").startswith(
        "Dear Nguyễn Minh Tuấn - Công ty ABC,\n\nThank you for your request."
    )
    vi = "Kính gửi Quý khách,\n\nCảm ơn Quý khách."
    assert greeting.personal(vi, "Trần Thị Thu", "Công ty ABC") == (
        "Kính gửi Trần Thị Thu - Công ty ABC,\n\nCảm ơn Quý khách."
    )


def test_without_a_company_only_the_name() -> None:
    assert greeting.personal("Dear customer,\n\nHi", "Lê Huy", None) == "Dear Lê Huy,\n\nHi"


def test_no_member_or_a_greeting_staff_wrote_is_left_alone() -> None:
    assert greeting.personal("Dear Customer,\n\nHi", None, "Công ty ABC") == "Dear Customer,\n\nHi"
    own = "Dear Mr Huy,\n\nHi"
    assert greeting.personal(own, "Lê Huy", "Công ty ABC") == own
