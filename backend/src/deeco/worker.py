"""Worker entry point. Starts, logs and exits cleanly on SIGTERM; job processing arrives in #21."""

import logging
import signal
import threading

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.modules.channels import availability, drafting, labelling, resume

logger = logging.getLogger("deeco.worker")


def run(stop: threading.Event, settings: Settings | None = None) -> int:
    settings = settings or Settings()
    engine = build_engine(settings.database_url)
    # Requests stored in this process are labelled after ingest (US-03). The mailbox poller
    # joins this loop once the Gmail client exists (#41); the job queue (#21) replaces both.
    # Labelled requests get a reply draft in the customer's language (US-04), and New space
    # requests a free-space check (US-05). A `no_text` request continues when the customer
    # replies with text (#38).
    unsubscribers = [
        labelling.register(engine, settings),
        drafting.register(engine, settings),
        availability.register(engine),
        resume.register(engine, settings),
    ]
    logger.info("Worker started (app_env=%s); no jobs are processed yet", settings.app_env)
    try:
        stop.wait()
    finally:
        for unsubscribe in unsubscribers:
            unsubscribe()
        engine.dispose()
    logger.info("Worker stopping")
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda signum, frame: stop.set())
    return run(stop)


if __name__ == "__main__":
    raise SystemExit(main())
