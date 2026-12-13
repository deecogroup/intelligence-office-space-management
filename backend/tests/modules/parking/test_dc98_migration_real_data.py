"""QA (DC-98): migration 0044 on real-shaped data.

Hand-typed numbers (`C1-04`, `c1-03`, `S2-01`), a former capacity zone (`001`...), a deleted
zone, a disabled space, a space with a registration and a card, and a waitlist hold. The rows
that point at spaces (allocations, cards, holds) keep pointing at the same space ids, and
downgrade restores every old number, including when a space made after the upgrade took a
number one of the old numbers had.

PostgreSQL only, like `test_zone_migration.py`.
"""

import datetime as dt
import os
import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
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


def _insert(connection, table: str, **values) -> uuid.UUID:
    values.setdefault("id", uuid.uuid4())
    columns = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    connection.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({params})"), values)
    return values["id"]


def _zone(connection, tenant, name, *, status="active", capacity_only=False, kind="car"):
    return _insert(
        connection,
        "parking_zones",
        tenant_id=tenant,
        name=name,
        vehicle_type=kind,
        status=status,
        capacity_only=capacity_only,
    )


def _space(connection, tenant, zone, number, *, reason=None):
    return _insert(
        connection,
        "parking_spaces",
        tenant_id=tenant,
        zone_id=zone,
        number=number,
        status="disabled" if reason else "active",
        disabled_reason=reason,
    )


def _numbers(connection, zone) -> dict:
    rows = connection.execute(
        text("SELECT id, number FROM parking_spaces WHERE zone_id = :z"), {"z": zone}
    ).all()
    return dict(rows)


def _legacy(connection, zone) -> dict:
    rows = connection.execute(
        text("SELECT id, legacy_number FROM parking_spaces WHERE zone_id = :z"), {"z": zone}
    ).all()
    return dict(rows)


def test_real_shaped_data_round_trip(at_0043) -> None:
    config, engine = at_0043
    tenant = uuid.uuid4()
    today = dt.date(2026, 12, 12)
    with engine.begin() as c:
        c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
        company = _insert(c, "directory_companies", tenant_id=tenant, name="ACME")
        member = _insert(
            c, "directory_members", tenant_id=tenant, company_id=company, full_name="An"
        )
        vehicle = _insert(
            c,
            "directory_vehicles",
            tenant_id=tenant,
            member_id=member,
            plate="51A12345",
            plate_raw="51A-123.45",
            plate_verified=True,
            vehicle_type="car",
        )
        # Hand-typed car zone: order by length, then ignoring case: C1-02, c1-03, C1-04,
        # C1-05 (disabled), C1-10.
        c1 = _zone(c, tenant, "C1")
        c1s = {n: _space(c, tenant, c1, n) for n in ["C1-10", "C1-04", "c1-03", "C1-02"]}
        c1s["C1-05"] = _space(c, tenant, c1, "C1-05", reason="Pillar repair")
        # Lower-case scooter zone, hand-typed.
        s2 = _zone(c, tenant, "s2", kind="scooter")
        s2s = {n: _space(c, tenant, s2, n) for n in ["S2-01", "S2-02"]}
        # Former capacity zone.
        c2 = _zone(c, tenant, "C2", capacity_only=True)
        c2s = {n: _space(c, tenant, c2, n) for n in ["001", "002", "003"]}
        # Deleted zone (its spaces disabled).
        gone = _zone(c, tenant, "Old 1 (deleted 01/12/2026)", status="inactive")
        gone_space = _space(c, tenant, gone, "Old-1", reason="Khu đã xoá")
        # Zone whose old numbers leave gaps, so a space made after the upgrade takes a
        # number an old one had: D1-003, D1-010 -> D1-001, D1-002; the next is D1-003.
        d1 = _zone(c, tenant, "D1")
        d1s = {n: _space(c, tenant, d1, n) for n in ["D1-003", "D1-010"]}

        allocation = _insert(
            c,
            "parking_allocations",
            tenant_id=tenant,
            space_id=c1s["C1-04"],
            member_id=member,
            vehicle_id=vehicle,
            company_id=company,
            start_date=today,
        )
        card = _insert(
            c,
            "parking_cards",
            tenant_id=tenant,
            code="CARD-001",
            status="active",
            allocation_id=allocation,
            vehicle_id=vehicle,
            issued_on=today,
        )
        entry = _insert(
            c,
            "parking_waitlist_entries",
            tenant_id=tenant,
            member_id=member,
            company_id=company,
            vehicle_type="car",
        )
        hold = _insert(
            c,
            "parking_space_holds",
            tenant_id=tenant,
            space_id=c1s["C1-10"],
            waitlist_entry_id=entry,
            held_from=today,
            expires_at=dt.datetime(2026, 12, 14, tzinfo=dt.UTC),
        )

    command.upgrade(config, "0044")
    with engine.begin() as c:
        assert _numbers(c, c1) == {
            c1s["C1-02"]: "C1-001",
            c1s["c1-03"]: "C1-002",
            c1s["C1-04"]: "C1-003",
            c1s["C1-05"]: "C1-004",
            c1s["C1-10"]: "C1-005",
        }
        assert _legacy(c, c1)[c1s["c1-03"]] == "c1-03"
        assert _numbers(c, s2) == {s2s["S2-01"]: "S2-001", s2s["S2-02"]: "S2-002"}
        assert _numbers(c, c2) == {c2s["001"]: "C2-001", c2s["002"]: "C2-002", c2s["003"]: "C2-003"}
        assert _numbers(c, gone) == {gone_space: "Old-1"}
        zones = dict(c.execute(text("SELECT id, name FROM parking_zones")).all())
        assert zones[s2] == "S2"
        nexts = dict(c.execute(text("SELECT id, next_space_number FROM parking_zones")).all())
        assert (nexts[c1], nexts[s2], nexts[c2], nexts[d1]) == (6, 3, 4, 3)
        # The disabled space stays disabled, with its reason.
        assert c.execute(
            text("SELECT status, disabled_reason FROM parking_spaces WHERE id = :i"),
            {"i": c1s["C1-05"]},
        ).one() == ("disabled", "Pillar repair")
        # Registration, card and hold still point at the same space.
        assert (
            c.scalar(
                text("SELECT space_id FROM parking_allocations WHERE id = :i"), {"i": allocation}
            )
            == c1s["C1-04"]
        )
        assert (
            c.scalar(text("SELECT allocation_id FROM parking_cards WHERE id = :i"), {"i": card})
            == allocation
        )
        assert (
            c.scalar(text("SELECT space_id FROM parking_space_holds WHERE id = :i"), {"i": hold})
            == c1s["C1-10"]
        )
        # What the app does when D1 grows by one after the upgrade.
        d1_new = _space(c, tenant, d1, "D1-003")
        c.execute(text("UPDATE parking_zones SET next_space_number = 4 WHERE id = :z"), {"z": d1})

    command.downgrade(config, "0043")
    with engine.begin() as c:
        assert _numbers(c, c1) == {v: k for k, v in c1s.items()}
        assert _numbers(c, s2) == {v: k for k, v in s2s.items()}
        assert _numbers(c, c2) == {v: k for k, v in c2s.items()}
        assert _numbers(c, gone) == {gone_space: "Old-1"}
        restored = _numbers(c, d1)
        assert restored[d1s["D1-003"]] == "D1-003"
        assert restored[d1s["D1-010"]] == "D1-010"
        # The space made after the upgrade must still have a number of its own.
        assert restored[d1_new] not in {"D1-003", "D1-010"}
        flags = dict(c.execute(text("SELECT id, capacity_only FROM parking_zones")).all())
        assert flags[c2] is True
        assert flags[c1] is False

    command.upgrade(config, "head")
    with engine.begin() as c:
        assert _numbers(c, c1)[c1s["C1-04"]] == "C1-003"
