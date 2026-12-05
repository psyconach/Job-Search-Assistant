"""Remote OK connector (public JSON API, no key).

Terms (first item of every API response and https://remoteok.com/legal): name Remote OK as the
source and link back to the posting on remoteok.com with a followed link (no ``nofollow``);
the Remote OK logo must not be used. The API is a single feed with the newest ~100 jobs and no
search or paging, so a run is exactly one request; filtering by keyword happens here. The
client never sends more than one request per ``min_interval`` seconds, backs off on HTTP 429
and sends an honest User-Agent.
"""

from __future__ import annotations

import html
import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import yaml
from pydantic import ValidationError

from jobsearch.core.models import JobPosting, Modality, SalaryPeriod, utc_now
from jobsearch.sources.common import USER_AGENT, html_to_text, retry_after

SOURCE = "remoteok"
API_URL = "https://remoteok.com/api"
SITE_URL = "https://remoteok.com"
_HOSTS = frozenset({"remoteok.com", "www.remoteok.com"})

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FeedConfig:
    """Which Remote OK jobs to keep (`sources.remoteok` in config.yaml).

    A job is kept when any keyword appears as a whole word in its title or matches one of its
    tags (case-insensitive). An empty list keeps every job in the feed.
    """

    keywords: tuple[str, ...] = ("python",)

    def __post_init__(self) -> None:
        if any(not k.strip() for k in self.keywords):
            raise ValueError("sources.remoteok.keywords cannot contain empty terms")

    def matches(self, title: str, tags: list[str]) -> bool:
        if not self.keywords:
            return True
        haystack = " ".join([title, *tags]).lower()
        return any(
            re.search(rf"(?<!\w){re.escape(keyword.strip().lower())}(?!\w)", haystack)
            for keyword in self.keywords
        )


def load_feed_config(config_path: Path) -> FeedConfig:
    """Read `sources.remoteok` from config.yaml; defaults when the file or key is missing."""
    if not config_path.is_file():
        return FeedConfig()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    section = (data.get("sources") or {}).get("remoteok") or {}
    unknown = set(section) - set(FeedConfig.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown keys in sources.remoteok: {', '.join(sorted(unknown))}")
    if "keywords" in section:
        section["keywords"] = tuple(str(k) for k in section["keywords"] or ())
    return FeedConfig(**section)


# -- parsing ---------------------------------------------------------------


def _clean(value: Any) -> str:
    """Plain single-line text; the feed sometimes HTML-escapes titles and company names."""
    return " ".join(html.unescape(value).split()) if isinstance(value, str) else ""


def _tags(value: Any) -> list[str]:
    tags: list[str] = []
    for tag in value if isinstance(value, list) else []:
        cleaned = _clean(tag)
        if cleaned and cleaned.lower() not in (t.lower() for t in tags):
            tags.append(cleaned)
    return tags


def _salary(value: Any) -> int | None:
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value)
    return int(value) if isinstance(value, int | float) and value > 0 else None


def _published_at(item: dict[str, Any]) -> datetime | None:
    epoch = item.get("epoch")
    if isinstance(epoch, int | float) and epoch > 0:
        return datetime.fromtimestamp(epoch, UTC)
    try:
        parsed = datetime.fromisoformat(str(item.get("date") or ""))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _url(item: dict[str, Any]) -> str | None:
    """Posting page on remoteok.com (required by the terms); built from the id if missing."""
    url = item.get("url")
    if isinstance(url, str) and urlsplit(url).hostname in _HOSTS:
        return url
    return f"{SITE_URL}/remote-jobs/{item['id']}" if item.get("id") else None


def is_job(item: Any) -> bool:
    """False for the legal notice that opens every response and for anything without an id."""
    return isinstance(item, dict) and "legal" not in item and bool(item.get("id"))


def parse_job(item: dict[str, Any], fetched_at: datetime | None = None) -> JobPosting:
    """Turn one job of the feed into a posting.

    Every job is remote. Salaries are published in US dollars per year and `0` means none.
    Raises ValueError when a required field (title, company, id) is missing.
    """
    salary_min, salary_max = _salary(item.get("salary_min")), _salary(item.get("salary_max"))
    has_salary = salary_min is not None or salary_max is not None
    location = _clean(item.get("location")).strip(" ,;") or None
    try:
        return JobPosting(
            source=SOURCE,
            external_id=str(item["id"]) if item.get("id") else None,
            url=_url(item),
            title=_clean(item.get("position")),
            company=_clean(item.get("company")),
            description=html_to_text(item.get("description")),
            location=location,
            modality=Modality.REMOTE,
            salary_min=salary_min,
            salary_max=salary_max,
            currency="USD" if has_salary else None,
            salary_period=SalaryPeriod.YEAR if has_salary else None,
            skills=_tags(item.get("tags")),
            published_at=_published_at(item),
            fetched_at=fetched_at or utc_now(),
        )
    except ValidationError as error:
        raise ValueError(f"job {item.get('id')!r} is not a valid posting: {error}") from error


# -- fetching --------------------------------------------------------------


@dataclass
class FetchReport:
    requests: int = 0
    jobs_seen: int = 0
    filtered_out: int = 0
    skipped: list[str] = field(default_factory=list)


class RemoteOKClient:
    """Polite client for the single public feed."""

    def __init__(
        self,
        http: httpx.Client | None = None,
        *,
        min_interval: float = 60.0,
        max_retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http = http or httpx.Client(timeout=20.0, follow_redirects=True)
        self.http.headers["User-Agent"] = USER_AGENT
        self.http.headers["Accept"] = "application/json"
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> RemoteOKClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _wait_turn(self) -> None:
        if self._last_request is not None:
            remaining = self.min_interval - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()

    def get_feed(self) -> list[Any]:
        for attempt in range(self.max_retries + 1):
            self._wait_turn()
            response = self.http.get(API_URL)
            if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
                response.raise_for_status()
                body = response.json()
                if not isinstance(body, list):
                    raise ValueError("Remote OK answered with something other than a job list")
                return body
            if attempt == self.max_retries:
                break
            delay = retry_after(response, default=30.0 * (attempt + 1))
            log.warning("Remote OK rate limit hit; waiting %.0f s", delay)
            self._sleep(delay)
        raise httpx.HTTPStatusError(
            "Remote OK kept answering 429 Too Many Requests",
            request=response.request,
            response=response,
        )

    def fetch(self, config: FeedConfig, report: FetchReport | None = None) -> Iterator[JobPosting]:
        """Postings from the feed that match the configured keywords, each job once."""
        report = report if report is not None else FetchReport()
        body = self.get_feed()
        report.requests += 1
        fetched_at = utc_now()
        seen: set[str] = set()
        for item in body:
            if not is_job(item):
                continue
            job_id = str(item["id"])
            if job_id in seen:
                continue
            seen.add(job_id)
            report.jobs_seen += 1
            if not config.matches(_clean(item.get("position")), _tags(item.get("tags"))):
                report.filtered_out += 1
                continue
            try:
                yield parse_job(item, fetched_at)
            except ValueError as error:
                report.skipped.append(str(error))
                log.warning("Skipping Remote OK job: %s", error)
