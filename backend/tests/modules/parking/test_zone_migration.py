"""Migration 0044 (DC-98): zone names become number prefixes and spaces are renumbered
`<ZONE>-<nnn>`, the old number kept; downgrade restores the old numbers.

PostgreSQL only: the SQLite round trip already stops at 0043 (a known follow-up).
"""

import os
import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, make_url


@pytest.fixture
def at_0043() -> Iterator[tuple[Config, Engine]]:
    test_url = os.getenv("TEST_DATABASE_URL")
    if not test_url:
        pytest.skip("Parking tests need PostgreSQL: set TEST_DATABASE_URL")
    url = make_url(test_url)
    schema = "test_" + uuid.uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    config = Config("alembic.ini")
    config.attributes["database_url"] = url.render_as_string(hide_password=False)
    engine = create_engine(url)
    try:
        command.upgrade(config, "0043")
        yield config, engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def add_zone(connection, tenant, name, numbers, *, status="active", capacity_only=False):
    zone_id = uuid.uuid4()
    connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
    connection.execute(
        text(
            "INSERT INTO parking_zones (id, tenant_id, name, vehicle_type, status, capacity_only)"
            " VALUES (:id, :t, :name, 'car', :status, :capacity_only)"
        ),
        {
            "id": zone_id,
            "t": tenant,
            "name": name,
            "status": status,
            "capacity_only": capacity_only,
        },
    )
    ids = {}
    for number in numbers:
        ids[number] = uuid.uuid4()
        disabled = status != "active"
        connection.execute(
            text(
                "INSERT INTO parking_spaces (id, tenant_id, zone_id, number, status,"
                " disabled_reason) VALUES (:id, :t, :zone, :number, :status, :reason)"
            ),
            {
                "id": ids[number],
                "t": tenant,
                "zone": zone_id,
                "number": number,
                "status": "disabled" if disabled else "active",
                "reason": "Khu đã xoá" if disabled else None,
            },
        )
    return zone_id, ids


def spaces(connection, zone_id) -> dict:
    """id -> (number, legacy_number); every tenant (the test user owns the tables)."""
    columns = {c["name"] for c in inspect(connection).get_columns("parking_spaces")}
    legacy = "legacy_number" if "legacy_number" in columns else "NULL"
    rows = connection.execute(
        text(f"SELECT id, number, {legacy} FROM parking_spaces WHERE zone_id = :z"), {"z": zone_id}
    ).all()
    return {r[0]: (r[1], r[2]) for r in rows}


def zone_row(connection, zone_id) -> dict:
    return dict(
        connection.execute(text("SELECT * FROM parking_zones WHERE id = :z"), {"z": zone_id})
        .mappings()
        .one()
    )


def test_spaces_are_renumbered_by_zone_and_restored_on_downgrade(at_0043) -> None:
    config, engine = at_0043
    tenant, other = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as connection:
        # Order: by length, then ignoring case, then id: 2, a, B, then 10.
        c1, c1_ids = add_zone(connection, tenant, "c1", ["10", "B", "2", "a"])
        s2, s2_ids = add_zone(connection, tenant, "B2-xm", ["001", "002"], capacity_only=True)
        gone, gone_ids = add_zone(
            connection, tenant, "X 1 (deleted 01/12/2026)", ["X 1-01"], status="inactive"
        )
        theirs, their_ids = add_zone(connection, other, "C1", ["01"])

    command.upgrade(config, "0044")
    with engine.begin() as connection:
        assert "capacity_only" not in {
            c["name"] for c in inspect(connection).get_columns("parking_zones")
        }
        assert spaces(connection, c1) == {
            c1_ids["2"]: ("C1-001", "2"),
            c1_ids["a"]: ("C1-002", "a"),
            c1_ids["B"]: ("C1-003", "B"),
            c1_ids["10"]: ("C1-004", "10"),
        }
        assert (
            zone_row(connection, c1)["name"],
            zone_row(connection, c1)["next_space_number"],
        ) == (
            "C1",
            5,
        )
        assert spaces(connection, s2) == {
            s2_ids["001"]: ("B2-XM-001", "001"),
            s2_ids["002"]: ("B2-XM-002", "002"),
        }
        # A deleted zone keeps its name and numbers.
        assert spaces(connection, gone) == {gone_ids["X 1-01"]: ("X 1-01", None)}
        assert zone_row(connection, gone)["name"] == "X 1 (deleted 01/12/2026)"
        assert zone_row(connection, gone)["next_space_number"] == 2
        # Each tenant's zone counts its own spaces.
        assert spaces(connection, theirs) == {their_ids["01"]: ("C1-001", "01")}
        # Row-level security is forced again.
        forced = connection.execute(
            text(
                "SELECT relname, relforcerowsecurity FROM pg_class"
                " WHERE relname IN ('parking_zones', 'parking_spaces')"
            )
        ).all()
        assert dict(forced) == {"parking_zones": True, "parking_spaces": True}
        # A space made after the upgrade.
        new_id = uuid.uuid4()
        connection.execute(
            text(
                "INSERT INTO parking_spaces (id, tenant_id, zone_id, number)"
                " VALUES (:id, :t, :z, 'C1-005')"
            ),
            {"id": new_id, "t": tenant, "z": c1},
        )

    command.downgrade(config, "0043")
    with engine.begin() as connection:
        assert spaces(connection, c1) == {
            c1_ids["2"]: ("2", None),
            c1_ids["a"]: ("a", None),
            c1_ids["B"]: ("B", None),
            c1_ids["10"]: ("10", None),
            new_id: ("C1-005", None),
        }
        assert spaces(connection, s2)[s2_ids["001"]] == ("001", None)
        # capacity_only is guessed from the numbers: only digits, as capacity zones made them.
        assert zone_row(connection, s2)["capacity_only"] is True
        assert zone_row(connection, c1)["capacity_only"] is False
        assert zone_row(connection, gone)["capacity_only"] is False
        # Names stay in capitals.
        assert zone_row(connection, c1)["name"] == "C1"
        assert "next_space_number" not in zone_row(connection, c1)

    command.upgrade(config, "head")


@pytest.mark.parametrize("name", ["Tầng 1", "1", "B--1", "ABCDEFGHIJKLM"])
def test_a_zone_name_that_cannot_be_a_prefix_stops_the_migration(at_0043, name: str) -> None:
    config, engine = at_0043
    tenant = uuid.uuid4()
    with engine.begin() as connection:
        add_zone(connection, tenant, name, ["01"])
        # A deleted zone's name is never a prefix, and never stops it.
        add_zone(connection, tenant, "Old (deleted 01/12/2026)", ["01"], status="inactive")
    with pytest.raises(RuntimeError) as stopped:
        command.upgrade(config, "0044")
    assert repr(name) in str(stopped.value)
    assert "deleted" not in str(stopped.value)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0043"
