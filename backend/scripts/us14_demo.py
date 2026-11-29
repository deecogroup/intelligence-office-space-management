"""US-14 (#55) manual check: correct a wrong notice from a fee dispute, at /requests.

Run from backend/ with the database migrated and the seed loaded
(`uv run --locked python -m deeco.modules.parking.seed`):

    uv run --locked python scripts/us14_demo.py

What it sets up for the "BeBee (sample data)" tenant (all data fictional):
1. Rate cards (scooter 250,000 / 125,000; car 1,200,000 / 600,000 VND before VAT).
2. The November 2026 notices; Lotus's notice is approved.
3. A mistake on Lotus's notice: its first scooter line says 300,000 + VAT instead of
   250,000 + VAT, so the recheck (US-13) finds a mismatch.
4. A fee dispute email from Lotus quoting that notice, through the in-memory mailbox
   (`FakeMailbox`) and the real ingest and labelling path.

Then open the request in the staff app and click "Open fee check". To approve as
accounting, start the API with BILLING_ACCOUNTING_EMAILS=dev@example.com (the local dev
user). Never point this at a shared or production database.
"""

import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.billing import service as billing
from deeco.modules.billing.models import NoticeLine
from deeco.modules.billing.schemas import RateCardUpsert
from deeco.modules.channels import events, labelling
from deeco.modules.channels import service as channels
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import Request
from deeco.modules.channels.poller import PollSettings, poll_account
from deeco.modules.channels.schemas import ChannelMessage
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

settings = Settings(mock_llm=True)
engine = build_engine(settings.database_url)
run = uuid.uuid4().hex[:6]
MAILBOX = f"parking-demo-{run}@bebee.example"
now = datetime.now(UTC).replace(microsecond=0)
# Scooter rates come from BeBee's monthly parking list template. The car rates are
# placeholders so the demo runs; the exact figure is not confirmed yet (ask Vy Phan).
RATES = [
    ("scooter", "full_month", 250000),
    ("scooter", "half_month", 125000),
    ("car", "full_month", 1200000),
    ("car", "half_month", 600000),
]

# Steps 1 to 3: rates, the November notices, Lotus's notice approved and made wrong.
with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    for vehicle_type, unit, amount in RATES:
        billing.upsert_rate_card(
            session,
            BEBEE_TENANT_ID,
            RateCardUpsert(vehicle_type=vehicle_type, billing_unit=unit, amount=Decimal(amount)),
        )
    billing.generate_notices(session, BEBEE_TENANT_ID, 2026, 11, actor="system")
    session.commit()
    lotus = next(
        n
        for n in billing.list_notices(session, BEBEE_TENANT_ID, year=2026, month=11)
        if n.email_to and "lotus" in n.email_to and n.status in ("draft", "approved", "sent")
    )
    if lotus.status == "draft":
        billing.approve_notice(session, BEBEE_TENANT_ID, lotus.id, approved_by="system")
    # The mistake: the first line charges 300,000 + 30,000 VAT.
    first = session.scalars(
        select(NoticeLine).where(NoticeLine.notice_id == lotus.id).order_by(NoticeLine.id)
    ).first()
    session.execute(
        update(NoticeLine)
        .where(NoticeLine.id == first.id)
        .values(amount=Decimal(300000), vat_amount=Decimal(30000), total=Decimal(330000))
    )
    account = channels.create_channel_account(
        session,
        BEBEE_TENANT_ID,
        channel="email",
        external_id=MAILBOX,
        display_name="Demo parking mailbox",
        secret_ref=None,
        actor="system",
    )
    session.commit()

# Step 4: the fee dispute email, through ingest and the mock AI labelling.
box = FakeMailbox()
box.deliver(
    MAILBOX,
    ChannelMessage(
        channel="email",
        external_message_id=f"{run}-dispute",
        external_thread_id=f"{run}-thread",
        direction="in",
        sender_external_id="chi@lotus.example",
        sender_name="Lê Minh Chi",
        received_at=now - timedelta(minutes=5),
        subject=f"Khiếu nại thông báo phí {lotus.notice_number}",
        body_text=(
            f"Chào BeBee, thông báo phí {lotus.notice_number} tháng 11 tính sai: "
            "một xe máy bị tính 330.000 thay vì 275.000. Nhờ kiểm tra lại giúp."
        ),
    ),
)
created: list[uuid.UUID] = []
events.subscribe(events.RequestCreated, lambda e: created.append(e.request_id))
unsubscribe = labelling.register(engine, settings)
try:
    poll_account(engine, box, account, PollSettings(start_at=now - timedelta(hours=1)))
finally:
    unsubscribe()

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    request = session.get(Request, created[0])
    # The mock AI only reads notice numbers like TB-1234; real Claude reads BEE-... too.
    # Fill the number in, as Claude would, so the Fee check finds the notice.
    extracted = dict(request.extracted or {})
    extracted["notice_number"] = lotus.notice_number
    request.extracted = extracted
    session.commit()
    print(f"Notice {lotus.notice_number} (Lotus, November 2026) now has a wrong line.")
    print(f"Fee dispute request #{request.request_number}, type {request.type}.")
print("Open /requests, pick 'BeBee (sample data)', open the request, then 'Open fee check'.")
engine.dispose()
