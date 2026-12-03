"""DC-51 manual check: the reply asks which vehicle by itself, the customer answers, done.

Run from backend/ with the database up and migrated, after the seed
(`uv run --locked python -m deeco.modules.parking.seed`):

    uv run --locked python scripts/ask_and_answer_demo.py            # rule-based mock
    uv run --locked python scripts/ask_and_answer_demo.py --live     # real Claude

One Change vehicle email names the new scooter but not the one it replaces. Code adds the
question to the reply and the reply goes out by itself (DC-41; `FakeMailbox` stands in for
Gmail, so nothing really leaves). The request waits in "Needs info". The customer then
answers in the same thread with the plate parked now and the owner's name; the request is
read again, the next reply asks nothing more and goes out too, and Review change finds the
vehicle from the answer. Rows go to the "BeBee (sample data)" tenant; names and plates are
fictional seed data. Never point this at a shared or production database.
"""

import sys
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import auto_reply, drafting, events, labelling, service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.poller import PollSettings, poll_account
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking.service import tenant_today
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

live = "--live" in sys.argv
settings = Settings(mock_llm=not live, auto_send_ai_replies=True)
run = uuid.uuid4().hex[:6]
MAILBOX = f"parking-ask-{run}@bebee.example"
SENDER = "anh@acme.example"
THREAD = f"{run}-thread"
now = datetime.now(UTC).replace(microsecond=0)
today = f"{tenant_today():%d/%m/%Y}"
engine = build_engine(settings.database_url)

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    account = service.create_channel_account(
        session,
        BEBEE_TENANT_ID,
        channel="email",
        external_id=MAILBOX,
        display_name="Demo parking mailbox (ask and answer)",
        secret_ref=None,
        actor="system",
    )

box = FakeMailbox()
created: list[uuid.UUID] = []
events.subscribe(events.RequestCreated, lambda e: created.append(e.request_id))
stops = [
    labelling.register(engine, settings),
    drafting.register(engine, settings),
    auto_reply.register(engine, lambda acct: box, settings),
]


def show(step: str) -> None:
    with Session(engine) as session:
        set_tenant(session, BEBEE_TENANT_ID)
        detail = service.get_request(session, BEBEE_TENANT_ID, created[0])
    print(f"\n=== {step}: #{detail.request_number} {detail.type}, status {detail.status}")


def poll(since: datetime) -> None:
    poll_account(engine, box, account, PollSettings(start_at=since))


try:
    # 1. The customer's first email: the new scooter, but not the one it replaces.
    box.deliver(
        MAILBOX,
        ChannelMessage(
            channel="email",
            external_message_id=f"{run}-1",
            external_thread_id=THREAD,
            direction="in",
            sender_external_id=SENDER,
            sender_name="Nguyễn Văn Anh",
            received_at=now - timedelta(minutes=20),
            subject="Đổi xe",
            body_text=f"Chào BQL, công ty đổi xe sang Honda SH biển 59-K2 333.44 từ ngày {today}.",
            external_ref=f"<{run}-1@acme.example>",
        ),
    )
    poll(now - timedelta(hours=1))
    show("1. First email read; the reply asking which vehicle went out by itself")
    print(box.sent[-1][2].body)

    # 2. The customer answers in the same thread with the full details.
    box.deliver(
        MAILBOX,
        ChannelMessage(
            channel="email",
            external_message_id=f"{run}-2",
            external_thread_id=THREAD,
            direction="in",
            sender_external_id=SENDER,
            sender_name="Nguyễn Văn Anh",
            received_at=now - timedelta(minutes=5),
            subject="Re: Đổi xe",
            body_text=(
                "Dạ, xe được thay là xe máy biển 59-B1 234.56, chủ xe Đặng Hoàng Giang.\n\n"
                "> Để có cơ sở xử lý yêu cầu, kính mong Quý khách vui lòng cung cấp thêm..."
            ),
            is_reply=True,
            external_ref=f"<{run}-2@acme.example>",
            reply_to_refs=[box.sent[-1][3].external_message_id],
        ),
    )
    poll(now - timedelta(minutes=10))
    show("2. The customer answered; the next reply asks nothing more and went out")
    print(box.sent[-1][2].body)
finally:
    for stop in stops:
        stop()

print(f"\nEmails sent to the customer: {len(box.sent)}")
print(f"Review change: /requests?request={created[0]}&review=1")
print(f"AI: {'Claude (live)' if live else 'rule-based mock'}. Tenant: {BEBEE_TENANT_ID}")
print("Open the link on http://localhost:3000 with 'BeBee (sample data)' picked.")
