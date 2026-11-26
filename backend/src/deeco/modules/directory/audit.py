"""Directory's one door to the audit log, with the signature fixed in #21.

TEMPORARY until Platform's helper lands (#21: stub Mon 23, real Tue 24 Nov). The body hands
over to the logging stub in `core/audit.py`. To switch, replace this file's body with the
Platform import: callers already pass what that helper takes.

CONFIRM(#21, Di):
- the import path in this repo, and registering the `Action` names below;
- `Actor.staff` takes the signed-in user there, and a label here until sign-in exists;
- whether `plate` and `full_name` join `email` and `phone` on the redact list.
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Self

from sqlalchemy.orm import Session

from deeco.core import audit as stub
from deeco.core.tenancy import current_tenant


class Action(StrEnum):
    COMPANY_CREATED = "directory.company.created"
    COMPANY_UPDATED = "directory.company.updated"
    COMPANY_DEACTIVATED = "directory.company.deactivated"
    COMPANY_REACTIVATED = "directory.company.reactivated"
    MEMBER_CREATED = "directory.member.created"
    MEMBER_UPDATED = "directory.member.updated"
    MEMBER_MOVED = "directory.member.moved"
    MEMBER_ROLE_CHANGED = "directory.member.role_changed"
    MEMBER_DEACTIVATED = "directory.member.deactivated"
    MEMBER_REACTIVATED = "directory.member.reactivated"
    VEHICLE_CREATED = "directory.vehicle.created"
    VEHICLE_UPDATED = "directory.vehicle.updated"
    VEHICLE_TRANSFERRED = "directory.vehicle.transferred"
    VEHICLE_DEACTIVATED = "directory.vehicle.deactivated"
    VEHICLE_REACTIVATED = "directory.vehicle.reactivated"
    COMPANY_EMAIL_ADDED = "directory.company_email.added"
    COMPANY_EMAIL_REMOVED = "directory.company_email.removed"
    MEMBER_IDENTITY_ADDED = "directory.member_identity.added"
    MEMBER_IDENTITY_REMOVED = "directory.member_identity.removed"


@dataclass(frozen=True)
class Actor:
    type: Literal["staff", "system"]
    label: str

    @classmethod
    def staff(cls, label: str) -> Self:
        return cls("staff", label)

    @classmethod
    def system(cls, label: str = "system") -> Self:
        return cls("system", label)


def audit(
    session: Session,
    action: str,
    *,
    entity_type: str,
    entity_id: uuid.UUID | None,
    actor: Actor,
    summary: str | None = None,
    before: dict[str, object] | None = None,
    after: dict[str, object] | None = None,
    reason: str | None = None,
    keep: tuple[str, ...] = (),
) -> None:
    """Record a change in the caller's transaction. The tenant comes from the session.

    `before` and `after` hold changed fields only. The stub logs their names, never values.
    """
    tenant_id = current_tenant(session)
    if tenant_id is None:
        raise RuntimeError("audit needs a tenant: call set_tenant on the session first")
    stub.record(
        tenant_id=tenant_id,
        actor=actor.label,
        action=action,
        entity=entity_type,
        entity_id=entity_id,
        changes=after,
    )
