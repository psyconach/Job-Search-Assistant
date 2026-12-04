"""Settings loaded from environment variables or a local `.env` file."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_db_path() -> Path:
    """Local data lives in the user's home folder, outside the repository."""
    return Path.home() / ".jobsearch" / "jobsearch.db"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    cv_master_path: Path | None = None
    db_path: Path = Field(default_factory=default_db_path)
    config_path: Path = Path("config.yaml")


def get_settings() -> Settings:
    return Settings()
