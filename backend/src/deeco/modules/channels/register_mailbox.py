"""Add the configured Gmail mailbox as a channel account, so the worker polls it (#19).

The worker reads only mailboxes that are active channel accounts, and staging has no screen
for adding one. Run it once per environment, inside a container of the image (it uses the
app's own `DATABASE_URL` and `GMAIL_MAILBOX`):

    python -m deeco.modules.channels.register_mailbox
    python -m deeco.modules.channels.register_mailbox --tenant-id <uuid> --mailbox <address>

Running it again changes nothing. Locally, `scripts/gmail_authorize.py --register` does the
same for the sample tenant.
"""

import argparse
import sys
import uuid

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service
from deeco.shared.seed import BEBEE_TENANT_ID


def register(
    session: Session, tenant_id: uuid.UUID, mailbox: str, *, display_name: str = "BeBee parking"
) -> tuple[str, bool]:
    """Add `mailbox` for the tenant. Returns (mailbox, added); False when it is already a
    channel account (of this tenant or, refused, of another)."""
    mailbox = mailbox.strip().lower()
    found = service.find_channel_account(session, "email", mailbox)
    if found is not None:
        if found.tenant_id != tenant_id:
            raise SystemExit(f"{mailbox} is already a channel account of another tenant.")
        return mailbox, False
    set_tenant(session, tenant_id)
    service.create_channel_account(
        session,
        tenant_id,
        channel="email",
        external_id=mailbox,
        display_name=display_name,
        secret_ref="gmail-parking",
        actor="system",
    )
    return mailbox, True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--tenant-id",
        type=uuid.UUID,
        default=BEBEE_TENANT_ID,
        help="tenant the mailbox belongs to (default: BeBee)",
    )
    parser.add_argument("--mailbox", help="mailbox address (default: GMAIL_MAILBOX)")
    args = parser.parse_args(argv)
    settings = Settings()
    mailbox = args.mailbox or settings.gmail_mailbox
    if not mailbox:
        print("Set GMAIL_MAILBOX or pass --mailbox.", file=sys.stderr)
        return 2
    with Session(build_engine(settings.database_url)) as session:
        address, added = register(session, args.tenant_id, mailbox)
    print(
        f"Added {address} as a channel account of tenant {args.tenant_id}."
        if added
        else f"{address} is already a channel account. Nothing changed."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
