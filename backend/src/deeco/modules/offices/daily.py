"""Office spaces daily pass (DC-77): keep each company's space limits in step with the room
leases that start and end, for every tenant the worker serves.

Runs on a worker thread every `parking_daily_interval_seconds` (with parking's pass) until the
job queue (#21) replaces it. Idempotent: a pass that changes nothing writes nothing.
"""

import logging
import threading
import uuid
from collections.abc import Callable, Iterable

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.offices import leases

logger = logging.getLogger("deeco.offices.daily")


def run_once(engine: Engine, tenant_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
    """Refresh space limits for each tenant; returns the companies changed per tenant. A
    tenant that fails is logged and skipped."""
    done: dict[uuid.UUID, int] = {}
    on = leases.today()
    for tenant_id in tenant_ids:
        try:
            with Session(engine) as session:
                set_tenant(session, tenant_id)
                done[tenant_id] = leases.refresh_all_space_limits(session, tenant_id, on)
        except Exception as exc:
            logger.warning(
                "offices daily pass failed tenant=%s error=%s", tenant_id, type(exc).__name__
            )
            continue
        if done[tenant_id]:
            logger.info(
                "offices daily pass tenant=%s limits_changed=%s", tenant_id, done[tenant_id]
            )
    return done


def run_worker(
    engine: Engine,
    tenant_ids: Callable[[], Iterable[uuid.UUID]],
    settings: Settings,
    *,
    stop: threading.Event,
) -> None:
    """Run the pass every `parking_daily_interval_seconds` until `stop` is set."""
    while not stop.is_set():
        try:
            run_once(engine, tenant_ids())
        except Exception as exc:
            logger.warning("offices daily pass failed error=%s", type(exc).__name__)
        stop.wait(settings.parking_daily_interval_seconds)
