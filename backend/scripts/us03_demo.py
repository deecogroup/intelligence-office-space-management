"""US-03 (#44) manual check: sample emails are labelled and their details shown at /requests.

Run from backend/ with the database up (`docker compose up -d --wait db`) and migrated:

    uv run --locked python scripts/us03_demo.py            # rule-based mock, no key needed
    uv run --locked python scripts/us03_demo.py --live     # real Claude, needs ANTHROPIC_API_KEY

The in-memory mailbox (`FakeMailbox`) stands in for Gmail; everything after it (ingest,
labelling, checks, storage) is the real code. Rows go to the "BeBee (sample data)" tenant
the frontend tenant picker shows. Open a request to see its type and details, relabel it,
and export the corrections. The mock labels with simple keyword rules, so some labels are
wrong, which is material for a relabel. All names, plates and addresses are fictional.
Never point this at a shared or production database.
"""

import sys
import uuid
from datetime import UTC, datetime, timedelta

from demo_senders import ensure_demo_members
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, labelling, service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.poller import PollSettings, poll_account
from deeco.modules.channels.schemas import ChannelMessage
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

live = "--live" in sys.argv
settings = Settings(mock_llm=not live)
run = uuid.uuid4().hex[:6]
MAILBOX = f"parking-demo-{run}@bebee.example"
now = datetime.now(UTC).replace(microsecond=0)
engine = build_engine(settings.database_url)

EMAILS = [
    (
        "Đăng ký chỗ đậu xe máy",
        "Chào BeBee, em muốn đăng ký chỗ gửi xe máy biển 59-X1 234.56 từ ngày 15/12/2026.",
    ),
    (
        "Scooter parking space",
        "Hello, I would like a parking space for my scooter, plate 59-X1 345.67, from 20/12/2026.",
    ),
    ("Hủy chỗ đậu ô tô", "Công ty mình xin hủy 1 chỗ ô tô của xe 51F-135.79 từ ngày 31/12/2026."),
    (
        "Khiếu nại phí tháng 11",
        "Thông báo phí số TB-2026-1101 tính 3 chỗ ô tô nhưng công ty mình chỉ dùng 2 chỗ.",
    ),
    ("Lost parking card", "I lost my parking card yesterday. My car plate is 30E-998.87."),
    ("Đăng ký chỗ", "Đăng ký chỗ xe máy từ ngày 03/04 giúp mình."),
    ("Weather today", "Looks like heavy rain this afternoon, stay safe everyone."),
]

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    # US-02: only Directory members are labelled, so the demo senders are members.
    ensure_demo_members(
        session, BEBEE_TENANT_ID, [f"customer{n}@tenant-co.example" for n in range(len(EMAILS))]
    )
    account = service.create_channel_account(
        session,
        BEBEE_TENANT_ID,
        channel="email",
        external_id=MAILBOX,
        display_name="Demo parking mailbox",
        secret_ref=None,
        actor="system",
    )

box = FakeMailbox()
for n, (subject, body) in enumerate(EMAILS):
    box.deliver(
        MAILBOX,
        ChannelMessage(
            channel="email",
            external_message_id=f"{run}-{n}",
            external_thread_id=f"{run}-thread-{n}",
            direction="in",
            sender_external_id=f"customer{n}@tenant-co.example",
            sender_name=f"Demo customer {n}",
            received_at=now - timedelta(minutes=30 - n),
            subject=subject,
            body_text=body,
        ),
    )

created: list[uuid.UUID] = []
events.subscribe(events.RequestCreated, lambda e: created.append(e.request_id))
unsubscribe = labelling.register(engine, settings)
try:
    print(
        "Poll:", poll_account(engine, box, account, PollSettings(start_at=now - timedelta(hours=1)))
    )
finally:
    unsubscribe()

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    for request_id in created:
        detail = service.get_request(session, BEBEE_TENANT_ID, request_id)
        x = detail.extracted
        print(
            f"#{detail.request_number:<4} {detail.status:<13} {str(detail.type):<17} "
            f"plate={x.plate.normalized if x and x.plate else '-':<10} "
            f"missing={x.missing_fields if x else '-'}"
        )
print(f"\nAI: {'Claude (live)' if live else 'rule-based mock'}. Tenant: {BEBEE_TENANT_ID}")
print("Open /requests, pick 'BeBee (sample data)' and click a request.")
