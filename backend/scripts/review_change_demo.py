"""US-10 to US-12 manual check: the Review change screen finds the vehicle a change is about.

Run from backend/ with the database up and migrated, after the seed
(`uv run --locked python -m deeco.modules.parking.seed`):

    uv run --locked python scripts/review_change_demo.py            # rule-based mock
    uv run --locked python scripts/review_change_demo.py --live     # real Claude
    uv run --locked python scripts/review_change_demo.py --live --multi   # several vehicles

The in-memory mailbox (`FakeMailbox`) stands in for Gmail; ingest, sender match, labelling
and drafting are the real code. Nothing is sent. Rows go to the "BeBee (sample data)"
tenant; every email is from Nguyễn Văn Anh, Acme's administrator, and Acme has four parked
vehicles (C1-001 51A-123.45 Anh, C1-002 51G-678.90 Bình, S1-001 59-B1 234.56 Giang,
S1-004 59-E4 567.89 Linh). For each type of change, one email names the plate parked now,
one names the vehicle owner and one names neither (the screen warns and offers "Ask the
customer in the reply"). All names and plates are fictional seed data. Never point this at
a shared or production database.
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
# The AI's reply goes out by itself, as in the worker (DC-41): staff only approve the change.
settings = Settings(mock_llm=not live, auto_send_ai_replies=True)
run = uuid.uuid4().hex[:6]
MAILBOX = f"parking-demo-{run}@bebee.example"
SENDER = "anh@acme.example"
now = datetime.now(UTC).replace(microsecond=0)
today = f"{tenant_today():%d/%m/%Y}"
later = f"{tenant_today() + timedelta(days=14):%d/%m/%Y}"
end = f"{tenant_today() + timedelta(days=28):%d/%m/%Y}"
engine = build_engine(settings.database_url)

# (expected type, what the screen should find, subject, body). The new plate is written
# before the old one: the rule-based mock reads the first plate as the new vehicle.
EMAILS = [
    (
        "change_vehicle",
        "plate → S1-001 Giang",
        "Đổi xe",
        f"Chào BQL, đổi xe sang Honda Vision biển 59-K2 111.22 từ ngày {today}, "
        "thay cho xe biển 59-B1 234.56. Cảm ơn.",
    ),
    (
        "change_vehicle",
        "owner → C1-002 Bình",
        "Đổi xe ô tô",
        f"Chào BQL, đổi xe ô tô sang Toyota Vios biển 51K-222.33 từ ngày {today}.\n"
        "Chủ xe: Trần Thị Bình",
    ),
    (
        "change_vehicle",
        "neither → warning",
        "Đổi xe",
        f"Chào BQL, công ty đổi xe sang Honda SH biển 59-K2 333.44 từ ngày {today}.",
    ),
    (
        "adjust_space",
        "plate → C1-002 Bình",
        "Điều chỉnh chỗ",
        f"Chào BQL, điều chỉnh chỗ của xe 51G-678.90 sang chỗ xe máy từ ngày {later}.",
    ),
    (
        "adjust_space",
        "owner → C1-001 Anh",
        "Move a space",
        f"Hello, please move this space to a scooter space from {later}.\nOwner: Nguyen Van Anh",
    ),
    (
        "adjust_space",
        "neither → warning",
        "Adjust our space",
        f"Hello, we would like to adjust one of our spaces from {later}.",
    ),
    (
        "cancel_space",
        "plate → C1-001 Anh",
        "Hủy chỗ",
        f"Chào BQL, hủy chỗ gửi xe biển 51A-123.45 từ ngày {end}.",
    ),
    (
        "cancel_space",
        "owner → S1-004 Linh",
        "Ngưng gửi xe",
        f"Chào BQL, ngưng gửi xe từ ngày {end}.\nChủ xe: Ngô Thùy Linh",
    ),
    (
        "cancel_space",
        "neither → warning",
        "Hủy một chỗ",
        f"Chào BQL, công ty muốn hủy một chỗ gửi xe máy từ ngày {end}.",
    ),
]

# --multi: one email per type that names several vehicles (the rule-based mock reads only
# one vehicle, so run these with --live).
MULTI = [
    (
        "change_vehicle",
        "two vehicles named",
        "Đổi 2 xe máy",
        f"Chào BQL, công ty đổi 2 xe máy từ ngày {today}:\n"
        "- Xe 59-B1 234.56 (Đặng Hoàng Giang) đổi sang Honda Vision biển 59-K2 111.22\n"
        "- Xe 59-E4 567.89 (Ngô Thùy Linh) đổi sang Yamaha Janus biển 59-K5 555.66\n"
        "Cảm ơn.",
    ),
    (
        "adjust_space",
        "two vehicles named",
        "Chuyển 2 chỗ ô tô sang xe máy",
        f"Chào BQL, từ ngày {later} công ty chuyển 2 chỗ ô tô của xe 51A-123.45 và "
        "51G-678.90 sang chỗ xe máy.",
    ),
    (
        "cancel_space",
        "two vehicles named",
        "Hủy 2 chỗ gửi xe",
        f"Chào BQL, công ty hủy chỗ gửi xe của 2 xe sau từ ngày {end}:\n"
        "- 51A-123.45 (Nguyễn Văn Anh)\n- 59-B1 234.56 (Đặng Hoàng Giang)",
    ),
]
if "--multi" in sys.argv:
    EMAILS = MULTI

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    account = service.create_channel_account(
        session,
        BEBEE_TENANT_ID,
        channel="email",
        external_id=MAILBOX,
        display_name="Demo parking mailbox (Review change)",
        secret_ref=None,
        actor="system",
    )

box = FakeMailbox()
for n, (_, _, subject, body) in enumerate(EMAILS):
    box.deliver(
        MAILBOX,
        ChannelMessage(
            channel="email",
            external_message_id=f"{run}-{n}",
            external_thread_id=f"{run}-thread-{n}",
            direction="in",
            sender_external_id=SENDER,
            sender_name="Nguyễn Văn Anh",
            received_at=now - timedelta(minutes=30 - n),
            subject=subject,
            body_text=body,
        ),
    )

created: list[uuid.UUID] = []
events.subscribe(events.RequestCreated, lambda e: created.append(e.request_id))
stops = [
    labelling.register(engine, settings),
    drafting.register(engine, settings),
    auto_reply.register(engine, lambda acct: box, settings),
]
try:
    print(
        "Poll:", poll_account(engine, box, account, PollSettings(start_at=now - timedelta(hours=1)))
    )
finally:
    for stop in stops:
        stop()

print()
with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    for request_id, (expected, finds, _, _) in zip(created, EMAILS, strict=True):
        detail = service.get_request(session, BEBEE_TENANT_ID, request_id)
        flag = "" if detail.type == expected else f"  (labelled {detail.type}, expected {expected})"
        print(
            f"#{detail.request_number:<4} {expected:<15} {finds:<22} "
            f"/requests?request={request_id}&review=1{flag}"
        )
print(f"\nAI: {'Claude (live)' if live else 'rule-based mock'}. Tenant: {BEBEE_TENANT_ID}")
print("Open the links on http://localhost:3000 with 'BeBee (sample data)' picked.")
