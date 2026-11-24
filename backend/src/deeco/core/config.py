from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "DeeCo Initiatives"
    # Safe default: only APP_ENV=local enables the development sign-in stub.
    app_env: str = "production"
    database_url: str = "sqlite:///./deeco.db"
    # Folder with the exported frontend. Set in the container image; unset when developing.
    static_dir: str | None = None
