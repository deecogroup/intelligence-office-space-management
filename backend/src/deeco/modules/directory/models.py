"""Directory tables, fields as in issue #23.

Like Parking, every table has `tenant_id` with row-level security (set up in the
migration), a unique `(tenant_id, id)` and composite foreign keys including `tenant_id`.
Rows are deactivated, never deleted.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from deeco.core.database import Base
from deeco.core.tenancy import TenantRow


class _Deactivatable:
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deactivated_reason: Mapped[str | None] = mapped_column(Text)


def _deactivation_check() -> CheckConstraint:
    return CheckConstraint(
        "deactivated_at IS NULL OR deactivated_reason IS NOT NULL", name="deactivated_reason"
    )


class _Removable(_Deactivatable):
    """#23 gives these tables a `status` and every table soft deactivation; a check keeps
    the two in step."""

    status: Mapped[str] = mapped_column(Text, server_default="active")


def _removal_checks() -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint("status IN ('active', 'removed')", name="status"),
        CheckConstraint("(status = 'removed') = (deactivated_at IS NOT NULL)", name="removed_at"),
        _deactivation_check(),
    )


class Company(TenantRow, _Deactivatable, Base):
    __tablename__ = "directory_companies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_directory_companies_tenant_id_id"),
        CheckConstraint("name = trim(name) AND name <> ''", name="name_trimmed"),
        CheckConstraint("language IS NULL OR language IN ('vi', 'en')", name="language"),
        CheckConstraint("car_space_limit >= 0", name="car_space_limit"),
        CheckConstraint("scooter_space_limit >= 0", name="scooter_space_limit"),
        _deactivation_check(),
        Index(
            "uq_directory_companies_tenant_id_name",
            "tenant_id",
            func.lower(text("name")),
            unique=True,
        ),
    )

    # Template "Tên CTY".
    name: Mapped[str] = mapped_column(Text)
    # Mã số thuế and billing address are required before the first notice (Billing checks).
    tax_code: Mapped[str | None] = mapped_column(Text)
    billing_address: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    # Floor or office in the building.
    unit: Mapped[str | None] = mapped_column(Text)
    # Notice language; null means Vietnamese.
    language: Mapped[str | None] = mapped_column(Text)
    # Spaces the lease allows, per vehicle type; null means no limit set. Parking blocks an
    # allocation past it (`service.get_space_limit`).
    car_space_limit: Mapped[int | None] = mapped_column(Integer)
    scooter_space_limit: Mapped[int | None] = mapped_column(Integer)
    # DC-77: set while the company leases a room. The limits above are then the sum of its
    # running room leases' parking, kept by Office spaces (`set_space_limits_from_leases`),
    # and staff cannot type them.
    space_limit_from_leases: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )


class Member(TenantRow, _Deactivatable, Base):
    __tablename__ = "directory_members"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_directory_members_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("full_name = trim(full_name) AND full_name <> ''", name="name_trimmed"),
        CheckConstraint("email = lower(trim(email)) AND email LIKE '%_@_%'", name="email"),
        CheckConstraint("language IS NULL OR language IN ('vi', 'en')", name="language"),
        _deactivation_check(),
        # One email per member, across active and deactivated rows.
        UniqueConstraint("tenant_id", "email", name="uq_directory_members_tenant_id_email"),
        Index("ix_directory_members_company_id", "company_id"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # Template "Chủ xe".
    full_name: Mapped[str] = mapped_column(Text)
    # Optional (#26): the monthly parking list has no email column; staff add it later.
    email: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    # administrator or member; checked in code so new roles need no migration.
    role: Mapped[str] = mapped_column(Text, server_default="member")
    job_title: Mapped[str | None] = mapped_column(Text)
    is_company_contact: Mapped[bool] = mapped_column(Boolean, server_default=false())
    language: Mapped[str | None] = mapped_column(Text)


class Vehicle(TenantRow, _Deactivatable, Base):
    __tablename__ = "directory_vehicles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_directory_vehicles_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["directory_members.tenant_id", "directory_members.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("vehicle_type IN ('car', 'scooter')", name="vehicle_type"),
        CheckConstraint("plate = upper(plate) AND plate <> ''", name="plate_normalised"),
        _deactivation_check(),
        Index(
            "uq_directory_vehicles_tenant_id_plate_active",
            "tenant_id",
            "plate",
            unique=True,
            postgresql_where=text("deactivated_at IS NULL"),
            sqlite_where=text("deactivated_at IS NULL"),
        ),
        Index("ix_directory_vehicles_member_id", "member_id"),
    )

    # The owner. A vehicle has no company of its own: it is the member's company.
    member_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # Normalised by `service.normalize_plate`, e.g. "51A12345"; template "Số xe".
    plate: Mapped[str] = mapped_column(Text)
    # As entered or imported, e.g. "51A-123.45".
    plate_raw: Mapped[str] = mapped_column(Text)
    # True when the plate passes the Vietnamese format check, or staff confirmed it.
    plate_verified: Mapped[bool] = mapped_column(Boolean)
    # Template "Xe 04 bánh" (car) / "Xe 02 bánh" (scooter).
    vehicle_type: Mapped[str] = mapped_column(Text)
    # Template "Loại nhãn hiệu xe".
    brand_model: Mapped[str | None] = mapped_column(Text)


class CompanyEmail(TenantRow, _Removable, Base):
    """Where the monthly notice is sent. For sending only: it never matches a sender."""

    __tablename__ = "directory_company_emails"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_directory_company_emails_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("email = lower(trim(email)) AND email LIKE '%_@_%'", name="email"),
        *_removal_checks(),
        Index(
            "uq_directory_company_emails_active",
            "tenant_id",
            "company_id",
            "email",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
        Index("ix_directory_company_emails_company", "tenant_id", "company_id"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    email: Mapped[str] = mapped_column(Text)
    # Whom the address reaches, for example accounting.
    label: Mapped[str | None] = mapped_column(Text)


class MemberIdentity(TenantRow, _Removable, Base):
    """A member's own account on a channel, never BeBee's endpoint on it."""

    __tablename__ = "directory_member_identities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_directory_member_identities_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["directory_members.tenant_id", "directory_members.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("channel = lower(trim(channel)) AND channel <> ''", name="channel"),
        CheckConstraint(
            "external_id = trim(external_id) AND external_id <> ''", name="external_id"
        ),
        CheckConstraint(
            "channel <> 'email' OR external_id = lower(external_id)", name="email_lower"
        ),
        *_removal_checks(),
        Index(
            "uq_directory_member_identities_active",
            "tenant_id",
            "channel",
            "external_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
        Index("ix_directory_member_identities_member", "tenant_id", "member_id"),
    )

    member_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # email, zalo, slack, teams...: text, so a new channel needs no migration.
    channel: Mapped[str] = mapped_column(Text)
    # The sender's id on that channel; lower-case for email, as given for the others.
    external_id: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # CONFIRM(#19, Di): staff user as text, like `created_by`, until staff users exist.
    verified_by: Mapped[str | None] = mapped_column(Text)
