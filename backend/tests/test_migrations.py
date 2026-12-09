from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from deeco.core.database import build_engine

TABLES = {
    "workspaces",
    "users",
    "directory_companies",
    "directory_members",
    "directory_vehicles",
    "directory_company_emails",
    "directory_member_identities",
    "parking_zones",
    "parking_spaces",
    "parking_allocations",
    "parking_cards",
    "parking_card_events",
    "parking_allocation_vehicles",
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
    "parking_waitlist_entries",
    "offices_floors",
    "offices_floor_plans",
    "offices_rooms",
    "offices_llm_calls",
    "offices_room_leases",
}


def test_migration_round_trip(database_url: str, alembic_config: Config) -> None:
    """Upgrade, check, downgrade to base and upgrade again.

    On PostgreSQL in its own schema when TEST_DATABASE_URL is set, else on SQLite.
    """
    config = alembic_config
    command.upgrade(config, "head")
    command.check(config)
    engine = build_engine(database_url)
    try:
        assert TABLES <= set(inspect(engine).get_table_names())
        command.downgrade(config, "base")
        assert not TABLES & set(inspect(engine).get_table_names())
        command.upgrade(config, "head")
        assert TABLES <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
