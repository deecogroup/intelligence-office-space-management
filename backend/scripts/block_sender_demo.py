"""DC-82 manual check: block an unknown sender from the staff app.

Run from backend/ with the database up, migrated and seeded:

    uv run --locked python -m deeco.modules.parking.seed   # sample tenant, once
    uv run --locked python scripts/block_sender_demo.py

Two emails arrive in the "BeBee (dữ liệu mẫu)" tenant from fictional senders that are not
members: `news@promo-<run>.example` and `sales@vendor-<run>.example`. Open Service requests,
filter Unknown sender, and use "Block sender" (the first as the address, the second as the
whole domain). Then send more mail from them, as new emails and as replies:

    uv run --locked python scripts/block_sender_demo.py --again <run>

Blocked senders print `ignored`, and no new request shows in the app; once unblocked in
Admin > Settings > Blocked senders they print `created` again. Never point this at a shared
or production database.
"""

import argparse
import sys
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service
from deeco.modules.channels.schemas import ChannelMessage
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

parser = argparse.ArgumentParser()
parser.add_argument("--again", metavar="RUN", help="send again from the senders of this run")
args = parser.parse_args()

run = args.again or uuid.uuid4().hex[:6]
SENDERS = {
    f"news@promo-{run}.example": ("Big sale this week", "50% off everything, this week only."),
    f"sales@vendor-{run}.example": ("Our offer", "We sell cleaning services for buildings."),
}
MAILBOX = f"parking-block-demo-{run}@bebee.example"
now = datetime.now(UTC).replace(microsecond=0)
engine = build_engine(Settings().database_url)

with Session(engine) as session:
    set_tenant(session, BEBEE_TENANT_ID)
    account = service.find_channel_account(session, "email", MAILBOX) or (
        service.create_channel_account(
            session,
            BEBEE_TENANT_ID,
            channel="email",
            external_id=MAILBOX,
            display_name="Parking (block demo)",
            secret_ref=None,
            actor="system",
        )
    )
    for n, (sender, (subject, body)) in enumerate(SENDERS.items()):
        stamp = uuid.uuid4().hex[:6]
        kinds = (
            [("new email", False)] if not args.again else [("new email", False), ("reply", True)]
        )
        for label, is_reply in kinds:
            result = service.ingest(
                session,
                account,
                ChannelMessage(
                    channel="email",
                    external_message_id=f"block-demo-{run}-{n}-{stamp}-{label}",
                    # The first run's emails start the threads a reply goes in.
                    external_thread_id=(
                        f"block-demo-{run}-{n}" if is_reply or not args.again else f"t-{stamp}-{n}"
                    ),
                    direction="in",
                    is_reply=is_reply,
                    sender_external_id=sender,
                    sender_name="Demo sender",
                    received_at=now,
                    subject=("Re: " if is_reply else "") + subject,
                    body_text=body,
                ),
            )
            print(f"{sender:40} {label:10} -> {result.outcome}")

print(f"\nRun id: {run}. Send again with: scripts/block_sender_demo.py --again {run}")
