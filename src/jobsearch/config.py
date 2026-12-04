"""Settings loaded from environment variables or a local `.env` file."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    cv_master_path: Path | None = None
    db_path: Path = Path("data/jobsearch.db")
    config_path: Path = Path("config.yaml")


def get_settings() -> Settings:
    return Settings()
