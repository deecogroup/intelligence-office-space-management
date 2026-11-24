from pathlib import Path

from fastapi.testclient import TestClient

from deeco.core.config import Settings
from deeco.main import create_app


def test_ready(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_ready_returns_503_when_database_is_unreachable(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'missing' / 'x.db'}"
    with TestClient(create_app(Settings(_env_file=None, database_url=url))) as c:
        response = c.get("/health/ready")
    assert response.status_code == 503
