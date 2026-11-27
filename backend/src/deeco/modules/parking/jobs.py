"""The daily parking job (US-12): once the last day of use is over, lock the card.

Runs on a worker thread until the job queue (#21) replaces it. The tenants are given by
the caller, because parking has no tenant list of its own (#20 adds one).
"""

import logging
import threading
import uuid
from collections.abc import Callable, Iterable

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.parking import service
from deeco.modules.parking.schemas import FreedSpace

logger = logging.getLogger("deeco.parking.jobs")

# Hourly, so a card is locked within an hour after midnight of the day after the last day.
CHECK_INTERVAL_SECONDS = 3600


def run_once(engine: Engine, tenant_ids: Callable[[], Iterable[uuid.UUID]]) -> list[FreedSpace]:
    """One pass over every tenant; one tenant failing does not stop the others."""
    freed: list[FreedSpace] = []
    for tenant_id in tenant_ids():
        try:
            with Session(engine) as session:
                set_tenant(session, tenant_id)
                done = service.process_due_endings(session, tenant_id)
        except Exception as exc:
            logger.warning("ended allocations pass failed error=%s", type(exc).__name__)
            continue
        if done:
            logger.info("ended allocations processed count=%d", len(done))
        # TODO(US-09): start the waitlist offer for each freed space.
        freed += done
    return freed


def run_worker(
    engine: Engine,
    tenant_ids: Callable[[], Iterable[uuid.UUID]],
    *,
    stop: threading.Event,
    interval_seconds: int = CHECK_INTERVAL_SECONDS,
) -> None:
    """Check every `interval_seconds` until `stop` is set."""
    while not stop.is_set():
        try:
            run_once(engine, tenant_ids)
        except Exception as exc:
            logger.warning("ended allocations job failed error=%s", type(exc).__name__)
        stop.wait(interval_seconds)
