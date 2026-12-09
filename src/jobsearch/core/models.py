"""Normalized job posting model shared by every source connector."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, Field, HttpUrl, field_validator

from jobsearch.core.normalize import (
    canonical_url,
    content_key,
    normalize_company,
    normalize_title,
)


class Modality(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"


class SalaryPeriod(StrEnum):
    HOUR = "hour"
    MONTH = "month"
    YEAR = "year"


class PostingStatus(StrEnum):
    """Lifecycle of a posting from the user's point of view."""

    NEW = "new"
    DISCARDED = "discarded"
    APPLIED = "applied"
    RESPONSE = "response"
    INTERVIEW = "interview"
    REJECTED = "rejected"


def utc_now() -> datetime:
    return datetime.now(UTC)


class JobPosting(BaseModel):
    """A job posting as produced by a source connector, before it is stored."""

    source: str = Field(min_length=1)
    external_id: str | None = None
    url: HttpUrl
    title: str = Field(min_length=1)
    company: str = Field(min_length=1)
    description: str = ""
    location: str | None = None
    modality: Modality | None = None
    salary_min: int | None = Field(default=None, ge=0)
    salary_max: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    salary_period: SalaryPeriod | None = None
    skills: list[str] = Field(default_factory=list)
    language: str | None = None
    published_at: AwareDatetime | None = None
    fetched_at: AwareDatetime = Field(default_factory=utc_now)
    expires_at: AwareDatetime | None = None  # when the source says the job closes

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, value: str | None) -> str | None:
        return value.upper() if value else value

    @property
    def canonical_url(self) -> str:
        return canonical_url(str(self.url))

    @property
    def title_key(self) -> str:
        return normalize_title(self.title)

    @property
    def company_key(self) -> str:
        return normalize_company(self.company)

    @property
    def content_key(self) -> str:
        return content_key(self.company, self.title, self.description)


class StoredPosting(JobPosting):
    """A posting read back from the database."""

    id: int
    status: PostingStatus
    first_seen_at: AwareDatetime
    possible_duplicate_of: int | None = None
    reposted_from: int | None = None
    times_seen: int = 1


class StatusEvent(BaseModel):
    posting_id: int
    status: PostingStatus
    occurred_at: AwareDatetime
    note: str | None = None
