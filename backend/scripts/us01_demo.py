"""US-01 (#42) manual check: sample emails through the real poller into the local database.

Run from backend/ with the database up (`docker compose up -d --wait db`) and migrated:

    uv run --locked python scripts/us01_demo.py

There is no Gmail connection yet, so an in-memory mailbox (`FakeMailbox`) stands in for
it; everything after the mailbox (filter, ingest, threading, statuses, events) is the
real code. Rows go to the "BeBee (dữ liệu mẫu)" tenant the frontend tenant picker shows,
so the result can be checked at /requests. Each run uses a fresh demo mailbox address and
new message ids. All names and addresses are fictional. Never point this at a shared or
production database.
"""

import sys
import uuid
from datetime import UTC, datetime, timedelta

from demo_senders import ensure_demo_members
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, service, statuses
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.poller import PollSettings, poll_account
from deeco.modules.channels.schemas import Attachment, ChannelMessage
from deeco.shared.seed import BEBEE_TENANT_ID

# Vietnamese output survives a Windows console or pipe (cp1252 by default).
sys.stdout.reconfigure(encoding="utf-8")

run = uuid.uuid4().hex[:6]
MAILBOX = f"parking-demo-{run}@bebee.example"
now = datetime.now(UTC).replace(microsecond=0)
engine = build_engine(Settings().database_url)


def msg(key: str, minutes_ago: int, **fields) -> ChannelMessage:
    return ChannelMessage(
        **{
            "channel": "email",
            "external_message_id": f"{run}-{key}",
            "external_thread_id": f"{run}-thread-{key}",
            "external_ref": f"{run}-{key}@demo.example",
            "direction": "in",
            "sender_external_id": "an.nguyen@tenant-co.example",
            "sender_name": "Nguyễn Văn An",
            "received_at": now - timedelta(minutes=minutes_ago),
            "subject": "Đăng ký chỗ đậu ô tô",
            "body_text": "Chào BeBee, tôi muốn đăng ký một chỗ đậu ô tô từ thứ Hai tới.",
            **fields,
        }
    )


seen = []
events.subscribe(events.RequestCreated, seen.append)
events.subscribe(events.RequestMessageAdded, seen.append)

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    # US-02: only Directory members are labelled, so the demo senders are members.
    ensure_demo_members(
        session, BEBEE_TENANT_ID, ["an.nguyen@tenant-co.example", "chi.le@other-co.example"]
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
settings = PollSettings(start_at=now - timedelta(hours=1))

first = msg("first", 50)
answers_first = {"is_reply": True, "reply_to_refs": [first.external_ref]}
box.deliver(MAILBOX, first)
box.deliver(MAILBOX, msg("same-subject", 40, external_thread_id=first.external_thread_id))
box.deliver(
    MAILBOX,
    msg(
        "out-of-office",
        35,
        subject="Tự động trả lời: Thông báo phí gửi xe",
        sender_external_id="binh.tran@tenant-co.example",
        ignored_reason="auto_subject",
    ),
)
box.deliver(
    MAILBOX,
    msg(
        "photo-only",
        30,
        sender_external_id="chi.le@other-co.example",
        sender_name="Lê Chi",
        subject="Giấy tờ xe",
        body_text="",
        attachments=[Attachment(name="dang-kiem.jpg", content_type="image/jpeg", size=120000)],
    ),
)
print("Poll 1:", poll_account(engine, box, account, settings))
print("Poll 2 (same mailbox again):", poll_account(engine, box, account, settings))

# Customer replies in the first thread, staff answers from the mailbox in Gmail.
box.deliver(
    MAILBOX,
    msg(
        "reply",
        20,
        external_thread_id=first.external_thread_id,
        **answers_first,
        subject="Re: Đăng ký chỗ đậu ô tô",
        body_text="Biển số xe của tôi là 51A-123.45.",
    ),
)
box.deliver(
    MAILBOX,
    msg(
        "staff-reply",
        15,
        external_thread_id=first.external_thread_id,
        **answers_first,
        direction="out",
        sender_external_id=MAILBOX,
        sender_name="BeBee",
        subject="Re: Đăng ký chỗ đậu ô tô",
        body_text="Cảm ơn anh, chúng tôi đã nhận.",
    ),
)
print("Poll 3 (replies):", poll_account(engine, box, account, settings))

# Staff close the first request; the customer writes again in the same thread.
with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    request_id = service.find_request_for_thread(
        session, account, first.external_thread_id, [first.external_ref]
    )
    service.set_request_status(session, BEBEE_TENANT_ID, request_id, statuses.CLOSED, "staff")
    session.commit()
box.deliver(
    MAILBOX,
    msg(
        "after-close",
        5,
        external_thread_id=first.external_thread_id,
        **answers_first,
        subject="Re: Đăng ký chỗ đậu ô tô",
        body_text="Cho tôi hỏi khi nào có thẻ xe?",
    ),
)
print("Poll 4 (reply after close):", poll_account(engine, box, account, settings))

print("\nEvents raised (for US-16 staff notification):")
for e in seen:
    print(" ", type(e).__name__, {k: v for k, v in vars(e).items() if k not in ("tenant_id",)})

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    detail = service.get_request(session, BEBEE_TENANT_ID, request_id)
print(f"\nFirst email's request #{detail.request_number}: status={detail.status}")
print("  messages:", [(m.direction, m.subject) for m in detail.messages])
print("  history: ", [h.to_status for h in detail.history])
print(f"\nMailbox used: {MAILBOX}")
print(f"Tenant: {BEBEE_TENANT_ID}  (pick 'BeBee (dữ liệu mẫu)' in the UI)")
