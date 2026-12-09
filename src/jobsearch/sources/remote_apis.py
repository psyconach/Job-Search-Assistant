"""Remotive, Himalayas and Jobicy connectors: public remote-job APIs without a key (JOB-028).

Terms read on 2026-12-08 (D-02):

- Remotive (github.com/remotive-com/remote-jobs-api): link back to the job on Remotive and
  name Remotive as the source; never pass jobs on to other job boards; "max. 4 times a day"
  and never more than 2 requests a minute. Jobs arrive 24 hours late.
- Himalayas (himalayas.app/api): show a link to the job on Himalayas; show jobs only in apps
  you operate and never pass them on; remove jobs once they expire; search answers may be
  cached up to 1 hour.
- Jobicy (jobicy.com/jobs-rss-feed): credit Jobicy as the source and keep its links;
  automated passes no more than once an hour; mark closed jobs unavailable.

So every posting keeps its source and the link to the job on that site (the panel shows
both) and nothing is sent anywhere. Each answer is cached on disk for as long as the source
asks (Remotive 6 h, Himalayas and Jobicy 1 h), so repeated runs do not hit the API; requests
in a run are spaced, HTTP 429 is honored with ``Retry-After`` and the User-Agent is honest.
Jobs past their closing date are not stored, and the panel hides stored ones once they close
(``expires_at``). None of these APIs returns skill tags, so the stack match of their jobs stays
unknown until JOB-022.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic import ValidationError

from jobsearch.core.models import JobPosting, Modality, SalaryPeriod, utc_now
from jobsearch.sources.common import USER_AGENT, html_to_text, retry_after

REMOTIVE, HIMALAYAS, JOBICY = "remotive", "himalayas", "jobicy"
NAMES = {REMOTIVE: "Remotive", HIMALAYAS: "Himalayas", JOBICY: "Jobicy"}
SITES = {
    REMOTIVE: "https://remotive.com",
    HIMALAYAS: "https://himalayas.app",
    JOBICY: "https://jobicy.com",
}
API_URLS = {
    REMOTIVE: "https://remotive.com/api/remote-jobs",
    HIMALAYAS: "https://himalayas.app/jobs/api/search",
    JOBICY: "https://jobicy.com/api/jobs",
}
CACHE_HOURS = {REMOTIVE: 6.0, HIMALAYAS: 1.0, JOBICY: 1.0}
_PERIODS = {
    "hour": SalaryPeriod.HOUR,
    "hourly": SalaryPeriod.HOUR,
    "month": SalaryPeriod.MONTH,
    "monthly": SalaryPeriod.MONTH,
    "year": SalaryPeriod.YEAR,
    "yearly": SalaryPeriod.YEAR,
    "annual": SalaryPeriod.YEAR,
}

log = logging.getLogger(__name__)


# -- configuration ---------------------------------------------------------


def _check_terms(name: str, values: tuple[str, ...]) -> None:
    if any(not value.strip() for value in values):
        raise ValueError(f"{name} cannot contain empty terms")


@dataclass(frozen=True)
class RemotiveConfig:
    """`sources.remotive`: one category, then jobs naming a keyword ([] keeps every job)."""

    category: str = "software-dev"
    keywords: tuple[str, ...] = ("python",)

    def __post_init__(self) -> None:
        _check_terms("sources.remotive.keywords", self.keywords)


@dataclass(frozen=True)
class HimalayasConfig:
    """`sources.himalayas`: one search per query, jobs open to candidates in ``country``."""

    queries: tuple[str, ...] = ("python",)
    country: str = "CL"  # ISO alpha-2 code or country name
    max_pages: int = 1  # 20 jobs per page

    def __post_init__(self) -> None:
        if not self.queries:
            raise ValueError("sources.himalayas.queries needs at least one term")
        _check_terms("sources.himalayas.queries", self.queries)
        if not 1 <= self.max_pages <= 5:
            raise ValueError("sources.himalayas.max_pages must be between 1 and 5")


@dataclass(frozen=True)
class JobicyConfig:
    """`sources.jobicy`: one request per region in an industry, then keywords."""

    geos: tuple[str, ...] = ("latam", "anywhere")
    industry: str = "engineering"
    keywords: tuple[str, ...] = ("python",)

    def __post_init__(self) -> None:
        if not self.geos:
            raise ValueError("sources.jobicy.geos needs at least one region")
        _check_terms("sources.jobicy.geos", self.geos)
        _check_terms("sources.jobicy.keywords", self.keywords)


_CONFIGS: dict[str, type] = {
    REMOTIVE: RemotiveConfig,
    HIMALAYAS: HimalayasConfig,
    JOBICY: JobicyConfig,
}


def load_config(source: str, config_path: Path) -> Any:
    """Read `sources.<source>` from config.yaml; defaults when the file or key is missing."""
    cls = _CONFIGS[source]
    if not config_path.is_file():
        return cls()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    section = dict((data.get("sources") or {}).get(source) or {})
    unknown = set(section) - set(cls.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown keys in sources.{source}: {', '.join(sorted(unknown))}")
    defaults = cls()
    for key, value in section.items():
        if isinstance(getattr(defaults, key), tuple):
            section[key] = tuple(str(v) for v in value or ())
    return cls(**section)


# -- parsing ---------------------------------------------------------------


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _money(value: Any) -> int | None:
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if value > 0 else None


def _when(value: Any) -> datetime | None:
    """A date from Unix seconds or ISO 8601 (UTC when no offset is given)."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC) if value > 0 else None
    try:
        parsed = datetime.fromisoformat(str(value or "").strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _salary(low: Any, high: Any, currency: Any, period: Any) -> dict[str, Any]:
    """Salary fields, or none when the amount, a 3-letter currency or a known period is missing.

    Weekly or fortnightly pay has no period here, so it is left out.
    """
    low, high = _money(low), _money(high)
    code, per = _text(currency).upper(), _PERIODS.get(_text(period).lower())
    if (low is None and high is None) or per is None or len(code) != 3:
        return {}
    return {"salary_min": low, "salary_max": high, "currency": code, "salary_period": per}


def _posting(source: str, item_id: Any, **fields: Any) -> JobPosting:
    try:
        return JobPosting(source=source, modality=Modality.REMOTE, **fields)
    except ValidationError as error:
        raise ValueError(f"{NAMES[source]} job {item_id!r} is not a valid posting") from error


def parse_remotive(item: dict[str, Any], fetched_at: datetime) -> JobPosting:
    """A Remotive job; its salary is free text, so it is not read."""
    return _posting(
        REMOTIVE,
        item.get("id"),
        external_id=str(item["id"]) if item.get("id") else None,
        url=item.get("url"),
        title=_text(item.get("title")),
        company=_text(item.get("company_name")),
        description=html_to_text(item.get("description")),
        location=_text(item.get("candidate_required_location")) or None,
        published_at=_when(item.get("publication_date")),
        fetched_at=fetched_at,
    )


def parse_himalayas(item: dict[str, Any], fetched_at: datetime) -> JobPosting:
    """A Himalayas job; ``guid`` is its page on himalayas.app (the link its terms require)."""
    countries = [_text(c) for c in item.get("locationRestrictions") or [] if _text(c)]
    return _posting(
        HIMALAYAS,
        item.get("guid"),
        external_id=_text(item.get("guid")) or None,
        url=item.get("guid"),
        title=_text(item.get("title")),
        company=_text(item.get("companyName")),
        description=html_to_text(item.get("description")) or _text(item.get("excerpt")),
        location=", ".join(countries) or "Worldwide",
        published_at=_when(item.get("pubDate")),
        expires_at=_when(item.get("expiryDate")),
        fetched_at=fetched_at,
        **_salary(
            item.get("minSalary"),
            item.get("maxSalary"),
            item.get("currency"),
            item.get("salaryPeriod"),
        ),
    )


def parse_jobicy(item: dict[str, Any], fetched_at: datetime) -> JobPosting:
    """A Jobicy job; ``jobGeo`` lists the regions where candidates may live."""
    regions = [_text(part) for part in str(item.get("jobGeo") or "").split(",")]
    return _posting(
        JOBICY,
        item.get("id"),
        external_id=str(item["id"]) if item.get("id") else None,
        url=item.get("url"),
        title=_text(item.get("jobTitle")),
        company=_text(item.get("companyName")),
        description=html_to_text(item.get("jobDescription")) or _text(item.get("jobExcerpt")),
        location=", ".join(r for r in regions if r) or None,
        published_at=_when(item.get("pubDate")),
        expires_at=_when(item.get("expiryDate")),
        fetched_at=fetched_at,
        **_salary(
            item.get("salaryMin"),
            item.get("salaryMax"),
            item.get("salaryCurrency"),
            item.get("salaryPeriod"),
        ),
    )


_PARSERS: dict[str, Callable[[dict[str, Any], datetime], JobPosting]] = {
    REMOTIVE: parse_remotive,
    HIMALAYAS: parse_himalayas,
    JOBICY: parse_jobicy,
}


def _mentions(keywords: tuple[str, ...], *texts: str) -> bool:
    """True when any keyword appears as a whole word in the texts (or there are none)."""
    if not keywords:
        return True
    haystack = " ".join(texts).lower()
    return any(
        re.search(rf"(?<!\w){re.escape(keyword.strip().lower())}(?!\w)", haystack)
        for keyword in keywords
    )


# -- fetching --------------------------------------------------------------


@dataclass
class FetchReport:
    requests: int = 0
    cached: int = 0  # answers reused from the disk cache
    jobs_seen: int = 0
    filtered_out: int = 0
    expired: int = 0
    skipped: list[str] = field(default_factory=list)


class RemoteAPIClient:
    """Polite client for one of the three APIs, with a disk cache per request."""

    def __init__(
        self,
        source: str,
        cache_dir: Path,
        http: httpx.Client | None = None,
        *,
        min_interval: float = 30.0,
        max_retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        if source not in NAMES:
            raise ValueError(f"unknown remote API {source!r}")
        self.source = source
        self.cache_dir = cache_dir / source
        self.http = http or httpx.Client(timeout=20.0, follow_redirects=True)
        self.http.headers["User-Agent"] = USER_AGENT
        self.http.headers["Accept"] = "application/json"
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._now = now
        self._last_request: float | None = None

    @property
    def name(self) -> str:
        return NAMES[self.source]

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> RemoteAPIClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _wait_turn(self) -> None:
        if self._last_request is not None:
            remaining = self.min_interval - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()

    def _cache_file(self, params: dict[str, Any]) -> Path:
        key = json.dumps([API_URLS[self.source], sorted(params.items())], default=str)
        return self.cache_dir / f"{hashlib.sha256(key.encode()).hexdigest()[:24]}.json"

    def _from_cache(self, path: Path) -> Any | None:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            saved_at = datetime.fromisoformat(saved["saved_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if self._now() - saved_at >= timedelta(hours=CACHE_HOURS[self.source]):
            return None
        return saved.get("body")

    def _request(self, params: dict[str, Any]) -> Any:
        for attempt in range(self.max_retries + 1):
            self._wait_turn()
            response = self.http.get(API_URLS[self.source], params=params)
            if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
                response.raise_for_status()
                try:
                    return response.json()
                except ValueError as error:
                    raise ValueError(f"{self.name} answered with invalid JSON") from error
            if attempt == self.max_retries:
                break
            delay = retry_after(response, default=60.0 * (attempt + 1))
            log.warning("%s rate limit hit; waiting %.0f s", self.name, delay)
            self._sleep(delay)
        raise httpx.HTTPStatusError(
            f"{self.name} kept answering 429 Too Many Requests",
            request=response.request,
            response=response,
        )

    def get_jobs(self, params: dict[str, Any], report: FetchReport) -> list[dict[str, Any]]:
        """The jobs of one answer, from the cache while it is fresh."""
        path = self._cache_file(params)
        body = self._from_cache(path)
        if body is None:
            body = self._request(params)
            report.requests += 1
            path.parent.mkdir(parents=True, exist_ok=True)
            saved = {"saved_at": self._now().isoformat(), "body": body}
            path.write_text(json.dumps(saved), encoding="utf-8")
        else:
            report.cached += 1
        jobs = body.get("jobs") if isinstance(body, dict) else None
        if not isinstance(jobs, list):
            raise ValueError(f"{self.name} answered without a job list")
        return [job for job in jobs if isinstance(job, dict)]

    def _requests(self, config: Any) -> list[dict[str, Any]]:
        if self.source == REMOTIVE:
            return [{"category": config.category}]
        if self.source == HIMALAYAS:
            return [
                {"q": query, "country": config.country, "page": page}
                for query in config.queries
                for page in range(1, config.max_pages + 1)
            ]
        return [{"count": 100, "geo": geo, "industry": config.industry} for geo in config.geos]

    def fetch(self, config: Any, report: FetchReport | None = None) -> Iterator[JobPosting]:
        """Open postings that match the configuration, each job once."""
        report = report if report is not None else FetchReport()
        fetched_at = self._now()
        keywords = getattr(config, "keywords", ())  # Himalayas searches on the server
        seen: set[str] = set()
        for params in self._requests(config):
            for item in self.get_jobs(params, report):
                key = str(item.get("id") or item.get("guid") or "")
                if key and key in seen:
                    continue
                seen.add(key)
                report.jobs_seen += 1
                try:
                    posting = _PARSERS[self.source](item, fetched_at)
                except ValueError as error:
                    report.skipped.append(str(error))
                    log.warning("Skipping %s job: %s", self.name, error)
                    continue
                if posting.expires_at is not None and posting.expires_at <= fetched_at:
                    report.expired += 1
                elif not _mentions(keywords, posting.title, posting.description):
                    report.filtered_out += 1
                else:
                    yield posting
