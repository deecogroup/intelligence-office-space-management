from pathlib import Path

from fastapi.testclient import TestClient

from deeco.core.config import Settings
from deeco.main import create_app


def test_dev_user_is_returned_locally(client: TestClient) -> None:
    response = client.get("/api/v1/platform/me")
    assert response.status_code == 200
    assert response.json()["id"] == "dev-staff"


def test_auth_stub_refuses_outside_local(tmp_path: Path) -> None:
    for env in ("staging", "production"):
        settings = Settings(
            _env_file=None, app_env=env, database_url=f"sqlite:///{tmp_path / 'a.db'}"
        )
        with TestClient(create_app(settings)) as c:
            assert c.get("/api/v1/platform/me").status_code == 401
