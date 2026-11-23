from datetime import datetime

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "DeeCo Initiatives"
    database_url: str = "sqlite:///./deeco.db"

    # Mailbox polling (#41, US-01). The start time applies to an account's first run only;
    # set it to go-live so older mail is never read.
    channel_poll_interval_seconds: int = 30
    channel_poll_overlap_minutes: int = 10
    channel_poll_batch_size: int = 50
    channel_poll_start_at: datetime | None = None
