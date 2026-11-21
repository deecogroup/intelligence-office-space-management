import pytest
from fastapi.testclient import TestClient


def test_create_read_and_list_workspace(client: TestClient) -> None:
    created = client.post("/api/v1/workspaces", json={"name": "  Floor 1  "})
    assert created.status_code == 201
    workspace = created.json()
    assert workspace["name"] == "Floor 1"
    response = client.get(f"/api/v1/workspaces/{workspace['id']}")
    assert response.status_code == 200
    assert response.json() == workspace
    assert client.get("/api/v1/workspaces").json() == [workspace]


def test_duplicate_workspace_is_conflict_and_session_recovers(client: TestClient) -> None:
    assert client.post("/api/v1/workspaces", json={"name": "Floor 1"}).status_code == 201
    duplicate = client.post("/api/v1/workspaces", json={"name": "Floor 1"})
    assert duplicate.status_code == 409
    assert client.post("/api/v1/workspaces", json={"name": "Floor 2"}).status_code == 201


def test_missing_workspace(client: TestClient) -> None:
    assert client.get("/api/v1/workspaces/999").status_code == 404


@pytest.mark.parametrize("name", ["", "  ", "x" * 121])
def test_invalid_workspace_name(client: TestClient, name: str) -> None:
    assert client.post("/api/v1/workspaces", json={"name": name}).status_code == 422


def test_pagination_and_validation(client: TestClient) -> None:
    for name in ["A", "B", "C"]:
        assert client.post("/api/v1/workspaces", json={"name": name}).status_code == 201
    response = client.get("/api/v1/workspaces", params={"offset": 1, "limit": 1})
    assert response.status_code == 200
    assert [item["name"] for item in response.json()] == ["B"]
    assert client.get("/api/v1/workspaces", params={"limit": 101}).status_code == 422
    assert client.get("/api/v1/workspaces", params={"offset": -1}).status_code == 422
