from pathlib import Path

from fastapi.testclient import TestClient

from deeco.core.config import Settings
from deeco.main import create_app


def test_api_serves_exported_frontend_without_shadowing_api_routes(tmp_path: Path) -> None:
    static = tmp_path / "out"
    (static / "users").mkdir(parents=True)
    (static / "index.html").write_text("<h1>home</h1>")
    (static / "users" / "index.html").write_text("<h1>users</h1>")
    settings = Settings(
        _env_file=None, static_dir=str(static), database_url=f"sqlite:///{tmp_path / 'a.db'}"
    )
    with TestClient(create_app(settings)) as client:
        assert "home" in client.get("/").text
        assert "users" in client.get("/users/").text
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/api/v1/platform/me").status_code == 401
