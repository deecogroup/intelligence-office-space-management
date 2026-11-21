import pytest
from fastapi.testclient import TestClient


def test_create_get_and_list_user(client: TestClient) -> None:
    response = client.post(
        "/api/v1/users", json={"email": "Alice@Example.com", "full_name": "  Alice Nguyen  "}
    )
    assert response.status_code == 201
    user = response.json()
    assert user["email"] == "alice@example.com"
    assert user["full_name"] == "Alice Nguyen"
    assert user["is_active"] is True
    assert user["created_at"]
    assert "password" not in user
    detail = client.get(f"/api/v1/users/{user['id']}")
    assert detail.status_code == 200
    assert detail.json() == user
    listing = client.get("/api/v1/users")
    assert listing.status_code == 200
    assert listing.json() == [user]


def test_duplicate_email_is_case_insensitive_and_recovers(client: TestClient) -> None:
    payload = {"email": "alice@example.com", "full_name": "Alice"}
    assert client.post("/api/v1/users", json=payload).status_code == 201
    duplicate = client.post("/api/v1/users", json={**payload, "email": "ALICE@example.com"})
    assert duplicate.status_code == 409
    assert (
        client.post("/api/v1/users", json={**payload, "email": "bob@example.com"}).status_code
        == 201
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "full_name": "Alice"},
        {"email": "alice@example.com", "full_name": "  "},
        {"email": "alice@example.com", "full_name": "x" * 121},
        {"full_name": "Alice"},
    ],
)
def test_invalid_user(client: TestClient, payload: dict) -> None:
    assert client.post("/api/v1/users", json=payload).status_code == 422


def test_missing_user_and_pagination(client: TestClient) -> None:
    assert client.get("/api/v1/users/99999").status_code == 404
    for name in ["alice", "bob", "carol"]:
        assert (
            client.post(
                "/api/v1/users", json={"email": f"{name}@example.com", "full_name": name}
            ).status_code
            == 201
        )
    response = client.get("/api/v1/users", params={"offset": 1, "limit": 1})
    assert response.status_code == 200
    assert [user["email"] for user in response.json()] == ["bob@example.com"]
    assert client.get("/api/v1/users", params={"limit": 101}).status_code == 422
