"""Worker entry point. Starts, logs and exits cleanly on SIGTERM; job processing arrives in #21."""

import logging
import signal
import threading

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.modules.channels import (
    attachments,
    auto_reply,
    availability,
    catch_up,
    drafting,
    holds,
    labelling,
    notifications,
    offers,
    poller,
    reminders,
    resume,
    waitlist,
)
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters import gmail_http
from deeco.modules.offices import daily as offices_daily
from deeco.modules.parking import daily as parking_daily

logger = logging.getLogger("deeco.worker")


def run(stop: threading.Event, settings: Settings | None = None) -> int:
    settings = settings or Settings()
    engine = build_engine(settings.database_url)
    # The mailbox poller reads the Gmail parking mailbox (#41) on its own thread; the job
    # queue (#21) will replace the loop. Requests it stores are labelled (US-03).
    # Labelled requests get a reply draft in the customer's language (US-04), and New space
    # requests a free-space check (US-05). A `no_text` request continues when the customer
    # replies with text (#38).
    # US-32: attached files are read first (handlers run in turn), so the draft knows
    # whether a file holds the reply. Reading needs the mailbox.
    unsubscribers = []
    if gmail_http.gmail_configured(settings):
        unsubscribers.append(
            attachments.register(engine, gmail_http.adapter_for(settings), settings)
        )
    unsubscribers += [
        labelling.register(engine, settings),
        drafting.register(engine, settings),
        availability.register(engine),
        resume.register(engine, settings),
    ]
    # No free space (US-08): the customer's "you are #N" email and the staff notice go out
    # through Gmail, so they need it configured; failed sends are retried on a thread.
    # Staff emails (US-16) on new requests and follow-ups go out through Gmail as well.
    if gmail_http.gmail_configured(settings):
        adapter_for = gmail_http.adapter_for(settings)
        # DC-41: automatic drafts go to the customer without staff review.
        unsubscribers.append(auto_reply.register(engine, adapter_for, settings))
        unsubscribers.append(waitlist.register(engine, adapter_for, settings))
        unsubscribers.append(notifications.register(engine, adapter_for, settings))
        # US-09: held spaces from the daily pass email the customer and staff.
        unsubscribers.append(offers.register(engine, adapter_for, settings))
        # US-24: replies to held spaces are read; a release at the end emails the customer.
        unsubscribers.append(holds.register(engine, adapter_for, settings))
    polling = _start_poller(engine, settings, stop)
    # Stale request reminders (US-18) on their own thread until the job queue (#21).
    reminding = _start_reminders(engine, settings, stop)
    waitlist_retry = _start_waitlist_retry(engine, settings, stop)
    auto_reply_retry = _start_auto_reply_retry(engine, settings, stop)
    attachment_retry = _start_attachment_retry(engine, settings, stop)
    staff_retry = _start_staff_notification_retry(engine, settings, stop)
    offer_retry = _start_offer_retry(engine, settings, stop)
    # US-24: reminders before a request's hold ends, and its release at the end.
    hold_pass = _start_holds(engine, settings, stop)
    # Ended allocations and expired waitlist holds (US-12 contract, US-09) until #21.
    parking_pass = _start_parking_daily(engine, settings, stop)
    offices_pass = _start_offices_daily(engine, settings, stop)
    # AI steps whose event was raised in the API, where nothing listens (#21 replaces it).
    catching_up = threading.Thread(
        target=catch_up.run_worker,
        args=(engine, settings),
        kwargs={"stop": stop},
        name="ai-catch-up",
        daemon=True,
    )
    catching_up.start()
    logger.info(
        "Worker started (app_env=%s, mailbox polling=%s, stale reminders=%s)",
        settings.app_env,
        polling is not None,
        reminding is not None,
    )
    try:
        stop.wait()
    finally:
        threads = (
            polling,
            reminding,
            waitlist_retry,
            auto_reply_retry,
            attachment_retry,
            staff_retry,
            offer_retry,
            hold_pass,
            parking_pass,
            offices_pass,
            catching_up,
        )
        for thread in threads:
            if thread is not None:
                thread.join(timeout=settings.gmail_timeout_seconds + 5)
        for unsubscribe in unsubscribers:
            unsubscribe()
        engine.dispose()
    logger.info("Worker stopping")
    return 0


def _start_poller(engine, settings: Settings, stop: threading.Event) -> threading.Thread | None:
    """Poll the Gmail parking mailbox when it is configured (GMAIL_* settings)."""
    if not gmail_http.gmail_configured(settings):
        logger.info("Gmail is not configured (GMAIL_* settings); the mailbox is not polled")
        return None
    thread = threading.Thread(
        target=poller.run_worker,
        args=(
            engine,
            gmail_http.adapter_for(settings),
            poller.PollSettings.from_settings(settings),
        ),
        kwargs={"interval_seconds": settings.channel_poll_interval_seconds, "stop": stop},
        name="mailbox-poller",
        daemon=True,
    )
    thread.start()
    return thread


def _start_reminders(engine, settings: Settings, stop: threading.Event) -> threading.Thread | None:
    """Remind staff about untouched requests; the reminders go out through Gmail."""
    if not gmail_http.gmail_configured(settings):
        return None
    thread = threading.Thread(
        target=reminders.run_worker,
        args=(engine, gmail_http.adapter_for(settings), settings),
        kwargs={"stop": stop},
        name="stale-reminders",
        daemon=True,
    )
    thread.start()
    return thread


def _start_waitlist_retry(
    engine, settings: Settings, stop: threading.Event
) -> threading.Thread | None:
    """Send again the waitlist emails (US-08) that failed; the job queue (#21) replaces it."""
    if not gmail_http.gmail_configured(settings):
        return None
    thread = threading.Thread(
        target=waitlist.run_worker,
        args=(engine, gmail_http.adapter_for(settings), settings),
        kwargs={"stop": stop},
        name="waitlist-retry",
        daemon=True,
    )
    thread.start()
    return thread


def _start_auto_reply_retry(
    engine, settings: Settings, stop: threading.Event
) -> threading.Thread | None:
    """Send again the automatic AI replies (DC-41) that failed; the job queue (#21) replaces
    it."""
    if not gmail_http.gmail_configured(settings) or not settings.auto_send_ai_replies:
        return None
    thread = threading.Thread(
        target=auto_reply.run_worker,
        args=(engine, gmail_http.adapter_for(settings), settings),
        kwargs={"stop": stop},
        name="ai-reply-retry",
        daemon=True,
    )
    thread.start()
    return thread


def _start_attachment_retry(
    engine, settings: Settings, stop: threading.Event
) -> threading.Thread | None:
    """Read again the attached files whose download or AI call failed (US-32); the job
    queue (#21) replaces it."""
    if not gmail_http.gmail_configured(settings):
        return None
    thread = threading.Thread(
        target=attachments.run_worker,
        args=(engine, gmail_http.adapter_for(settings), settings),
        kwargs={"stop": stop},
        name="attachment-scan-retry",
        daemon=True,
    )
    thread.start()
    return thread


def _start_holds(engine, settings: Settings, stop: threading.Event) -> threading.Thread | None:
    """Remind the customer before spaces held for a request are released, and release them
    at the end (US-24); the job queue (#21) replaces it."""
    if not gmail_http.gmail_configured(settings):
        return None
    thread = threading.Thread(
        target=holds.run_worker,
        args=(engine, gmail_http.adapter_for(settings), settings),
        kwargs={"stop": stop},
        name="request-holds",
        daemon=True,
    )
    thread.start()
    return thread


def _start_offer_retry(
    engine, settings: Settings, stop: threading.Event
) -> threading.Thread | None:
    """Send the offer emails (US-09) still missing, including offers made in the API when it
    has no mail client; the job queue (#21) replaces it."""
    if not gmail_http.gmail_configured(settings):
        return None
    thread = threading.Thread(
        target=offers.run_worker,
        args=(engine, gmail_http.adapter_for(settings), settings),
        kwargs={"stop": stop},
        name="offer-emails",
        daemon=True,
    )
    thread.start()
    return thread


def _start_parking_daily(engine, settings: Settings, stop: threading.Event) -> threading.Thread:
    """Parking's daily pass for every tenant with a mailbox (the tenants the worker serves
    until Platform lists tenants); the job queue (#21) replaces the thread."""

    def tenant_ids() -> set:
        with Session(engine) as session:
            return {a.tenant_id for a in channels_service.list_active_channel_accounts(session)}

    thread = threading.Thread(
        target=parking_daily.run_worker,
        args=(engine, tenant_ids, settings),
        kwargs={"stop": stop},
        name="parking-daily",
        daemon=True,
    )
    thread.start()
    return thread


def _start_offices_daily(engine, settings: Settings, stop: threading.Event) -> threading.Thread:
    """DC-77: keep company space limits in step with room leases, for the same tenants as
    parking's pass; the job queue (#21) replaces the thread."""

    def tenant_ids() -> set:
        with Session(engine) as session:
            return {a.tenant_id for a in channels_service.list_active_channel_accounts(session)}

    thread = threading.Thread(
        target=offices_daily.run_worker,
        args=(engine, tenant_ids, settings),
        kwargs={"stop": stop},
        name="offices-daily",
        daemon=True,
    )
    thread.start()
    return thread


def _start_staff_notification_retry(
    engine, settings: Settings, stop: threading.Event
) -> threading.Thread | None:
    """Send again the staff emails (US-16) that did not go out; the job queue (#21)
    replaces it."""
    if not gmail_http.gmail_configured(settings):
        return None
    thread = threading.Thread(
        target=notifications.run_worker,
        args=(engine, gmail_http.adapter_for(settings), settings),
        kwargs={"stop": stop},
        name="staff-notification-retry",
        daemon=True,
    )
    thread.start()
    return thread


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda signum, frame: stop.set())
    return run(stop)


if __name__ == "__main__":
    raise SystemExit(main())
