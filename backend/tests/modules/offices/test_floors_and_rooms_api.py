"""DC-75 office spaces: floors, plan images and rooms through the API.

They run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL.
"""

import io
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from deeco.core.exceptions import BusinessRuleError
from deeco.modules.offices import service

TENANT = uuid.UUID("b7ac05db-664e-5fad-af7b-6e3812e93557")
OTHER_TENANT = uuid.UUID("00000000-0000-4000-8000-000000000002")
HEADERS = {"X-Tenant-Id": str(TENANT)}
API = "/api/v1/offices"
SQUARE = [[0.1, 0.1], [0.4, 0.1], [0.4, 0.3], [0.1, 0.3]]


def image_bytes(fmt: str = "PNG", size: tuple[int, int] = (40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, format=fmt)
    return buffer.getvalue()


def add_floor(client: TestClient, name: str = "Floor 3", **extra) -> dict:
    response = client.post(f"{API}/floors", json={"name": name, **extra}, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def upload(client: TestClient, floor_id: str, data: bytes, filename: str = "plan.png"):
    return client.put(
        f"{API}/floors/{floor_id}/plan",
        files={"file": (filename, data, "application/octet-stream")},
        headers=HEADERS,
    )


def room_body(**extra) -> dict:
    return {
        "name": "Room 3.02",
        "kind": "private_office",
        "max_seats": 6,
        "area_m2": "25.00",
        "monthly_fee": 15_000_000,
        **extra,
    }


def add_room(client: TestClient, floor_id: str, **extra) -> dict:
    response = client.post(
        f"{API}/floors/{floor_id}/rooms", json=room_body(**extra), headers=HEADERS
    )
    assert response.status_code == 201, response.text
    return response.json()


# Floors


def test_floors_are_listed_by_sort_order_then_name(client: TestClient) -> None:
    add_floor(client, "Floor 5", sort_order=5)
    add_floor(client, "  ground   floor ", sort_order=0)
    add_floor(client, "Floor 3", sort_order=3)
    floors = client.get(f"{API}/floors", headers=HEADERS).json()
    assert [f["name"] for f in floors] == ["ground floor", "Floor 3", "Floor 5"]
    assert floors[0] | {"id": None} == {
        "id": None,
        "name": "ground floor",
        "sort_order": 0,
        "status": "active",
        "room_count": 0,
        "rooms_to_check": 0,
        "plan": None,
    }


def test_a_floor_name_is_unique_in_any_case(client: TestClient) -> None:
    add_floor(client, "Floor 3")
    response = client.post(f"{API}/floors", json={"name": "FLOOR 3"}, headers=HEADERS)
    assert response.status_code == 409
    assert response.json()["detail"] == "There is already a floor named Floor 3."
    other = add_floor(client, "Floor 4")
    rename = client.patch(f"{API}/floors/{other['id']}", json={"name": "floor 3"}, headers=HEADERS)
    assert rename.status_code == 409


def test_a_floor_is_renamed_and_deactivated(client: TestClient) -> None:
    floor = add_floor(client)
    response = client.patch(
        f"{API}/floors/{floor['id']}",
        json={"name": "Floor 3A", "status": "inactive"},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    assert (response.json()["name"], response.json()["status"]) == ("Floor 3A", "inactive")


def test_a_floor_with_rooms_is_not_deleted(client: TestClient) -> None:
    floor = add_floor(client)
    room = add_room(client, floor["id"])
    response = client.delete(f"{API}/floors/{floor['id']}", headers=HEADERS)
    assert response.status_code == 422
    assert client.delete(f"{API}/rooms/{room['id']}", headers=HEADERS).status_code == 204
    assert upload(client, floor["id"], image_bytes()).status_code == 200
    assert client.delete(f"{API}/floors/{floor['id']}", headers=HEADERS).status_code == 204
    assert client.get(f"{API}/floors", headers=HEADERS).json() == []


def test_another_tenant_never_sees_the_floor(client: TestClient) -> None:
    floor = add_floor(client)
    other = {"X-Tenant-Id": str(OTHER_TENANT)}
    assert client.get(f"{API}/floors", headers=other).json() == []
    assert client.get(f"{API}/floors/{floor['id']}", headers=other).status_code == 404
    assert client.get(f"{API}/floors/{floor['id']}/rooms", headers=other).status_code == 404


# Plan images


def test_the_plan_is_uploaded_and_served(client: TestClient) -> None:
    floor = add_floor(client)
    data = image_bytes("PNG", (400, 300))
    response = upload(client, floor["id"], data, filename="whatever.bin")
    assert response.status_code == 200, response.text
    plan = response.json()["plan"]
    assert (plan["content_type"], plan["width"], plan["height"], plan["size_bytes"]) == (
        "image/png",
        400,
        300,
        len(data),
    )
    served = client.get(f"{API}/floors/{floor['id']}/plan", headers=HEADERS)
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert served.content == data


def test_a_floor_without_a_plan_answers_404(client: TestClient) -> None:
    floor = add_floor(client)
    response = client.get(f"{API}/floors/{floor['id']}/plan", headers=HEADERS)
    assert response.status_code == 404
    assert response.json()["detail"] == "This floor has no plan yet."


@pytest.mark.parametrize(
    ("data", "detail"),
    [
        (b"", "The file is empty."),
        (b"not an image, whatever its name says", "Upload the plan as a PNG, JPEG or WebP image."),
        (image_bytes("GIF"), "Upload the plan as a PNG, JPEG or WebP image."),
        (image_bytes("PNG")[:60], "The image could not be read. It may be damaged."),
    ],
)
def test_a_file_that_is_not_a_plan_image_is_refused(
    client: TestClient, data: bytes, detail: str
) -> None:
    floor = add_floor(client)
    response = upload(client, floor["id"], data, filename="plan.png")
    assert response.status_code == 422
    assert response.json()["detail"] == detail


def test_a_plan_over_10_mb_is_refused(client: TestClient) -> None:
    floor = add_floor(client)
    response = upload(client, floor["id"], b"\x89PNG" + b"0" * service.PLAN_MAX_BYTES)
    assert response.status_code == 422
    assert response.json()["detail"] == "The plan image can be at most 10 MB."


@pytest.mark.parametrize(
    ("fmt", "content_type"),
    [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")],
)
def test_png_jpeg_and_webp_are_read(fmt: str, content_type: str) -> None:
    assert service.read_plan_image(image_bytes(fmt, (64, 48))) == (content_type, 64, 48)


def test_a_huge_image_is_refused_before_it_is_decoded(monkeypatch) -> None:
    monkeypatch.setattr(service, "PLAN_MAX_PIXELS", 100)
    with pytest.raises(BusinessRuleError, match="100 megapixels"):
        service.read_plan_image(image_bytes("PNG", (20, 20)))


def test_a_new_plan_marks_the_outlined_rooms_to_check(client: TestClient) -> None:
    floor = add_floor(client)
    upload(client, floor["id"], image_bytes())
    outlined = add_room(client, floor["id"], name="3.01", outline=SQUARE)
    add_room(client, floor["id"], name="3.02")
    response = upload(client, floor["id"], image_bytes("JPEG", (800, 600)))
    assert response.json()["rooms_to_check"] == 1
    assert response.json()["plan"]["content_type"] == "image/jpeg"
    rooms = {
        r["name"]: r
        for r in client.get(f"{API}/floors/{floor['id']}/rooms", headers=HEADERS).json()
    }
    assert (rooms["3.01"]["outline_to_check"], rooms["3.02"]["outline_to_check"]) == (True, False)
    # Drawing the outline again clears it.
    moved = [[x + 0.1, y] for x, y in SQUARE]
    fixed = client.patch(f"{API}/rooms/{outlined['id']}", json={"outline": moved}, headers=HEADERS)
    assert fixed.json()["outline_to_check"] is False
    assert fixed.json()["outline"] == [[0.2, 0.1], [0.5, 0.1], [0.5, 0.3], [0.2, 0.3]]
    assert client.get(f"{API}/floors/{floor['id']}", headers=HEADERS).json()["rooms_to_check"] == 0


# Rooms


def test_a_room_is_added_with_its_outline(client: TestClient) -> None:
    floor = add_floor(client)
    room = add_room(
        client,
        floor["id"],
        car_parking=1,
        scooter_parking=4,
        service_fee_per_m2=85_000,
        features=["lockable", "window", "window"],
        notes="  Corner room ",
        outline=[[0.123456, 0.5], [0.9, 0.5], [0.9, 0.99999]],
    )
    assert room | {"id": None, "floor_id": None} == {
        "id": None,
        "floor_id": None,
        "name": "Room 3.02",
        "kind": "private_office",
        "max_seats": 6,
        "car_parking": 1,
        "scooter_parking": 4,
        "area_m2": "25.00",
        "monthly_fee": 15_000_000,
        "service_fee_per_m2": 85_000,
        "monthly_service_fee": 2_125_000,
        "deposit_months": 2,
        "features": ["window", "lockable"],
        "notes": "Corner room",
        "outline": [[0.1235, 0.5], [0.9, 0.5], [0.9, 1.0]],
        "outline_source": "staff",
        "outline_to_check": False,
        "status": "active",
        # DC-77: nobody leases the room today.
        "occupancy": None,
    }
    assert client.get(f"{API}/floors/{floor['id']}", headers=HEADERS).json()["room_count"] == 1


def test_a_cowork_room_has_no_service_charge(client: TestClient) -> None:
    floor = add_floor(client)
    response = client.post(
        f"{API}/floors/{floor['id']}/rooms",
        json=room_body(kind="cowork", service_fee_per_m2=50_000),
        headers=HEADERS,
    )
    assert response.status_code == 422
    room = add_room(client, floor["id"], service_fee_per_m2=50_000)
    to_cowork = client.patch(f"{API}/rooms/{room['id']}", json={"kind": "cowork"}, headers=HEADERS)
    assert to_cowork.status_code == 422
    both = client.patch(
        f"{API}/rooms/{room['id']}",
        json={"kind": "cowork", "service_fee_per_m2": None, "monthly_fee": 2_500_000},
        headers=HEADERS,
    )
    assert both.status_code == 200, both.text
    assert (both.json()["kind"], both.json()["monthly_service_fee"]) == ("cowork", None)


@pytest.mark.parametrize(
    "outline",
    [
        [[0.1, 0.1], [0.2, 0.2]],  # two points
        [[0.1, 0.1], [1.5, 0.2], [0.3, 0.3]],  # off the plan
        [[0.1, 0.1, 0.1], [0.2, 0.2], [0.3, 0.3]],  # not a point
        [[0.1, 0.1]] * 51,  # too many points
    ],
)
def test_an_outline_off_the_plan_is_refused(client: TestClient, outline) -> None:
    floor = add_floor(client)
    response = client.post(
        f"{API}/floors/{floor['id']}/rooms", json=room_body(outline=outline), headers=HEADERS
    )
    assert response.status_code == 422


def test_a_room_name_is_unique_on_its_floor(client: TestClient) -> None:
    floor = add_floor(client)
    other_floor = add_floor(client, "Floor 4")
    add_room(client, floor["id"], name="3.01")
    add_room(client, other_floor["id"], name="3.01")
    response = client.post(
        f"{API}/floors/{floor['id']}/rooms", json=room_body(name=" 3.01 "), headers=HEADERS
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "This floor already has a room named 3.01."


def test_only_the_fields_sent_change(client: TestClient) -> None:
    floor = add_floor(client)
    room = add_room(client, floor["id"], notes="Old", outline=SQUARE)
    response = client.patch(
        f"{API}/rooms/{room['id']}",
        json={"max_seats": 8, "notes": None, "status": "inactive"},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    changed = response.json()
    assert (changed["max_seats"], changed["notes"], changed["status"]) == (8, None, "inactive")
    assert (changed["outline"], changed["monthly_fee"]) == (SQUARE, 15_000_000)
    removed = client.patch(f"{API}/rooms/{room['id']}", json={"outline": None}, headers=HEADERS)
    assert (removed.json()["outline"], removed.json()["outline_source"]) == (None, None)


def test_a_required_field_cannot_be_cleared(client: TestClient) -> None:
    floor = add_floor(client)
    room = add_room(client, floor["id"])
    response = client.patch(f"{API}/rooms/{room['id']}", json={"max_seats": None}, headers=HEADERS)
    assert response.status_code == 422
    assert response.json()["detail"] == "Max seats cannot be empty."


def test_the_service_charge_is_rounded_half_up_to_a_whole_dong() -> None:
    assert service.monthly_service_fee(3, Decimal("0.50")) == 2
    assert service.monthly_service_fee(85_000, Decimal("12.34")) == 1_048_900
    assert service.monthly_service_fee(None, Decimal("25")) is None
