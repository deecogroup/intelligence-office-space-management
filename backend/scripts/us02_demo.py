"""US-02 (#43) manual check: sample emails matched against the sample Directory.

Run from backend/ with the database up, migrated and seeded:

    uv run --locked python -m deeco.modules.parking.seed   # Directory + Parking sample data
    uv run --locked python scripts/us02_demo.py

Three emails arrive in the "BeBee (dữ liệu mẫu)" tenant: one from an active member (in
capitals), one from a deactivated member and one from an unknown address. The script then
adds the unknown address to Directory and checks the waiting request again, as staff would.
Each run uses a fresh mailbox, message ids and unknown address. All names and addresses are
fictional. Never point this at a shared or production database.
"""

import sys
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, service
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import MemberCreate
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

run = uuid.uuid4().hex[:6]
STRANGER = f"new.tenant.{run}@acme.example"
now = datetime.now(UTC).replace(microsecond=0)
engine = build_engine(Settings().database_url)

seen = []
for event_type in (events.RequestCreated, events.SenderUnknown, events.SenderMatched):
    events.subscribe(event_type, seen.append)


def email(key: str, sender: str) -> ChannelMessage:
    return ChannelMessage(
        channel="email",
        external_message_id=f"{run}-{key}",
        external_thread_id=f"{run}-thread-{key}",
        direction="in",
        sender_external_id=sender,
        received_at=now,
        subject="Đăng ký chỗ đậu xe",
        body_text="Chào BeBee, tôi muốn đăng ký một chỗ đậu xe máy.",
    )


def show(session: Session, label: str, request_id: uuid.UUID) -> None:
    r = service.get_request(session, BEBEE_TENANT_ID, request_id)
    member = directory.get_member(session, BEBEE_TENANT_ID, r.member_id) if r.member_id else None
    who = f"{member.full_name} / {member.company.name}" if member else "-"
    print(f"  #{r.request_number} {label:<22} status={r.status:<15} reason={r.status_reason}")
    print(f"      sender={r.sender_external_id}  member/company={who}")


with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    if directory.find_member_by_email(session, BEBEE_TENANT_ID, "anh@acme.example") is None:
        sys.exit("No sample Directory data: run `python -m deeco.modules.parking.seed` first.")
    account = service.create_channel_account(
        session,
        BEBEE_TENANT_ID,
        channel="email",
        external_id=f"parking-demo-{run}@bebee.example",
        display_name="Demo parking mailbox",
        secret_ref=None,
        actor="system",
    )
    known = service.ingest(session, account, email("known", "ANH@ACME.EXAMPLE")).request_id
    gone = service.ingest(session, account, email("deactivated", "nam@orchid.example")).request_id
    unknown = service.ingest(session, account, email("unknown", STRANGER)).request_id

    print("After the emails arrive:")
    show(session, "active member", known)
    show(session, "deactivated member", gone)
    show(session, "unknown address", unknown)

    # Staff add the address to Directory, then press "check again" on the request.
    acme = directory.find_member_by_email(session, BEBEE_TENANT_ID, "anh@acme.example").company
    directory.create_member(
        session,
        BEBEE_TENANT_ID,
        MemberCreate(company_id=acme.id, full_name="Khách mới (demo)", email=STRANGER),
        "staff",
    )
    service.match_sender(session, BEBEE_TENANT_ID, unknown, "staff")
    print("\nAfter staff add the unknown address to Directory and check again:")
    show(session, "unknown address", unknown)

print("\nEvents raised:")
for e in seen:
    print(" ", type(e).__name__, {k: v for k, v in vars(e).items() if k != "tenant_id"})
print(f"\nTenant: {BEBEE_TENANT_ID}  (pick 'BeBee (dữ liệu mẫu)' in the UI)")
