"""Staff users: the allowed list for sign-in (#19).

The caller binds the session to the tenant (`deeco.core.tenancy.set_tenant`) for row-level
security; every query here also filters by `tenant_id`. Functions that write commit, because
each is a whole operation on its own (sign-in, the admin command).
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.exceptions import ConflictError, NotFoundError
from deeco.modules.platform.models import StaffUserRow
from deeco.modules.platform.schemas import StaffUser


def _to_schema(row: StaffUserRow) -> StaffUser:
    return StaffUser(id=str(row.id), email=row.email, full_name=row.display_name, role=row.role)


def find_active_staff_user(session: Session, tenant_id: uuid.UUID, email: str) -> StaffUser | None:
    """The active staff user with this email, or None (unknown or deactivated)."""
    row = session.scalar(
        select(StaffUserRow).where(
            StaffUserRow.tenant_id == tenant_id,
            StaffUserRow.email == email.strip().lower(),
            StaffUserRow.is_active.is_(True),
        )
    )
    return _to_schema(row) if row else None


def get_active_staff_user(
    session: Session, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> StaffUser | None:
    """The active staff user with this id, or None: a deactivated user loses the session."""
    row = session.scalar(
        select(StaffUserRow).where(
            StaffUserRow.tenant_id == tenant_id,
            StaffUserRow.id == user_id,
            StaffUserRow.is_active.is_(True),
        )
    )
    return _to_schema(row) if row else None


def record_sign_in(session: Session, tenant_id: uuid.UUID, user_id: uuid.UUID) -> None:
    row = session.scalar(
        select(StaffUserRow).where(StaffUserRow.tenant_id == tenant_id, StaffUserRow.id == user_id)
    )
    if row is None:
        raise NotFoundError("Staff user not found")
    row.last_login_at = datetime.now(UTC)
    session.commit()


def add_staff_user(
    session: Session,
    tenant_id: uuid.UUID,
    email: str,
    display_name: str,
    role: str = "staff",
    created_by: str = "system",
) -> StaffUser:
    email = email.strip().lower()
    if "@" not in email:
        raise ValueError("Not an email address")
    exists = session.scalar(
        select(StaffUserRow.id).where(
            StaffUserRow.tenant_id == tenant_id, StaffUserRow.email == email
        )
    )
    if exists:
        raise ConflictError("A staff user with this email exists")
    row = StaffUserRow(
        tenant_id=tenant_id,
        email=email,
        display_name=display_name.strip(),
        role=role,
        created_by=created_by,
    )
    session.add(row)
    session.commit()
    return _to_schema(row)


def set_staff_user_active(session: Session, tenant_id: uuid.UUID, email: str, active: bool) -> None:
    row = session.scalar(
        select(StaffUserRow).where(
            StaffUserRow.tenant_id == tenant_id, StaffUserRow.email == email.strip().lower()
        )
    )
    if row is None:
        raise NotFoundError("Staff user not found")
    row.is_active = active
    session.commit()


def list_staff_users(session: Session, tenant_id: uuid.UUID) -> list[tuple[StaffUser, bool]]:
    rows = session.scalars(
        select(StaffUserRow).where(StaffUserRow.tenant_id == tenant_id).order_by(StaffUserRow.email)
    )
    return [(_to_schema(row), row.is_active) for row in rows]
