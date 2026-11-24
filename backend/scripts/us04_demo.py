"""US-04 (#45) manual check: sample emails get a reply draft in the customer's language,
shown at /requests in the "Reply draft" card.

Run from backend/ with the database up (`docker compose up -d --wait db`) and migrated:

    uv run --locked python scripts/us04_demo.py            # rule-based mock, no key needed
    uv run --locked python scripts/us04_demo.py --live     # real Claude, needs ANTHROPIC_API_KEY

The in-memory mailbox (`FakeMailbox`) stands in for Gmail; everything after it (ingest,
labelling, drafting, checks, storage) is the real code. Rows go to the "BeBee (sample data)"
tenant. Open a request to see the draft, switch its language and see the history. The last
sample is a thread that starts in English and continues in Vietnamese: "Draft again" on it
writes Vietnamese. The mock tells only Vietnamese from English, so the French email gets the
"other language" note with --live only. All names, plates and addresses are fictional.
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
from deeco.modules.channels import drafting, events, labelling, service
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
    (
        "Place de parking",
        "Bonjour, je voudrais une place pour mon scooter 59-X1 456.78 à partir du 22/12/2026.",
    ),
    (
        "Parking cho xe máy",
        "Hi BQL, mình cần đăng ký parking cho xe máy 59-X1 567.89 từ 18/12/2026 nhé, thanks!",
    ),
    (
        "Car parking",
        "Hello, please register a car space for plate 51F-135.79 from 01/12/2026.",
    ),
]
THREAD = len(EMAILS) - 1

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    # US-02: only Directory members are labelled, so the demo senders are members.
    ensure_demo_members(
        session, BEBEE_TENANT_ID, [f"customer{n}@tenant-co.example" for n in range(THREAD + 1)]
    )
    account = service.create_channel_account(
        session,
        BEBEE_TENANT_ID,
        channel="email",
        external_id=MAILBOX,
        display_name="Demo parking mailbox (US-04)",
        secret_ref=None,
        actor="system",
    )


def message(n: int, subject: str, body: str, minutes: int, **fields) -> ChannelMessage:
    return ChannelMessage(
        channel="email",
        external_message_id=f"{run}-{n}",
        external_thread_id=f"{run}-thread-{min(n, THREAD)}",
        direction="in",
        sender_external_id=f"customer{min(n, THREAD)}@tenant-co.example",
        sender_name=f"Demo customer {min(n, THREAD)}",
        received_at=now - timedelta(minutes=minutes),
        subject=subject,
        body_text=body,
        **fields,
    )


box = FakeMailbox()
for n, (subject, body) in enumerate(EMAILS):
    box.deliver(MAILBOX, message(n, subject, body, 30 - n))
# The last customer writes again, now in Vietnamese.
box.deliver(
    MAILBOX,
    message(
        len(EMAILS),
        "Re: Car parking",
        "Cho mình hỏi khi nào có kết quả ạ? Cảm ơn BQL.",
        5,
        is_reply=True,
    ),
)

created: list[uuid.UUID] = []
events.subscribe(events.RequestCreated, lambda e: created.append(e.request_id))
stops = [labelling.register(engine, settings), drafting.register(engine, settings)]
try:
    print(
        "Poll:", poll_account(engine, box, account, PollSettings(start_at=now - timedelta(hours=1)))
    )
finally:
    for stop in stops:
        stop()

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    for request_id in created:
        detail = service.get_request(session, BEBEE_TENANT_ID, request_id)
        draft = next((d for d in detail.drafts if d.status == "current"), None)
        print(
            f"#{detail.request_number:<4} {detail.status:<15} language={detail.language or '-':<6}"
            f"draft={draft.language if draft else '-'}"
            f"{' (note: other language)' if draft and draft.language_note else ''}"
        )
print(f"\nAI: {'Claude (live)' if live else 'rule-based mock'}. Tenant: {BEBEE_TENANT_ID}")
print("Open /requests, pick 'BeBee (sample data)' and click a request.")
