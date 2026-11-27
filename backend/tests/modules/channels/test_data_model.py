"""Tenant rules for Channels tables, as asked by Platform for #20 (comment on #38, 21 Nov):
`tenant_id NOT NULL`, `unique (tenant_id, id)` and composite foreign keys including
`tenant_id` on every table; row-level security on every tenant table (PostgreSQL)."""

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

TABLES = (
    "channel_accounts",
    "requests",
    "request_messages",
    "request_status_history",
    "channel_poll_state",
    "inbound_ignored",
    "llm_calls",
    "request_ai_results",
    "label_corrections",
    "reply_drafts",
    "request_availability_checks",
    # US-16 (#57).
    "staff_notification_recipients",
    "staff_notifications",
)
# The poller reads accounts across tenants to find the tenant, so no RLS there (#38).
RLS_TABLES = tuple(t for t in TABLES if t != "channel_accounts")


@pytest.mark.parametrize("table", TABLES)
def test_tenant_id_is_required(engine: Engine, table: str) -> None:
    columns = {c["name"]: c for c in inspect(engine).get_columns(table)}
    assert not columns["tenant_id"]["nullable"]
    assert columns["tenant_id"].get("default") is None


@pytest.mark.parametrize("table", TABLES)
def test_unique_tenant_id_and_id(engine: Engine, table: str) -> None:
    inspector = inspect(engine)
    key = inspector.get_pk_constraint(table)["constrained_columns"]
    uniques = [set(u["column_names"]) for u in inspector.get_unique_constraints(table)]
    assert {"tenant_id", *key} in uniques


@pytest.mark.parametrize("table", TABLES)
def test_foreign_keys_include_tenant_id(engine: Engine, table: str) -> None:
    for fk in inspect(engine).get_foreign_keys(table):
        assert fk["constrained_columns"][0] == "tenant_id", fk
        assert fk["referred_columns"][0] == "tenant_id", fk


@pytest.mark.parametrize("table", RLS_TABLES)
def test_row_level_security_is_on(engine: Engine, table: str) -> None:
    if engine.dialect.name != "postgresql":
        pytest.skip("Row-level security needs PostgreSQL: set TEST_DATABASE_URL")
    with engine.connect() as connection:
        enabled, forced = connection.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE oid = CAST(:t AS regclass)"
            ),
            {"t": table},
        ).one()
        # Only this test's schema: other test schemas have tables of the same name.
        policies = connection.scalar(
            text(
                "SELECT count(*) FROM pg_policies "
                "WHERE schemaname = current_schema() AND tablename = :t"
            ),
            {"t": table},
        )
    assert (enabled, forced, policies) == (True, True, 1)
