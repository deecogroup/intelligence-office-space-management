"""Worker entry point. Starts, logs and exits cleanly on SIGTERM; job processing arrives in #21."""

import logging
import signal
import threading

from deeco.core.config import Settings

logger = logging.getLogger("deeco.worker")


def run(stop: threading.Event, settings: Settings | None = None) -> int:
    settings = settings or Settings()
    logger.info("Worker started (app_env=%s); no jobs are processed yet", settings.app_env)
    stop.wait()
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
