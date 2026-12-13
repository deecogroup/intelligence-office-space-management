"""Fixes from the payment-notice review of 10 Dec 2026 (docs/reviews/payment-notices-review-
2026-12-10.md). One test or more per defect; the defect number is in each test's name.

Uses the parking seed (BeBee tenant, November 2026) and a FakeMailbox. PostgreSQL only
(set TEST_DATABASE_URL): the migrations do not run on SQLite.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.billing import service as billing
from deeco.modules.billing.models import Notice, NoticeLine
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/billing"
NOVEMBER = {"period_year": 2026, "period_month": 11}
RATES = [
    ("scooter", "full_month", 250000),
    ("scooter", "half_month", 125000),
    ("car", "full_month", 1200000),
    ("car", "half_month", 600000),
]


@pytest.fixture
def priced(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    for vehicle_type, unit, amount in RATES:
        r = client.put(
            f"{API}/rate-cards",
            json={"vehicle_type": vehicle_type, "billing_unit": unit, "amount": amount},
            headers=HEADERS,
        )
        assert r.status_code == 200, r.text
    return client


@pytest.fixture
def mailbox(priced: TestClient) -> FakeMailbox:
    with Session(priced.app.state.engine) as session:
        set_tenant(session, BEBEE)
        channels_service.create_channel_account(
            session,
            BEBEE,
            channel="email",
            external_id="parking@bebee.example",
            display_name="BeBee parking",
            secret_ref=None,
            actor="system",
        )
        session.commit()
    box = FakeMailbox()
    priced.app.state.mailboxes = lambda account: box
    return box


def _generate(client: TestClient) -> dict[str, dict]:
    r = client.post(f"{API}/notices/generate", json=NOVEMBER, headers=HEADERS)
    assert r.status_code == 201, r.text
    return _notices(client)


def _notices(client: TestClient) -> dict[str, dict]:
    r = client.get(f"{API}/notices", params={"year": 2026, "month": 11}, headers=HEADERS)
    assert r.status_code == 200, r.text
    return {n["notice_number"]: n for n in r.json()}


def _lotus(client: TestClient) -> dict:
    return next(n for n in _notices(client).values() if "Lotus" in (n["company_name"] or ""))


def _detail(client: TestClient, notice_id: str) -> dict:
    r = client.get(f"{API}/notices/{notice_id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def _approve_and_send(client: TestClient, notice_id: str) -> dict:
    assert client.post(f"{API}/notices/{notice_id}/approve", json={}, headers=HEADERS).is_success
    r = client.post(f"{API}/notices/{notice_id}/send", headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def rendered(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[dict]]:
    """What the PDF renderers were asked to draw (the PDF bytes are compressed)."""
    from deeco.modules.billing import invoice_pdf

    calls: dict[str, list[dict]] = {"invoice": [], "list": []}

    def wrap(name, real):
        def spy(**kwargs):
            calls[name].append(kwargs)
            return real(**kwargs)

        return spy

    monkeypatch.setattr(
        invoice_pdf,
        "render_payment_request_pdf",
        wrap("invoice", invoice_pdf.render_payment_request_pdf),
    )
    monkeypatch.setattr(
        invoice_pdf,
        "render_parking_vehicle_list_pdf",
        wrap("list", invoice_pdf.render_parking_vehicle_list_pdf),
    )
    return calls


def _edit(client: TestClient, notice_id: str, lines: list[dict]):
    return client.put(f"{API}/notices/{notice_id}/lines", json={"lines": lines}, headers=HEADERS)


# --- 1. Invoice PDF and reprint --------------------------------------------------------------


def test_1_1_invoice_date_is_fixed_at_first_send(priced: TestClient, mailbox, rendered) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    sent = _approve_and_send(priced, lotus["id"])
    issued = sent["issue_date"]
    assert issued == billing.vn_today().isoformat()
    # Pretend the notice was sent ten days ago: the invoice keeps that date.
    with Session(priced.app.state.engine) as session:
        set_tenant(session, BEBEE)
        notice = session.get(Notice, lotus["id"])
        notice.issued_on = date(2026, 12, 1)
        notice.due_on = date(2026, 12, 10)
        session.commit()
    r = priced.get(f"{API}/notices/{lotus['id']}/invoice.pdf", headers=HEADERS)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert rendered["invoice"][-1]["invoice_date"] == "01/12/2026"
    assert rendered["invoice"][-1]["due_date"] == "10/12/2026"
    assert _notices(priced)[lotus["notice_number"]]["due_date"] == "2026-12-10"


def test_1_1_vietnam_date_not_utc() -> None:
    # 23:30 UTC on 30 Nov is already 1 Dec in Vietnam.
    assert billing.vn_date(datetime(2026, 11, 30, 23, 30, tzinfo=UTC)) == date(2026, 12, 1)


def test_1_2_pdfs_can_be_downloaded(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    for kind in ("invoice", "vehicle-list"):
        r = priced.get(f"{API}/notices/{lotus['id']}/{kind}.pdf?download=true", headers=HEADERS)
        assert r.status_code == 200, r.text
        assert r.content.startswith(b"%PDF")
        assert r.headers["content-disposition"].startswith("attachment;")


def test_1_3_vehicle_list_comes_from_the_notice_not_parking(priced: TestClient, rendered) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    lines = _detail(priced, lotus["id"])["lines"]
    parking = [line for line in lines if line["line_type"] == "allocation"]
    assert len(parking) >= 2
    # Delete one parking line by hand: the vehicle list must lose it too.
    assert _edit(
        priced, lotus["id"], [{"id": parking[0]["id"], "amount": 0, "delete": True}]
    ).is_success
    assert priced.get(f"{API}/notices/{lotus['id']}/vehicle-list.pdf", headers=HEADERS).is_success
    plates = [row.plate for row in rendered["list"][-1]["rows"]]
    assert parking[1]["details"]["plate"] in plates
    assert parking[0]["details"]["plate"] not in plates
    assert len(plates) == len(parking) - 1


def test_1_4_card_status_is_the_frozen_one(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    line = next(x for x in _detail(priced, lotus["id"])["lines"] if x["line_type"] == "allocation")
    assert "card_status" in line["details"]


def test_1_5_and_1_6_invoice_groups_by_price_and_one_vat_row_per_rate() -> None:
    def line(amount: int, rate: str, vat: int, unit: str = "full_month") -> NoticeLine:
        return NoticeLine(
            line_type="allocation",
            vehicle_type="scooter",
            billing_unit=unit,
            amount=amount,
            vat_rate=rate,
            vat_amount=vat,
            total=amount + vat,
        )

    lines, totals = billing._build_invoice_lines_from_notice(
        [line(250000, "0.10", 25000), line(200000, "0.08", 16000), line(250000, "0.10", 25000)],
        2026,
        11,
    )
    # Two groups: 2 x 250,000 at 10% and 1 x 200,000 at 8%; each qty x unit = amount.
    assert sorted((q, u, p) for _, q, u, p, *_ in lines) == [(1, 200000, 8), (2, 250000, 10)]
    for _, qty, unit, _, amount, _, _ in lines:
        assert qty * unit == amount
    assert totals["vat_by_rate"] == {8: 16000, 10: 50000}
    # A 0% notice no longer prints its VAT under 10%.
    _, zero = billing._build_invoice_lines_from_notice([line(250000, "0", 0)], 2026, 11)
    assert zero["vat_by_rate"] == {0: 0}


def test_1_7_card_fee_text_is_vietnamese_on_the_invoice() -> None:
    desc = billing.card_fee_description("lost", "0001", "0101")
    assert billing._vietnamese_part(desc) == "Phí cấp lại thẻ xe (mất thẻ): 0001 → 0101"
    # A line made before the bilingual text is put in Vietnamese too.
    assert billing._vietnamese_part("Lost/damaged card: A → B").startswith("Phí cấp lại thẻ xe")


def test_card_fees_are_one_invoice_line() -> None:
    from types import SimpleNamespace as Line

    def fee(code: str) -> Line:
        return Line(
            line_type="card_fee",
            description=billing.card_fee_description("lost", code, "0999"),
            vehicle_type=None,
            billing_unit=None,
            amount=120_000,
            vat_rate=Decimal("0.10"),
            vat_amount=12_000,
            total=132_000,
        )

    invoice, totals = billing._build_invoice_lines_from_notice(
        [fee("0001"), fee("0002"), fee("0003")], 2026, 12
    )
    assert invoice == [("Phí cấp lại thẻ xe", 3, 120_000, 10, 360_000, 36_000, 396_000)]
    assert totals["total"] == 396_000


def test_1_8_1_9_1_11_invoice_shows_number_whole_vnd_and_the_15th_rule() -> None:
    import inspect

    from deeco.modules.billing import invoice_pdf

    source = inspect.getsource(invoice_pdf.render_payment_request_pdf)
    assert "Notice No." in source
    assert invoice_pdf._money_vnd(250000) == "250.000 VND"
    rules = " ".join(invoice_pdf.RULES)
    assert "từ ngày 15 trở đi" in rules and "sau ngày 15 của tháng được tính 0,5" not in rules


def test_1_10_email_states_the_due_date(priced: TestClient, mailbox: FakeMailbox) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    sent = _approve_and_send(priced, lotus["id"])
    body = mailbox.sent[-1][2].body
    due = date.fromisoformat(sent["due_date"])
    assert f"Hạn thanh toán: **{due:%d/%m/%Y}**" in body
    assert f"Payment due: **{due:%d/%m/%Y}**" in body


# --- 2. Excel export -------------------------------------------------------------------------


def _export(client: TestClient) -> list[list]:
    r = client.get(f"{API}/notices/export", params={"year": 2026, "month": 11}, headers=HEADERS)
    assert r.status_code == 200, r.text
    ws = load_workbook(BytesIO(r.content), data_only=True).worksheets[0]
    return [list(row) for row in ws.iter_rows(values_only=True)]


def test_2_1_to_2_4_export_follows_the_notices(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    line = next(x for x in _detail(priced, lotus["id"])["lines"] if x["line_type"] == "allocation")
    # Hand edit: the export shows the edited amount, not today's rate.
    assert _edit(
        priced, lotus["id"], [{"id": line["id"], "amount": 111000, "vat_percent": 10}]
    ).is_success
    assert _edit(
        priced,
        lotus["id"],
        [{"line_type": "other", "description": "Cleaning / Vệ sinh", "amount": 50000}],
    ).is_success
    rows = _export(priced)
    header = rows[2]
    assert header[1] == "Số phiếu" and header[2] == "Trạng thái" and header[19] == "Đã thanh toán"
    assert header[17] == "Thuế (10%)"
    data = [r for r in rows[4:] if isinstance(r[0], int)]
    lotus_rows = [r for r in data if r[1] == lotus["notice_number"]]
    assert any(r[15] == 111000 and r[20] == "Điều chỉnh thủ công" for r in lotus_rows)
    assert any(r[4] == "Phí khác" and r[15] == 50000 for r in lotus_rows)
    total = next(r for r in rows if r[0] == "TỔNG")
    assert total[18] == sum(r[18] for r in data)


def test_2_5_dead_monthly_pdf_is_gone() -> None:
    assert not hasattr(billing, "export_monthly_list_pdf")
    assert not hasattr(billing, "_build_invoice_lines")


# --- 3. Resend -------------------------------------------------------------------------------


def test_3_2_resend_refuses_a_bad_address(priced: TestClient, mailbox) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    r = priced.post(
        f"{API}/notices/{lotus['id']}/resend", json={"to": ["not-an-email"]}, headers=HEADERS
    )
    assert r.status_code == 422


def test_3_1_failed_resend_stays_in_the_history(priced: TestClient, mailbox: FakeMailbox) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    from deeco.modules.channels.adapters import SendError

    mailbox.fail_next = SendError("mailbox down")
    r = priced.post(f"{API}/notices/{lotus['id']}/resend", json={}, headers=HEADERS)
    assert r.status_code == 422
    sends = priced.get(f"{API}/notices/{lotus['id']}/sends", headers=HEADERS).json()
    assert [s["kind"] for s in sends] == ["original", "resend"]
    assert sends[-1]["status"] == "failed"


def test_3_3_and_6_6_resend_attaches_the_same_invoice_and_counts_in_the_quota(
    priced: TestClient, mailbox: FakeMailbox, rendered
) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    assert priced.post(f"{API}/notices/{lotus['id']}/resend", json={}, headers=HEADERS).is_success
    first, again = rendered["invoice"][-2:]
    assert first == again
    assert [a.filename for a in mailbox.sent[-1][2].attachments] == [
        a.filename for a in mailbox.sent[-2][2].attachments
    ]
    with Session(priced.app.state.engine) as session:
        assert billing.send_quota(session, BEBEE, 10).sent_last_24h == 2


# --- 4. Sync, out of sync, corrections -------------------------------------------------------


def test_4_1_a_sent_notice_that_matches_is_not_out_of_sync(priced: TestClient, mailbox) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    r = priced.get(
        f"{API}/notices/out-of-sync", params={"year": 2026, "month": 11}, headers=HEADERS
    )
    assert r.json() == {"out_of_sync": [], "hand_edited": []}


def test_4_1_and_4_2_hand_edited_notice_is_left_alone(priced: TestClient, mailbox) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    line = next(x for x in _detail(priced, lotus["id"])["lines"] if x["line_type"] == "allocation")
    assert _edit(priced, lotus["id"], [{"id": line["id"], "amount": 200000}]).is_success
    _approve_and_send(priced, lotus["id"])
    drift = priced.get(
        f"{API}/notices/out-of-sync", params={"year": 2026, "month": 11}, headers=HEADERS
    ).json()
    assert drift == {"out_of_sync": [], "hand_edited": [lotus["id"]]}
    # Nothing changed in parking: the hand-set line is kept, so there is nothing to correct.
    r = priced.post(f"{API}/notices/sync-from-parking", json=NOVEMBER, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["corrections_created"] == 0 and r.json()["unchanged"] == 1


def test_sync_corrects_a_hand_edited_notice_from_its_latest_version(
    priced: TestClient, mailbox
) -> None:
    """A sent notice edited by hand gets a correction made from its latest version: the
    hand-set line keeps staff's amount, the other lines follow today's rates, and the
    preview says so before Sync runs (BeBee, 13 Dec 2026)."""
    _generate(priced)
    lotus = _lotus(priced)
    lines = [x for x in _detail(priced, lotus["id"])["lines"] if x["line_type"] == "allocation"]
    hand, other = lines[0], lines[1]
    assert _edit(priced, lotus["id"], [{"id": hand["id"], "amount": 200000}]).is_success
    _approve_and_send(priced, lotus["id"])
    r = priced.put(
        f"{API}/rate-cards",
        json={
            "vehicle_type": other["vehicle_type"],
            "billing_unit": other["billing_unit"],
            "amount": int(other["amount"]) + 5000,
        },
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text

    preview = priced.get(
        f"{API}/notices/sync-preview", params={"year": 2026, "month": 11}, headers=HEADERS
    ).json()
    item = next(n for n in preview["notices"] if n["notice_id"] == lotus["id"])
    assert item["action"] == "new_correction" and item["hand_edited"] is True
    assert item["kept_hand_set"] == 1
    assert any(c["kind"] == "changed" for c in item["changes"])
    assert _detail(priced, lotus["id"])["status"] == "sent"  # the preview changes nothing

    r = priced.post(f"{API}/notices/sync-from-parking", json=NOVEMBER, headers=HEADERS)
    assert r.json()["corrections_created"] >= 1
    correction = next(
        n
        for n in priced.get(
            f"{API}/notices", params={"year": 2026, "month": 11}, headers=HEADERS
        ).json()
        if n.get("corrects_notice_id") == lotus["id"]
    )
    new_lines = _detail(priced, correction["id"])["lines"]
    kept = next(x for x in new_lines if x["details"].get("manual"))
    assert int(kept["amount"]) == 200000
    remade = next(
        x
        for x in new_lines
        if x["details"].get("allocation_id") == other["details"]["allocation_id"]
    )
    assert int(remade["amount"]) == int(other["amount"]) + 5000


def test_4_2_sync_keeps_staffs_own_correction(priced: TestClient, mailbox) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    correction = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS).json()
    line = next(x for x in correction["lines"] if x["line_type"] == "allocation")
    assert _edit(priced, correction["id"], [{"id": line["id"], "amount": 1000}]).is_success
    # Parking changes, so the original no longer matches; the sync must not wipe the edit.
    with Session(priced.app.state.engine) as session:
        set_tenant(session, BEBEE)
        session.execute(
            NoticeLine.__table__.update()
            .where(NoticeLine.notice_id == lotus["id"])
            .values(amount=1, vat_amount=0, total=1)
        )
        session.commit()
    r = priced.post(f"{API}/notices/sync-from-parking", json=NOVEMBER, headers=HEADERS).json()
    assert r["skipped_manual"] == 1
    kept = _detail(priced, correction["id"])
    assert any(int(x["amount"]) == 1000 for x in kept["lines"])
    assert kept["notice_number"] == f"{lotus['notice_number']}-C1"


def test_4_3_4_4_and_4_5_correction_links(priced: TestClient, mailbox) -> None:
    settings = priced.app.state.settings
    settings.billing_accounting_emails = "dev@example.com"
    settings.billing_correction_self_approval = True
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    assert priced.post(
        f"{API}/notices/{lotus['id']}/paid", json={"paid_on": "2026-12-05"}, headers=HEADERS
    ).is_success
    original_lines = _detail(priced, lotus["id"])["lines"]
    correction = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS).json()
    # 4.5: the copy keeps what each line was made from.
    assert [x["details"] for x in correction["lines"]] == [x["details"] for x in original_lines]
    assert [x["source_id"] for x in correction["lines"]] == [x["source_id"] for x in original_lines]
    # 4.4: the correction shows the old total and that it was paid.
    assert correction["replaces_notice_number"] == lotus["notice_number"]
    assert correction["replaces_paid_at"] == "2026-12-05"
    line = correction["lines"][0]
    assert _edit(priced, correction["id"], [{"id": line["id"], "amount": 100000}]).is_success
    r = priced.post(f"{API}/corrections/{correction['id']}/approve", headers=HEADERS)
    assert r.status_code == 200, r.text
    # 4.3: the old notice says its replacement is not sent yet.
    old = _notices(priced)[lotus["notice_number"]]
    assert old["status"] == "superseded" and old["replacement_sent"] is False


def test_4_8_accounting_may_approve_a_correction_that_charges_the_same(
    priced: TestClient, mailbox
) -> None:
    """The latest correction is accounting's to make right: approving it is their decision,
    even when it charges what the notice it replaces did (BeBee, 13 Dec 2026)."""
    settings = priced.app.state.settings
    settings.billing_accounting_emails = "dev@example.com"
    settings.billing_correction_self_approval = True
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    correction = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS).json()
    r = priced.post(f"{API}/corrections/{correction['id']}/approve", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert _notices(priced)[lotus["notice_number"]]["status"] == "superseded"


def test_an_approved_correction_edited_again_is_approved_again(priced: TestClient, mailbox) -> None:
    """Editing an approved correction sends it back for approval; it is still the notice
    in force once approved again (not refused as "already replaced")."""
    settings = priced.app.state.settings
    settings.billing_accounting_emails = "dev@example.com"
    settings.billing_correction_self_approval = True
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    correction = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS).json()
    assert priced.post(f"{API}/corrections/{correction['id']}/approve", headers=HEADERS).is_success
    line = correction["lines"][0]
    assert _edit(
        priced, correction["id"], [{"id": line["id"], "amount": int(line["amount"]) + 1000}]
    ).is_success
    assert _detail(priced, correction["id"])["status"] == "proposed"
    r = priced.post(f"{API}/corrections/{correction['id']}/approve", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert _detail(priced, correction["id"])["status"] == "approved"


def test_saving_with_nothing_changed_keeps_the_approval(priced: TestClient) -> None:
    """Save with no change leaves the notice as it was: not hand-edited, still approved."""
    _generate(priced)
    lotus = _lotus(priced)
    assert priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS).is_success
    lines = _detail(priced, lotus["id"])["lines"]
    payload = [
        {"id": x["id"], "description": x["description"], "amount": int(x["amount"])} for x in lines
    ]
    assert _edit(priced, lotus["id"], payload).is_success
    after = _detail(priced, lotus["id"])
    assert after["status"] == "approved" and after["manually_adjusted"] is False


def test_a_new_vat_rate_marks_the_line_hand_set(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    line = next(x for x in _detail(priced, lotus["id"])["lines"] if x["line_type"] == "allocation")
    assert _edit(
        priced,
        lotus["id"],
        [{"id": line["id"], "amount": int(line["amount"]), "vat_percent": 0}],
    ).is_success
    after = next(x for x in _detail(priced, lotus["id"])["lines"] if x["id"] == line["id"])
    assert after["details"]["manual"] is True


def test_older_parking_lines_are_matched_by_plate() -> None:
    """Lines made before they kept their allocation: a hand-set one takes the place of
    today's line for the same plate, and a deleted one is not made again."""
    from types import SimpleNamespace as Line

    def row(text: str, **details) -> Line:
        return Line(
            line_type="allocation", description=text, details=details, source_id=None, position=0
        )

    old_set = row("59-X2 107.53 (An) · B3-01", manual=True)
    fresh = [
        row("59-X2 107.53 (An) · B3-01", allocation_id="a1"),
        row("51A-747.89 (Quân) · S2-06", allocation_id="a2"),
    ]
    plan = billing._plan_around_hand_edits([old_set], fresh, set())
    assert [(k, x.description[:5]) for k, x in plan] == [("kept", "59-X2"), ("new", "51A-7")]
    plan = billing._plan_around_hand_edits([], fresh, {"plate:51A74789"})
    assert [x.description[:5] for _, x in plan] == ["59-X2"]


def test_a_hand_set_line_whose_vehicle_left_is_an_orphan() -> None:
    from types import SimpleNamespace as Line

    kept = Line(
        line_type="allocation",
        description="59-X2 107.53 (An)",
        details={"manual": True, "allocation_id": "gone"},
        source_id=None,
        position=0,
    )
    plan = billing._plan_around_hand_edits([kept], [], set())
    assert plan == [("orphan", kept)]


def test_4_6_recheck_catches_a_full_month_charged_for_a_half(priced: TestClient) -> None:
    _generate(priced)
    with Session(priced.app.state.engine) as session:
        set_tenant(session, BEBEE)
        # A full-month line whose space really started on the 20th: it should be half.
        half = session.scalars(
            select(NoticeLine).where(NoticeLine.billing_unit == "full_month")
        ).first()
        half.details = {**half.details, "start_date": "2026-11-20", "end_date": None}
        session.commit()
        result = billing.recheck_notice(session, BEBEE, half.notice_id)
    assert result.outcome == "mismatch"
    wrong = next(c for c in result.differing_lines if c.line_id == half.id)
    assert wrong.computed_billing_unit == "half_month"


def test_4_7_correction_of_a_correction_is_numbered_from_the_root(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    with Session(priced.app.state.engine) as session:
        set_tenant(session, BEBEE)
        c1 = Notice(notice_number=f"{lotus['notice_number']}-C1")
        assert billing._correction_number(session, BEBEE, c1) == f"{lotus['notice_number']}-C1"
        root = session.get(Notice, lotus["id"])
        root_number = root.notice_number
        root.notice_number = f"{root_number}-C1"
        session.flush()
        assert billing._correction_number(session, BEBEE, root) == f"{root_number}-C2"
        session.rollback()


# --- 5. Hand edits ---------------------------------------------------------------------------


def test_5_2_editing_an_approved_notice_sends_it_back_for_approval(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    assert priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS).is_success
    line = _detail(priced, lotus["id"])["lines"][0]
    r = _edit(
        priced,
        lotus["id"],
        [
            {
                "id": line["id"],
                "line_type": line["line_type"],
                "vehicle_type": line["vehicle_type"],
                "billing_unit": line["billing_unit"],
                "amount": 1000,
            }
        ],
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "draft" and r.json()["approved_by"] is None


def test_5_3_edit_without_vat_keeps_the_lines_rate(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    line = next(x for x in _detail(priced, lotus["id"])["lines"] if x["line_type"] == "allocation")
    assert _edit(
        priced,
        lotus["id"],
        [
            {
                "id": line["id"],
                "amount": 100000,
                "vat_percent": 0,
            }
        ],
    ).is_success
    assert _edit(
        priced,
        lotus["id"],
        [
            {
                "id": line["id"],
                "amount": 120000,
            }
        ],
    ).is_success
    edited = next(x for x in _detail(priced, lotus["id"])["lines"] if x["id"] == line["id"])
    assert float(edited["vat_rate"]) == 0 and int(edited["total"]) == 120000
    assert edited["details"]["manual"] is True


@pytest.mark.parametrize(
    "bad",
    [
        {"line_type": "allocation", "description": "x", "amount": 1},  # no vehicle type
        {"line_type": "other", "vehicle_type": "car", "description": "x", "amount": 1},
        {"line_type": "credit", "description": "x", "amount": 1},
        {"line_type": "other", "description": "x", "amount": -5},
        {"line_type": "other", "description": " ", "amount": 5},
        {"line_type": "other", "description": "x", "amount": 5, "vat_percent": 150},
    ],
)
def test_5_4_and_5_5_bad_lines_are_refused(priced: TestClient, bad: dict) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    assert _edit(priced, lotus["id"], [bad]).status_code == 422


def test_5_4_any_kind_of_line_can_be_added(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    r = _edit(
        priced,
        lotus["id"],
        [
            {
                "line_type": "allocation",
                "vehicle_type": "car",
                "billing_unit": "half_month",
                "description": "51A-000.00 (Khách)",
                "amount": 600000,
            },
            {"line_type": "other", "description": "Cleaning / Vệ sinh", "amount": 50000},
            {"line_type": "office_service", "description": "Extra / Phụ phí", "amount": 10000},
        ],
    )
    assert r.status_code == 200, r.text
    added = r.json()["lines"][-3:]
    assert [x["line_type"] for x in added] == ["allocation", "other", "office_service"]


# --- 6. Other --------------------------------------------------------------------------------


def test_6_1_numbers_ignore_corrections_and_never_repeat(priced: TestClient) -> None:
    notices = _generate(priced)
    numbers = sorted(notices)
    with Session(priced.app.state.engine) as session:
        set_tenant(session, BEBEE)
        root = session.get(Notice, notices[numbers[0]]["id"])
        session.add(
            Notice(
                tenant_id=BEBEE,
                company_id=root.company_id,
                period_year=2026,
                period_month=11,
                notice_number=f"{numbers[0]}-C1",
                status="proposed",
                corrects_notice_id=root.id,
                input_snapshot={},
            )
        )
        session.flush()
        last = int(numbers[-1].rsplit("-", 1)[1])
        assert (
            billing._next_notice_number(session, BEBEE, 2026, 11) == f"BEE-2026-11-{last + 1:03d}"
        )
        session.rollback()


def test_6_2_lines_keep_their_order(priced: TestClient) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    first = [x["id"] for x in _detail(priced, lotus["id"])["lines"]]
    assert first == [x["id"] for x in _detail(priced, lotus["id"])["lines"]]
    with Session(priced.app.state.engine) as session:
        positions = session.scalars(
            select(NoticeLine.position)
            .where(NoticeLine.notice_id == lotus["id"])
            .order_by(NoticeLine.position)
        ).all()
    assert positions == list(range(1, len(positions) + 1))


def test_6_5_overdue(priced: TestClient, mailbox) -> None:
    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    assert _notices(priced)[lotus["notice_number"]]["overdue"] is False
    with Session(priced.app.state.engine) as session:
        set_tenant(session, BEBEE)
        notice = session.get(Notice, lotus["id"])
        notice.due_on = billing.vn_today() - timedelta(days=1)
        session.commit()
    assert _notices(priced)[lotus["notice_number"]]["overdue"] is True


def test_saving_unchanged_lines_does_not_mark_them_hand_set(priced: TestClient) -> None:
    """Save sends every line; only one whose amount changed becomes hand-set (manual)."""
    _generate(priced)
    lotus = _lotus(priced)
    lines = _detail(priced, lotus["id"])["lines"]
    first = lines[0]
    payload = [
        {
            "id": x["id"],
            "description": x["description"],
            "amount": int(x["amount"]) + (1000 if x["id"] == first["id"] else 0),
            "vat_percent": round(float(x["vat_rate"]) * 100),
        }
        for x in lines
    ]
    assert _edit(priced, lotus["id"], payload).is_success
    after = {x["id"]: x for x in _detail(priced, lotus["id"])["lines"]}
    assert first["line_type"] == "allocation"
    assert after[first["id"]]["details"]["manual"] is True
    assert not any((x["details"] or {}).get("manual") for i, x in after.items() if i != first["id"])


def test_parking_lines_at_different_prices_are_one_invoice_row() -> None:
    from types import SimpleNamespace as Line

    def scooter(amount: int, manual: bool) -> Line:
        return Line(
            line_type="allocation",
            description="59-X1 111.11 (A) · S1-01",
            vehicle_type="scooter",
            billing_unit="full_month",
            details={"manual": True} if manual else {},
            amount=amount,
            vat_rate=Decimal("0.10"),
            vat_amount=amount // 10,
            total=amount + amount // 10,
        )

    invoice, _ = billing._build_invoice_lines_from_notice(
        [scooter(250_000, False), scooter(250_000, True), scooter(200_000, True)], 2026, 12
    )
    # One row whatever each line costs: the count and the total, no unit price.
    assert [(line[1], line[2], line[4]) for line in invoice] == [(3, None, 700_000)]


def test_a_notice_with_a_correction_waiting_is_not_sent(priced: TestClient, mailbox) -> None:
    """While a correction of a notice waits for approval, the notice is not sent, resent or
    sent by Send ready (BeBee, 13 Dec 2026)."""
    _generate(priced)
    lotus = _lotus(priced)
    assert priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS).is_success
    # The approved notice no longer matches what it was made from, so the recheck proposes a
    # correction (a hand-made one is only for a sent notice).
    with Session(priced.app.state.engine) as session:
        set_tenant(session, BEBEE)
        session.execute(
            NoticeLine.__table__.update()
            .where(NoticeLine.notice_id == lotus["id"])
            .values(amount=1, vat_amount=0, total=1)
        )
        session.commit()
    correction = priced.post(f"{API}/notices/{lotus['id']}/corrections", headers=HEADERS)
    assert correction.is_success, correction.text

    r = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
    assert r.status_code in (409, 422), r.text
    assert "waiting for approval" in r.text
    batch = priced.post(f"{API}/notices/send-ready", json=NOVEMBER, headers=HEADERS).json()
    assert lotus["id"] not in [n["id"] for n in batch["sent"]]
    assert batch["awaiting_correction"] == 1
    assert _detail(priced, lotus["id"])["status"] == "approved"


def test_the_export_holds_each_notices_latest_version(priced: TestClient, mailbox) -> None:
    """A correction waiting for approval stands in for the notice it corrects; the file of one
    company carries its name (BeBee, 13 Dec 2026)."""
    from urllib.parse import quote

    _generate(priced)
    lotus = _lotus(priced)
    _approve_and_send(priced, lotus["id"])
    correction = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS).json()
    line = next(x for x in correction["lines"] if x["line_type"] == "allocation")
    assert _edit(priced, correction["id"], [{"id": line["id"], "amount": 1000}]).is_success

    params = {"year": 2026, "month": 11, "company_id": lotus["company_id"]}
    r = priced.get(f"{API}/notices/export", params=params, headers=HEADERS)
    assert r.status_code == 200, r.text
    rows = load_workbook(BytesIO(r.content)).active.iter_rows(min_row=5, values_only=True)
    numbers = {row[1] for row in rows if isinstance(row[0], int)}
    assert numbers == {correction["notice_number"]}
    disposition = r.headers["content-disposition"]
    assert quote(f"bang_ke_phi_2026_11_{lotus['company_name']}.xlsx") in disposition

    everyone = priced.get(
        f"{API}/notices/export", params={"year": 2026, "month": 11}, headers=HEADERS
    )
    assert 'filename="bang_ke_phi_2026_11.xlsx"' in everyone.headers["content-disposition"]
