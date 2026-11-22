"""Audit trail entry point.

STUB until the Platform audit helper lands (Platform #21, Tue 24 Nov): it only logs, so
callers already pass everything the helper needs. Never put names, emails or plates in
`changes` values that reach the log; ids and field names are enough.
"""

import logging
import uuid

logger = logging.getLogger("deeco.audit")


def record(
    *,
    tenant_id: uuid.UUID,
    actor: str,
    action: str,
    entity: str,
    entity_id: uuid.UUID,
    changes: dict[str, object] | None = None,
) -> None:
    logger.info(
        "audit tenant=%s actor=%s action=%s entity=%s id=%s fields=%s",
        tenant_id,
        actor,
        action,
        entity,
        entity_id,
        sorted(changes) if changes else [],
    )
