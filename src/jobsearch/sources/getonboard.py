"""Get on Board connector (public API, no key).

Terms of use (https://www.getonbrd.com/about/tos#public-api-use): show "Get on Board" as the
source and link back to the original posting, apply only on their site, never train models on
the data, and keep under the rate limit (20 requests every 5 seconds per IP). This connector
waits between requests, backs off on HTTP 429 and sends an honest User-Agent.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic import ValidationError

from jobsearch import __version__
from jobsearch.core.models import JobPosting, Modality, SalaryPeriod, utc_now

SOURCE = "getonboard"
BASE_URL = "https://www.getonbrd.com/api/v0"
USER_AGENT = f"jobsearch/{__version__} (personal job search assistant; low volume)"
MAX_PER_PAGE = 120

log = logging.getLogger(__name__)

_MODALITIES = {
    "fully_remote": Modality.REMOTE,
    "remote_local": Modality.REMOTE,
    "temporarily_remote": Modality.REMOTE,
    "hybrid": Modality.HYBRID,
    "no_remote": Modality.ONSITE,
}

# Posting sections joined into the plain-text description, in display order.
_SECTIONS = (
    ("description_headline", "description"),
    ("functions_headline", "functions"),
    ("desirable_headline", "desirable"),
    ("benefits_headline", "benefits"),
)


@dataclass(frozen=True)
class SearchConfig:
    """What to ask Get on Board for (`sources.getonboard` in config.yaml)."""

    queries: tuple[str, ...] = ("python",)
    country_code: str | None = None
    remote: bool | None = None
    per_page: int = 50
    max_pages: int = 3

    def __post_init__(self) -> None:
        if not self.queries:
            raise ValueError("sources.getonboard.queries needs at least one search term")
        if not 1 <= self.per_page <= MAX_PER_PAGE:
            raise ValueError(f"sources.getonboard.per_page must be between 1 and {MAX_PER_PAGE}")
        if self.max_pages < 1:
            raise ValueError("sources.getonboard.max_pages must be at least 1")


def load_search_config(config_path: Path) -> SearchConfig:
    """Read `sources.getonboard` from config.yaml; defaults when the file or key is missing."""
    if not config_path.is_file():
        return SearchConfig()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    section = (data.get("sources") or {}).get("getonboard") or {}
    if "queries" in section:
        section["queries"] = tuple(str(q) for q in section["queries"] or ())
    allowed = set(SearchConfig.__dataclass_fields__)
    unknown = set(section) - allowed
    if unknown:
        raise ValueError(f"unknown keys in sources.getonboard: {', '.join(sorted(unknown))}")
    return SearchConfig(**section)


# -- parsing ---------------------------------------------------------------


class _TextExtractor(HTMLParser):
    _BLOCKS = frozenset({"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "tr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._BLOCKS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(html: str | None) -> str:
    """Plain text from the API's HTML snippets: one line per block, no empty lines."""
    if not html:
        return ""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line and line != "-")


def _description(attrs: dict[str, Any]) -> str:
    blocks = []
    for headline_key, body_key in _SECTIONS:
        body = html_to_text(attrs.get(body_key))
        if not body:
            continue
        headline = html_to_text(attrs.get(headline_key))
        blocks.append(f"{headline}\n{body}" if headline else body)
    return "\n\n".join(blocks)


def _modality(attrs: dict[str, Any]) -> Modality | None:
    modality = _MODALITIES.get(attrs.get("remote_modality") or "")
    if modality is None and attrs.get("remote") is True:
        return Modality.REMOTE
    return modality


def _expanded_names(relation: Any) -> list[str]:
    """Names from an expanded JSON:API relation; empty if it was not expanded."""
    data = relation.get("data") if isinstance(relation, dict) else None
    items = data if isinstance(data, list) else [data] if data else []
    names = (item.get("attributes", {}).get("name") for item in items if isinstance(item, dict))
    return [name.strip() for name in names if isinstance(name, str) and name.strip()]


def _salary(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and value > 0 else None


def parse_job(item: dict[str, Any], fetched_at: datetime | None = None) -> JobPosting:
    """Turn one job from the search endpoint (with `company` and `tags` expanded) into a posting.

    Salaries are published in US dollars per month. Raises ValueError when a required field
    (title, company, public URL) is missing.
    """
    attrs = item.get("attributes") or {}
    companies = _expanded_names(attrs.get("company"))
    if not companies:
        raise ValueError(f"job {item.get('id')!r} has no expanded company name")
    salary_min, salary_max = _salary(attrs.get("min_salary")), _salary(attrs.get("max_salary"))
    has_salary = salary_min is not None or salary_max is not None
    published = attrs.get("published_at")
    countries = [c for c in attrs.get("countries") or [] if isinstance(c, str) and c]
    try:
        return JobPosting(
            source=SOURCE,
            external_id=str(item["id"]) if item.get("id") else None,
            url=(item.get("links") or {}).get("public_url"),
            title=(attrs.get("title") or "").strip(),
            company=companies[0],
            description=_description(attrs),
            location=", ".join(countries) or None,
            modality=_modality(attrs),
            salary_min=salary_min,
            salary_max=salary_max,
            currency="USD" if has_salary else None,
            salary_period=SalaryPeriod.MONTH if has_salary else None,
            skills=_expanded_names(attrs.get("tags")),
            language=attrs.get("lang") or None,
            published_at=(
                datetime.fromtimestamp(published, UTC)
                if isinstance(published, int | float)
                else None
            ),
            fetched_at=fetched_at or utc_now(),
        )
    except ValidationError as error:
        raise ValueError(f"job {item.get('id')!r} is not a valid posting: {error}") from error


# -- fetching --------------------------------------------------------------


@dataclass
class FetchReport:
    requests: int = 0
    jobs_seen: int = 0
    skipped: list[str] = field(default_factory=list)


class GetOnBoardClient:
    """Polite client for the public search endpoint."""

    def __init__(
        self,
        http: httpx.Client | None = None,
        *,
        min_interval: float = 1.0,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http = http or httpx.Client(timeout=20.0)
        self.http.headers["User-Agent"] = USER_AGENT
        self.http.headers["Accept"] = "application/json"
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> GetOnBoardClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _wait_turn(self) -> None:
        if self._last_request is not None:
            remaining = self.min_interval - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()

    def search_page(self, config: SearchConfig, query: str, page: int) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "query": query,
            "page": page,
            "per_page": config.per_page,
            "expand": '["company","tags"]',
        }
        if config.country_code:
            params["country_code"] = config.country_code
        if config.remote is not None:
            params["remote"] = "true" if config.remote else "false"

        for attempt in range(self.max_retries + 1):
            self._wait_turn()
            response = self.http.get(f"{BASE_URL}/search/jobs", params=params)
            if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
                response.raise_for_status()
                return response.json()
            if attempt == self.max_retries:
                break
            delay = _retry_after(response, default=5.0 * (attempt + 1))
            log.warning("Get on Board rate limit hit; waiting %.0f s", delay)
            self._sleep(delay)
        raise httpx.HTTPStatusError(
            "Get on Board kept answering 429 Too Many Requests",
            request=response.request,
            response=response,
        )

    def fetch(
        self, config: SearchConfig, report: FetchReport | None = None
    ) -> Iterator[JobPosting]:
        """Postings for every query, page by page, each job once per run."""
        report = report if report is not None else FetchReport()
        seen: set[str] = set()
        for query in config.queries:
            for page in range(1, config.max_pages + 1):
                body = self.search_page(config, query, page)
                report.requests += 1
                fetched_at = utc_now()
                for item in body.get("data") or []:
                    job_id = str(item.get("id"))
                    if job_id in seen:
                        continue
                    seen.add(job_id)
                    report.jobs_seen += 1
                    try:
                        yield parse_job(item, fetched_at)
                    except ValueError as error:
                        report.skipped.append(str(error))
                        log.warning("Skipping Get on Board job: %s", error)
                total_pages = (body.get("meta") or {}).get("total_pages") or 0
                if page >= total_pages:
                    break


def _retry_after(response: httpx.Response, default: float) -> float:
    try:
        return max(float(response.headers.get("Retry-After", "")), 1.0)
    except ValueError:
        return default


@dataclass
class IngestSummary:
    created: int = 0
    refreshed: int = 0
    reposts: int = 0
    possible_duplicates: int = 0


def ingest(postings: Iterable[JobPosting], save: Callable[[JobPosting], Any]) -> IngestSummary:
    """Store postings with `save` (usually `PostingRepository.save`) and count the outcomes."""
    summary = IngestSummary()
    for posting in postings:
        result = save(posting)
        if not result.created:
            summary.refreshed += 1
            continue
        summary.created += 1
        summary.reposts += result.reposted_from is not None
        summary.possible_duplicates += result.possible_duplicate_of is not None
    return summary
