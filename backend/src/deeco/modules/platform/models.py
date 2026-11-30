"""Platform tables (#19).

`staff_users` is the allowed list for staff sign-in: a provider login succeeds only when an
active row has the verified email. One row per email and tenant, whichever provider (Google
or Microsoft Entra) the person uses. There is no self-registration; rows are added by Di
(`python -m deeco.modules.platform.staff_admin`) until the admin page (US-17) exists.
Like every tenant table it has row-level security by `tenant_id` (set up in the migration).
"""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Text, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column

from deeco.core.database import Base
from deeco.core.tenancy import TenantRow


class StaffUserRow(TenantRow, Base):
    __tablename__ = "staff_users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email", name="uq_staff_users_tenant_email"),
        CheckConstraint("email = lower(email)", name="email_lower"),
    )

    # Stored lower-case; providers are matched on it.
    email: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, server_default="staff")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
