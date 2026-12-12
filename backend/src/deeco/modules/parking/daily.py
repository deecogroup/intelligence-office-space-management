"""Parking's daily pass (US-09 #50, the US-12 "allocation ended" contract).

For each tenant: vehicle changes booked for a date that has come are applied first (#84),
then allocations whose end date has passed get the "allocation ended" handling
once (the card is locked and the space is offered to the queue from the day after the end),
then holds the customer did not confirm in time expire and their spaces go to the next in
line, and last any space still free goes to whoever still waits for its type (#72), since
some spaces become free without an event that offers them. Each step is idempotent, so the
worker runs the pass every `parking_daily_interval_seconds` (hourly) until the job queue
(#21) schedules it.
"""

import logging
import threading
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.parking import service

logger = logging.getLogger("deeco.parking.daily")


def run_once(
    engine: Engine, tenant_ids: Iterable[uuid.UUID], *, now: datetime | None = None
) -> dict[uuid.UUID, tuple[int, int, int]]:
    """Run the pass for each tenant; returns (allocations processed, holds expired, free
    spaces offered) per tenant. A tenant that fails is logged and skipped; the next pass
    tries again."""
    now = now or datetime.now(UTC)
    today = now.astimezone(service.TENANT_TIME_ZONE).date()
    done: dict[uuid.UUID, tuple[int, int, int]] = {}
    for tenant_id in tenant_ids:
        try:
            with Session(engine) as session:
                set_tenant(session, tenant_id)
                changed = service.apply_booked_vehicle_changes(session, tenant_id, today)
                ended = service.process_ended_allocations(session, tenant_id, today)
                expired = service.expire_holds(session, tenant_id, now)
                offered = service.offer_free_spaces(session, tenant_id)
        except Exception as exc:
            logger.warning(
                "parking daily pass failed tenant=%s error=%s", tenant_id, type(exc).__name__
            )
            continue
        done[tenant_id] = (ended, expired, offered)
        if changed or ended or expired or offered:
            logger.info(
                "parking daily pass tenant=%s vehicle_changes=%s ended=%s expired=%s offered=%s",
                tenant_id,
                changed,
                ended,
                expired,
                offered,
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
            logger.warning("parking daily pass failed error=%s", type(exc).__name__)
        stop.wait(settings.parking_daily_interval_seconds)
