"""US-06 (#47) manual check: the AI drafts a question for missing details, staff send it, and
the customer's reply fills the details.

Run from backend/ with the database up (`docker compose up -d --wait db`) and migrated:

    uv run --locked python scripts/us06_demo.py                 # step 1: first emails
    uv run --locked python scripts/us06_demo.py --reply <run>   # step 2: customer replies

Step 1 sends four New space emails: one without a plate, one without the owner and plate
(Vietnamese), one with every template detail, and one starting tomorrow. Open /requests,
pick "BeBee (sample data)" and check the checklist and the draft on each. Click "Question
sent" on the first two (the request shows Needs info), then run step 2 with the run id step
1 printed. The first customer sends the plate (nothing is missing any more: the next draft
only acknowledges and the free-space check runs again); the second sends only the plate
(the owner is still missing: a shorter follow-up is drafted).

`--live` uses Claude instead of the rule-based mock (needs ANTHROPIC_API_KEY). The in-memory
mailbox (`FakeMailbox`) stands in for Gmail; everything after it is the real code. All names
and plates are fictional. Never point this at a shared or production database.
"""

import sys
import uuid
from datetime import UTC, datetime, timedelta, timezone

from demo_senders import ensure_demo_members
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import availability, drafting, events, labelling, service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.poller import PollSettings, poll_account
from deeco.modules.channels.schemas import ChannelMessage
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

live = "--live" in sys.argv
reply_run = sys.argv[sys.argv.index("--reply") + 1] if "--reply" in sys.argv else None
settings = Settings(mock_llm=not live)
run = reply_run or uuid.uuid4().hex[:6]
MAILBOX = f"parking-us06-{run}@bebee.example"
now = datetime.now(UTC).replace(microsecond=0)
tomorrow = (now.astimezone(timezone(timedelta(hours=7))) + timedelta(days=1)).date()
engine = build_engine(settings.database_url)

FIRST = [
    (
        "Monthly parking for a car",
        "Hello, please register monthly parking for a car. Owner: Jane Doe. It is a Toyota "
        "Vios, starting 15/12/2026. I will send the plate later.",
    ),
    (
        "Đăng ký gửi xe máy tháng",
        "Chào BQL, em muốn đăng ký gửi xe máy Honda Vision từ ngày 20/12/2026. Cảm ơn ạ.",
    ),
    (
        "Đăng ký đậu xe tháng",
        "Kính gửi BeBee, công ty đăng ký gửi xe tháng. Chủ xe: Trần Thị Mai. Số xe: "
        "51G-246.80. Xe ô tô Toyota Vios. Bắt đầu từ ngày 16/12/2026.",
    ),
    (
        "Car space from tomorrow",
        "Hello, please register a car space for my Kia Morning, plate 51H-975.31, owner "
        f"Le Van Binh, starting {tomorrow:%d/%m/%Y}.",
    ),
]
REPLIES = {
    0: "The plate is 51A-246.80. Thanks.",
    1: "Dạ biển số xe là 59-X1 864.20 ạ.",
}


def message(n: int, subject: str, body: str, at: datetime, **fields) -> ChannelMessage:
    return ChannelMessage(
        channel="email",
        external_message_id=f"{run}-{n}-{int(at.timestamp())}",
        external_thread_id=f"{run}-thread-{n}",
        direction="in",
        sender_external_id=f"customer{n}@tenant-co.example",
        sender_name=f"Demo customer {n}",
        received_at=at,
        subject=subject,
        body_text=body,
        **fields,
    )


with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    # US-02: only Directory members are labelled, so the demo senders are members.
    ensure_demo_members(
        session, BEBEE_TENANT_ID, [f"customer{n}@tenant-co.example" for n in range(len(FIRST))]
    )
    account = service.find_channel_account(session, "email", MAILBOX)
    if reply_run and account is None:
        sys.exit(f"No demo mailbox for run {reply_run}: run step 1 first.")
    if account is None:
        account = service.create_channel_account(
            session,
            BEBEE_TENANT_ID,
            channel="email",
            external_id=MAILBOX,
            display_name="Demo parking mailbox (US-06)",
            secret_ref=None,
            actor="system",
        )

box = FakeMailbox()
if reply_run:
    for n, body in REPLIES.items():
        box.deliver(MAILBOX, message(n, f"Re: {FIRST[n][0]}", body, now, is_reply=True))
else:
    for n, (subject, body) in enumerate(FIRST):
        box.deliver(MAILBOX, message(n, subject, body, now - timedelta(minutes=10 - n)))

touched: list[uuid.UUID] = []
events.subscribe(events.RequestCreated, lambda e: touched.append(e.request_id))
events.subscribe(events.RequestMessageAdded, lambda e: touched.append(e.request_id))
stops = [
    labelling.register(engine, settings),
    drafting.register(engine, settings),
    availability.register(engine),
]
try:
    print(
        "Poll:", poll_account(engine, box, account, PollSettings(start_at=now - timedelta(hours=1)))
    )
finally:
    for stop in stops:
        stop()

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    for request_id in dict.fromkeys(touched):
        detail = service.get_request(session, BEBEE_TENANT_ID, request_id)
        draft = next((d for d in detail.drafts if d.status == "current"), None)
        soon = detail.extracted is not None and detail.extracted.start_date_too_soon
        print(
            f"#{detail.request_number:<4} {detail.status:<15} "
            f"missing={','.join(detail.details_missing) or '-':<28} "
            f"draft={draft.instruction if draft else '-'}"
            f"{'  (start date too soon)' if soon else ''}"
        )
print(f"\nAI: {'Claude (live)' if live else 'rule-based mock'}. Tenant: {BEBEE_TENANT_ID}")
if reply_run:
    print("Open /requests again: the replies were read and the drafts written again.")
else:
    print("Open /requests, pick 'BeBee (sample data)', click 'Question sent' on the first two,")
    print(f"then run: uv run --locked python scripts/us06_demo.py --reply {run}")
