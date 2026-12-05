"""Settings loaded from environment variables or a local `.env` file."""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_db_path() -> Path:
    """Local data lives in the user's home folder, outside the repository."""
    return Path.home() / ".jobsearch" / "jobsearch.db"


def default_cv_output_dir() -> Path:
    """Generated CVs hold personal data, so they also live outside the repository."""
    return Path.home() / ".jobsearch" / "cv"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    cv_master_path: Path | None = None
    db_path: Path = Field(default_factory=default_db_path)
    config_path: Path = Path("config.yaml")

    # Contact details printed on generated CVs (personal data: only in .env).
    cv_full_name: str | None = None
    cv_email: str | None = None
    cv_phone: str | None = None
    cv_linkedin: str | None = None
    cv_github: str | None = None
    cv_location_es: str | None = None
    cv_location_en: str | None = None
    cv_output_dir: Path = Field(default_factory=default_cv_output_dir)

    # Mailbox with the LinkedIn and Laborum job alerts (IMAP over SSL, read-only).
    imap_host: str | None = None
    imap_user: str | None = None
    imap_password: SecretStr | None = None
    imap_folder: str = "INBOX"


def get_settings() -> Settings:
    return Settings()
