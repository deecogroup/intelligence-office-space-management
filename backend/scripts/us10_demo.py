"""US-10 (#51) manual check: Change vehicle emails, proposed and approved at /requests.

Run from backend/ with the database up and migrated, after the seed
(`uv run --locked python -m deeco.modules.parking.seed`):

    uv run --locked python scripts/us10_demo.py            # rule-based mock, no key needed
    uv run --locked python scripts/us10_demo.py --live     # real Claude, needs ANTHROPIC_API_KEY

The in-memory mailbox (`FakeMailbox`) stands in for Gmail; everything after it (ingest,
sender match, labelling, checks, storage) is the real code. Rows go to the "BeBee (sample
data)" tenant. Open a Change vehicle request: the "Vehicle change" card shows the proposal
and "Review and approve" opens the change. All names and plates are fictional seed data.
Never point this at a shared or production database.

- Giang (S1-001): a new scooter not in Directory yet, from today; staff add it in the modal.
- Linh (S1-004): the same, but no start date, so the proposal says to ask the customer.
- Giang again, with Linh's scooter plate: refused as a transfer of the space.
"""

import sys
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, labelling, service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.poller import PollSettings, poll_account
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking.service import tenant_today
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

live = "--live" in sys.argv
settings = Settings(mock_llm=not live)
run = uuid.uuid4().hex[:6]
MAILBOX = f"parking-demo-{run}@bebee.example"
now = datetime.now(UTC).replace(microsecond=0)
today = f"{tenant_today():%d/%m/%Y}"
engine = build_engine(settings.database_url)

EMAILS = [
    (
        "giang@acme.example",
        "Đổi xe cho chỗ đậu",
        f"Chào BeBee, em đổi xe máy sang Honda Lead biển 59-K1 777.88 từ ngày {today}. "
        "Nhờ ban quản lý cập nhật giúp em.",
    ),
    (
        "linh@acme.example",
        "Change vehicle",
        "Hello, I have a new scooter, Honda Vario plate 59-K1 888.99. Please change my space.",
    ),
    (
        "giang@acme.example",
        "Đổi xe",
        f"Em đổi xe sang biển 59-E4 567.89 từ ngày {today}.",
    ),
]

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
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
for n, (sender, subject, body) in enumerate(EMAILS):
    box.deliver(
        MAILBOX,
        ChannelMessage(
            channel="email",
            external_message_id=f"{run}-{n}",
            external_thread_id=f"{run}-thread-{n}",
            direction="in",
            sender_external_id=sender,
            sender_name=sender.split("@")[0].title(),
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
            f"#{detail.request_number:<4} {detail.status:<15} {str(detail.type):<15} "
            f"plate={x.plate.text if x and x.plate else '-':<14} "
            f"missing={x.missing_fields if x else '-'}"
        )
print(f"\nAI: {'Claude (live)' if live else 'rule-based mock'}. Tenant: {BEBEE_TENANT_ID}")
print("Open /requests, pick 'BeBee (sample data)' and open a Change vehicle request.")
