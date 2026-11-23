"""Tenant context for row-level security.

Tables with `tenant_id` have a PostgreSQL policy that only shows rows of the tenant set
in `app.tenant_id`. The tenant is bound to a session once (`set_tenant`, done by
`TenantIdDep` for API requests), and re-applied at the start of every transaction of that
session. Services never set it themselves: a tenant id passed to a service only filters,
it cannot widen what the session may see. Policies do not apply to superusers, so the
application must connect as a normal role for them to bite. Platform may replace this
with its own convention.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy import DateTime, Text, Uuid, event, func, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from deeco.core.database import SessionDep

TENANT_SETTING = "app.tenant_id"
_SESSION_KEY = "tenant_id"


class TenantRow:
    """Columns every tenant table carries: id, tenant and who created it when."""

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # A staff user id as text, or "system" for jobs, imports and seed data.
    created_by: Mapped[str] = mapped_column(Text, server_default="system")


def set_tenant(session: Session, tenant_id: uuid.UUID) -> None:
    """Bind the session to a tenant, for the current and every later transaction."""
    session.info[_SESSION_KEY] = tenant_id
    if session.in_transaction():
        _apply(session.connection(), tenant_id)


def current_tenant(session: Session) -> uuid.UUID | None:
    """The tenant bound to the session by `set_tenant`."""
    return session.info.get(_SESSION_KEY)


def _apply(connection, tenant_id: uuid.UUID) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(
            text("SELECT set_config(:name, :value, true)"),
            {"name": TENANT_SETTING, "value": str(tenant_id)},
        )


@event.listens_for(Session, "after_begin")
def _apply_on_begin(session: Session, transaction, connection) -> None:
    tenant_id = session.info.get(_SESSION_KEY)
    if tenant_id is not None:
        _apply(connection, tenant_id)


def _request_tenant(
    session: SessionDep,
    x_tenant_id: Annotated[
        uuid.UUID,
        Header(alias="X-Tenant-Id", description="Temporary: tenant id until login exists"),
    ],
) -> uuid.UUID:
    set_tenant(session, x_tenant_id)
    return x_tenant_id


# TEMPORARY until login lands: the tenant is taken from a request header, so anyone who
# knows a tenant id can read its data. Replace with the tenant of the signed-in user.
TenantIdDep = Annotated[uuid.UUID, Depends(_request_tenant)]


# TEMPORARY until login lands: who is acting, written to created_by, approved_by and audit.
STAFF_ACTOR = "staff"
