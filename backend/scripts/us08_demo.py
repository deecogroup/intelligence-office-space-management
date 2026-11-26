"""US-08 (#49) manual check: no space is free, so the customer joins the waitlist and is
told their place in the queue; staff get a notice.

The usual local data always has a free scooter space (zone S2), so this demo works in a
database of its own, `<your database>_us08`, on the same server as `DATABASE_URL`. It is
seeded without the free zones: zone S1 (4 scooter spaces) is full and two scooters are
already waiting. Run from backend/ with the database up (`docker compose up -d --wait db`):

    uv run --locked python scripts/us08_demo.py --fresh    # (re)create the demo database
    uv run --locked python scripts/us08_demo.py            # a new customer asks for a scooter
    uv run --locked python scripts/us08_demo.py --sender em@acme.example --plate 59A-111.11
    uv run --locked python scripts/us08_demo.py --serve    # the API and staff app on :8008

Each run without `--fresh` or `--serve` sends one scooter request (a new demo customer and
plate unless `--sender`/`--plate` are given; `--vi` writes it in Vietnamese) and prints the
queue before and after, the customer's email, the staff notice and a link to the request.
Things to try: the same sender and plate twice (one place in the queue, the second reply
says the same number and the staff notice says "already"); a colleague with the same plate
(same entry); the same sender with another plate (a new entry).

`--serve` runs the API on the demo database with the dev user (`APP_ENV=local`) and serves
`frontend/out` when it is there (`npm run build` in frontend/ first). The request screen
shows the automatic reply in the thread; the queue place is in the API's `waitlist` field
until the waitlist view (#62). The in-memory mailbox (`FakeMailbox`) stands in for Gmail;
everything after it is the real code. `--live` uses Claude instead of the rule-based mock
(needs ANTHROPIC_API_KEY). All names and plates are fictional. Never point this at a shared
or production database.
"""

import argparse
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from demo_senders import ensure_demo_members
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import availability, drafting, events, labelling, service, waitlist
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.poller import PollSettings, poll_account
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import VehicleType
from deeco.shared.seed import BEBEE_TENANT_ID

sys.stdout.reconfigure(encoding="utf-8")

MAILBOX = "parking-us08@bebee.example"
STATIC_DIR = Path(__file__).resolve().parents[2] / "frontend" / "out"

parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
parser.add_argument("--fresh", action="store_true", help="(re)create the demo database")
parser.add_argument("--serve", action="store_true", help="run the API on the demo database")
parser.add_argument("--port", type=int, default=8008, help="port for --serve (default 8008)")
parser.add_argument("--sender", help="the customer's email (default: a new demo customer)")
parser.add_argument("--plate", help="the scooter's plate (default: a new plate)")
parser.add_argument("--vi", action="store_true", help="write the request in Vietnamese")
parser.add_argument("--live", action="store_true", help="use Claude instead of the mock")
args = parser.parse_args()


def demo_url(settings: Settings) -> URL:
    url = make_url(settings.database_url)
    if url.get_backend_name() != "postgresql":
        sys.exit("The demo needs PostgreSQL: set DATABASE_URL (see README).")
    return url.set(database=f"{url.database}_us08")


def link(request_id: uuid.UUID) -> str:
    return f"http://localhost:{args.port}/requests?request={request_id}"


def fresh(settings: Settings, url: URL) -> None:
    """Drop and create the demo database, migrate it and load the seed without free zones."""
    admin = create_engine(make_url(settings.database_url), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    config = Config("alembic.ini")
    config.attributes["database_url"] = url.render_as_string(hide_password=False)
    command.upgrade(config, "head")
    engine = build_engine(url.render_as_string(hide_password=False))
    with Session(engine) as session:
        parking_seed.seed(session)
    engine.dispose()
    print(f"Demo database {url.database} is ready: zone S1 is full, two scooters are waiting.")
    print("Next: uv run --locked python scripts/us08_demo.py")


def serve(settings: Settings, url: URL) -> None:
    import uvicorn

    from deeco.main import create_app

    static = STATIC_DIR if STATIC_DIR.is_dir() else None
    app = create_app(
        settings.model_copy(
            update={
                "database_url": url.render_as_string(hide_password=False),
                "app_env": "local",
                "mock_llm": True,
                "static_dir": str(static) if static else None,
            }
        )
    )
    print(f"Staff app: http://localhost:{args.port}/requests (pick 'BeBee (sample data)')")
    if static is None:
        print("frontend/out is missing: run `npm run build` in frontend/ to see the screens.")
    uvicorn.run(app, host="127.0.0.1", port=args.port)


def send_request(settings: Settings, url: URL) -> None:
    engine = build_engine(url.render_as_string(hide_password=False))
    try:
        with engine.connect():
            pass
    except OperationalError:
        sys.exit("No demo database yet: run with --fresh first.")
    run = uuid.uuid4().hex[:6]
    sender = (args.sender or f"waiting-{run}@tenant-co.example").strip().lower()
    digits = int(run, 16)
    plate = args.plate or f"59X-{digits % 1000:03d}.{digits // 1000 % 100:02d}"
    # Two weeks or more ahead, on a day after the 12th so dd/mm cannot be read as mm/dd.
    day = datetime.now(UTC).date() + timedelta(days=14)
    while day.day <= 12:
        day += timedelta(days=1)
    start = day.strftime("%d/%m/%Y")
    if args.vi:
        subject = "Đăng ký gửi xe máy tháng"
        body = f"Chào BQL, em muốn đăng ký gửi xe máy Honda Vision biển số {plate} từ ngày {start}."
    else:
        subject = "Scooter space"
        body = (
            f"Hello, please register a parking space for my scooter, a Honda Vision, plate "
            f"{plate}, from {start}. Thank you."
        )

    with Session(engine) as session:
        set_tenant(session, BEBEE_TENANT_ID)
        # Only Directory members are labelled: a new demo sender joins the demo company.
        ensure_demo_members(session, BEBEE_TENANT_ID, [sender])
        account = service.find_channel_account(session, "email", MAILBOX)
        if account is None:
            account = service.create_channel_account(
                session,
                BEBEE_TENANT_ID,
                channel="email",
                external_id=MAILBOX,
                display_name="Demo parking mailbox (US-08)",
                secret_ref=None,
                actor="system",
            )
        before = parking.list_waitlist(session, BEBEE_TENANT_ID, VehicleType.SCOOTER)
    print("Scooter queue before:", [(e.position, e.plate or "no plate") for e in before])

    now = datetime.now(UTC).replace(microsecond=0)
    box = FakeMailbox()
    box.deliver(
        MAILBOX,
        ChannelMessage(
            channel="email",
            external_message_id=f"us08-{run}",
            external_thread_id=f"us08-thread-{run}",
            direction="in",
            sender_external_id=sender,
            sender_name=sender.split("@", 1)[0],
            received_at=now,
            subject=subject,
            body_text=body,
        ),
    )
    settings = settings.model_copy(update={"app_base_url": f"http://localhost:{args.port}"})
    created: list[uuid.UUID] = []
    events.subscribe(events.RequestCreated, lambda e: created.append(e.request_id))
    stops = [
        labelling.register(engine, settings),
        drafting.register(engine, settings),
        availability.register(engine),
        waitlist.register(engine, lambda account: box, settings),
    ]
    try:
        poll_account(engine, box, account, PollSettings(start_at=now - timedelta(minutes=5)))
    finally:
        for stop in stops:
            stop()

    with Session(engine) as session:
        set_tenant(session, BEBEE_TENANT_ID)
        after = parking.list_waitlist(session, BEBEE_TENANT_ID, VehicleType.SCOOTER)
        print("Scooter queue after: ", [(e.position, e.plate or "no plate") for e in after])
        for request_id in created:
            detail = service.get_request(session, BEBEE_TENANT_ID, request_id)
            place = detail.waitlist.position if detail.waitlist else None
            print(f"\nRequest #{detail.request_number} from {sender}, plate {plate}")
            print(f"Place in the queue: {place or 'not queued'}")
            print(f"Open it: {link(request_id)}")
    for _, kind, message, _ in box.sent:
        to = "customer" if kind == "reply" else "staff"
        print(f"\n--- email to the {to}: {message.to} ---")
        if kind == "new":
            print(f"Subject: {message.subject}")
        print(message.body)
    if not box.sent:
        print("\nNo email: a scooter space was free, or the request was not queued.")
    print(f"\nAI: {'Claude (live)' if args.live else 'rule-based mock'}.")
    engine.dispose()


base = Settings(mock_llm=not args.live)
target = demo_url(base)
if args.fresh:
    fresh(base, target)
elif args.serve:
    serve(base, target)
else:
    send_request(base, target)
