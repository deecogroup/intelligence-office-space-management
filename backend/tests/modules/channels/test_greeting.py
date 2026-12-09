"""The greeting names the sender and company, filled in by code (the AI never sees them)."""

import pytest

from deeco.modules.channels import greeting, service

BODY = "Dear Customer,\n\nHi"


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


# Who is greeted: the From name of the email, with the member's company (a stored request).


def test_the_sender_name_is_greeted_not_the_member_the_address_belongs_to(
    account, session, make_message, add_member
) -> None:
    # One address, two people: the Directory has it on Vy, Bao writes from it.
    add_member(session, account.tenant_id, "Norrin Vietnam", "shared@norrin.example")
    result = service.ingest(
        session,
        account,
        make_message(sender_external_id="shared@norrin.example", sender_name="Quoc Bao"),
    )
    assert greeting.for_request(session, account.tenant_id, result.request_id, BODY) == (
        "Dear Quoc Bao - Norrin Vietnam,\n\nHi"
    )


@pytest.mark.parametrize("name", [None, "  ", "shared@norrin.example"])
def test_without_a_display_name_the_member_is_greeted(
    account, session, make_message, add_member, name
) -> None:
    add_member(session, account.tenant_id, "Norrin Vietnam", "shared@norrin.example")
    result = service.ingest(
        session, account, make_message(sender_external_id="shared@norrin.example", sender_name=name)
    )
    assert greeting.for_request(session, account.tenant_id, result.request_id, BODY) == (
        "Dear Member of Norrin Vietnam - Norrin Vietnam,\n\nHi"
    )


def test_an_unknown_sender_keeps_the_generic_greeting(account, session, make_message) -> None:
    result = service.ingest(
        session, account, make_message(sender_external_id="who@nowhere.example", sender_name="Who")
    )
    assert greeting.for_request(session, account.tenant_id, result.request_id, BODY) == BODY
