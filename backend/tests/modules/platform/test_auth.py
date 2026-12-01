from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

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


def _staging(tmp_path: Path, **extra) -> TestClient:
    settings = Settings(
        _env_file=None,
        app_env="staging",
        database_url=f"sqlite:///{tmp_path / 'a.db'}",
        **extra,
    )
    return TestClient(create_app(settings))


def test_staging_tester_answers_without_a_session_when_switched_on(tmp_path: Path) -> None:
    with _staging(tmp_path, staging_test_user=True) as c:
        response = c.get("/api/v1/platform/me")
        assert response.status_code == 200
        assert response.json()["id"] == "staging-test"


def test_staging_without_the_switch_still_refuses(tmp_path: Path) -> None:
    with _staging(tmp_path) as c:
        assert c.get("/api/v1/platform/me").status_code == 401


def test_staging_tester_still_refuses_cross_site_writes(tmp_path: Path) -> None:
    with _staging(tmp_path, staging_test_user=True) as c:
        response = c.post(
            "/api/v1/requests/00000000-0000-0000-0000-000000000000/match-sender",
            headers={
                "Origin": "https://evil.example",
                "X-Tenant-Id": "00000000-0000-0000-0000-000000000001",
            },
        )
        assert response.status_code == 403


@pytest.mark.parametrize("env", ["local", "production", "development"])
def test_staging_tester_switch_is_refused_outside_staging(env: str) -> None:
    with pytest.raises(ValidationError, match="STAGING_TEST_USER"):
        Settings(_env_file=None, app_env=env, staging_test_user=True)
