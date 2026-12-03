"""DC-41 manual check: the vehicle owner is the member with the owner's email the request
gives, and the sender only when the email says the vehicle is theirs.

Run from backend/ with the database up (`docker compose up -d --wait db`) and migrated:

    uv run --locked python scripts/owner_email_demo.py

It adds a demo company with an administrator (the sender) and a colleague, then sends four
New space emails from the administrator:

1. for the colleague, with the owner's email: Approve allocation adds the new vehicle
   for the colleague (check "Owner: ...");
2. "for me": the sender is the owner;
3. an owner named without an email: the draft asks for the owner's email;
4. an owner's email that is no member: Approve allocation is blocked.

Open /requests, pick "BeBee (sample data)", and open each request and its "Review and
approve". `--live` uses Claude instead of the rule-based mock (needs ANTHROPIC_API_KEY).
The in-memory mailbox (`FakeMailbox`) stands in for Gmail; everything after it is the real
code. All names, addresses and plates are fictional. Never point this at a shared or
production database.
"""

import random
import sys
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import approval, availability, drafting, events, labelling, service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.poller import PollSettings, poll_account
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import CompanyCreate, MemberCreate
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

live = "--live" in sys.argv
# No automatic send and no held spaces: staff see the draft and the approval screen as is.
settings = Settings(mock_llm=not live, auto_send_ai_replies=False)
run = uuid.uuid4().hex[:6]
MAILBOX = f"parking-owner-{run}@bebee.example"
COMPANY = "Owner email demo (sample data)"
SENDER = "owner-demo.admin@tenant-co.example"
COLLEAGUE = "lan.owner@tenant-co.example"
now = datetime.now(UTC).replace(microsecond=0)
start = (now + timedelta(days=10)).strftime("%d/%m/%Y")
engine = build_engine(settings.database_url)


def plate(prefix: str) -> str:
    """A plate no vehicle has yet, so approving proposes a new vehicle."""
    return f"{prefix}-{random.randint(100, 999)}.{random.randint(10, 99)}"


EMAILS = [
    (
        "Car space for a colleague",
        f"Hello, from {start} please register a car space for our new colleague. "
        f"Owner: Lan Pham, owner email: {COLLEAGUE}. Toyota Vios, plate {plate('51K')}. "
        "Thank you.",
    ),
    (
        "Parking space for me",
        f"Hi, I want to book a parking space for me from {start}. My car is a Honda City, "
        f"plate {plate('51L')}. Thanks.",
    ),
    (
        "Scooter space for Minh",
        f"Hello, from {start} please register a scooter space. Owner: Minh Tran. Honda "
        f"Vision, plate {plate('59X1')}. Thank you.",
    ),
    (
        "Car space for Hoa",
        f"Hello, from {start} please register a car space. Owner: Hoa Le, owner email: "
        f"hoa.unknown@tenant-co.example. Kia Morning, plate {plate('51M')}. Thank you.",
    ),
]


def ensure_members(session: Session) -> None:
    """The demo company with its administrator (the sender) and a colleague."""
    company = next(
        (
            c
            for c in directory.list_companies(
                session, BEBEE_TENANT_ID, search=COMPANY, include_inactive=False
            )
            if c.name == COMPANY
        ),
        None,
    )
    company_id = (
        company.id
        if company
        else directory.create_company(
            session, BEBEE_TENANT_ID, CompanyCreate(name=COMPANY), "demo"
        ).id
    )
    for email, name, role in (
        (SENDER, "Owner Demo Admin", "administrator"),
        (COLLEAGUE, "Lan Pham (demo)", "member"),
    ):
        if directory.find_member_by_email(session, BEBEE_TENANT_ID, email) is None:
            directory.create_member(
                session,
                BEBEE_TENANT_ID,
                MemberCreate(company_id=company_id, full_name=name, email=email, role=role),
                "demo",
            )


with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    ensure_members(session)
    account = service.create_channel_account(
        session,
        BEBEE_TENANT_ID,
        channel="email",
        external_id=MAILBOX,
        display_name="Demo parking mailbox (owner email)",
        secret_ref=None,
        actor="system",
    )

box = FakeMailbox()
for n, (subject, body) in enumerate(EMAILS):
    at = now - timedelta(minutes=10 - n)
    box.deliver(
        MAILBOX,
        ChannelMessage(
            channel="email",
            external_message_id=f"{run}-{n}",
            external_thread_id=f"{run}-thread-{n}",
            direction="in",
            sender_external_id=SENDER,
            sender_name="Owner Demo Admin",
            received_at=at,
            subject=subject,
            body_text=body,
        ),
    )

created: list[uuid.UUID] = []
events.subscribe(events.RequestCreated, lambda e: created.append(e.request_id))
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
    for request_id in dict.fromkeys(created):
        detail = service.get_request(session, BEBEE_TENANT_ID, request_id)
        x = detail.extracted
        owner = "-"
        if detail.type == "new_space":
            check = approval.owner_of(session, BEBEE_TENANT_ID, detail).check
            owner = f"{check.level}: {check.text}"
        print(
            f"#{detail.request_number:<4} {detail.status:<15} "
            f"owner_email={(x.owner_email if x else None) or '-'} "
            f"for_me={bool(x and x.owner_is_sender)} "
            f"missing={','.join(detail.details_missing) or '-'}\n      {owner}"
        )
print(f"\nAI: {'Claude (live)' if live else 'rule-based mock'}. Tenant: {BEBEE_TENANT_ID}")
print("Open /requests, pick 'BeBee (sample data)', and open each request's Review and approve.")
