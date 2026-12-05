"""We Work Remotely connector (public RSS feeds, no key).

Terms (https://weworkremotely.com/remote-job-rss-feed and /api-terms-and-guidelines): the feeds
may be used to list remote jobs as long as every posting links back to We Work Remotely, and
applying must happen on weworkremotely.com. The We Work Remotely name or logo must not brand
this tool, rate limits must not be circumvented, and the API terms forbid storing their data. So
only the minimum needed to list and deduplicate a job is kept (title, company, link, id, date);
description, location and skills are never stored (skills are only read to filter). There is
one feed per category with no search or paging, so a run is one request per configured category;
filtering by keyword happens here. The feeds declare a 60-minute TTL, so running more than
once an hour gains nothing. The client waits ``min_interval`` seconds between requests, backs
off on HTTP 429 and sends an honest User-Agent.
"""

from __future__ import annotations

import html
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
import yaml
from pydantic import ValidationError

from jobsearch.core.models import JobPosting, Modality, utc_now
from jobsearch.sources.common import USER_AGENT, retry_after

SOURCE = "weworkremotely"
SITE_URL = "https://weworkremotely.com"
_HOSTS = frozenset({"weworkremotely.com", "www.weworkremotely.com"})

ALL_JOBS = "remote-jobs"
"""Pseudo-category for the feed with every job (``/remote-jobs.rss``)."""

CATEGORIES = frozenset(
    {
        ALL_JOBS,
        "remote-programming-jobs",
        "remote-full-stack-programming-jobs",
        "remote-back-end-programming-jobs",
        "remote-front-end-programming-jobs",
        "remote-devops-sysadmin-jobs",
        "remote-design-jobs",
        "remote-product-jobs",
        "remote-customer-support-jobs",
        "remote-sales-and-marketing-jobs",
        "remote-management-and-finance-jobs",
        "all-other-remote-jobs",
    }
)
"""Category feeds listed on https://weworkremotely.com/remote-job-rss-feed."""

log = logging.getLogger(__name__)


def feed_url(category: str) -> str:
    if category == ALL_JOBS:
        return f"{SITE_URL}/remote-jobs.rss"
    return f"{SITE_URL}/categories/{category}.rss"


def _keyword_pattern(keyword: str) -> str:
    return rf"(?<!\w){re.escape(keyword.strip().lower())}(?!\w)"


@dataclass(frozen=True)
class FeedConfig:
    """Which feeds to read and which jobs to keep (`sources.weworkremotely` in config.yaml).

    A job is kept when any keyword appears as a whole word in its title or skills
    (case-insensitive). An empty keyword list keeps every job of the chosen categories.
    """

    categories: tuple[str, ...] = ("remote-programming-jobs", "remote-devops-sysadmin-jobs")
    keywords: tuple[str, ...] = ("python",)

    def __post_init__(self) -> None:
        if not self.categories:
            raise ValueError("sources.weworkremotely.categories needs at least one category")
        unknown = sorted(set(self.categories) - CATEGORIES)
        if unknown:
            raise ValueError(
                f"unknown We Work Remotely categories: {', '.join(unknown)} "
                f"(valid: {', '.join(sorted(CATEGORIES))})"
            )
        if any(not k.strip() for k in self.keywords):
            raise ValueError("sources.weworkremotely.keywords cannot contain empty terms")

    def matches(self, title: str, skills: list[str]) -> bool:
        if not self.keywords:
            return True
        haystack = " ".join([title, *skills]).lower()
        return any(re.search(_keyword_pattern(k), haystack) for k in self.keywords)


def load_feed_config(config_path: Path) -> FeedConfig:
    """Read `sources.weworkremotely` from config.yaml; defaults when the file or key is missing."""
    if not config_path.is_file():
        return FeedConfig()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    section = (data.get("sources") or {}).get("weworkremotely") or {}
    unknown = set(section) - set(FeedConfig.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown keys in sources.weworkremotely: {', '.join(sorted(unknown))}")
    for key in ("categories", "keywords"):
        if key in section:
            section[key] = tuple(str(v) for v in section[key] or ())
    return FeedConfig(**section)


# -- parsing ---------------------------------------------------------------


def _parse_xml(content: bytes) -> ET.Element:
    """Parse an RSS document, refusing DTDs (entity expansion attacks) outright.

    RSS needs no DTD, so any ``<!DOCTYPE``/``<!ENTITY`` is rejected before expat sees it; the
    standard library never fetches external entities. This avoids a dependency on defusedxml.
    """
    head = content.lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise ValueError("We Work Remotely feed contains a DTD; refusing to parse it")
    try:
        return ET.fromstring(content)  # noqa: S314 - DTDs refused above
    except ET.ParseError as error:
        raise ValueError(f"We Work Remotely feed is not valid XML: {error}") from error


def _fields(item: ET.Element) -> dict[str, str]:
    """Child elements of an `<item>` by local name (namespaces dropped), as plain text."""
    fields: dict[str, str] = {}
    for child in item:
        name = child.tag.rsplit("}", 1)[-1]
        fields.setdefault(name, (child.text or "").strip())
    return fields


def _clean(value: str | None) -> str:
    """Plain single-line text; titles sometimes arrive HTML-escaped twice."""
    return " ".join(html.unescape(value).split()) if value else ""


def split_title(title: str) -> tuple[str, str]:
    """`"Company: Position"` (the feed's title format) into company and position."""
    company, sep, position = _clean(title).partition(": ")
    if not sep:
        return "", _clean(title)
    return company.strip(), position.strip()


def _skills(value: str) -> list[str]:
    skills: list[str] = []
    for raw in value.split(","):
        skill = _clean(raw)
        if skill and skill.lower() not in (s.lower() for s in skills):
            skills.append(skill)
    return skills


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _url(fields: dict[str, str]) -> str | None:
    """Posting page on weworkremotely.com (required by the terms), without tracking query."""
    for key in ("guid", "link"):
        parts = urlsplit(fields.get(key, ""))
        if parts.hostname in _HOSTS and parts.path.startswith("/remote-jobs/"):
            return urlunsplit(("https", parts.netloc, parts.path, "", ""))
    return None


def parse_item(item: ET.Element, fetched_at: datetime | None = None) -> JobPosting:
    """Turn one `<item>` of a feed into a minimal posting (see the module docstring).

    Only title, company, link, id and publication date are kept; every job is remote. The
    description, location and skills stay on weworkremotely.com and are not stored.
    Raises ValueError when a required field (company, position, link to the posting) is missing.
    """
    fields = _fields(item)
    company, position = split_title(fields.get("title", ""))
    url = _url(fields)
    try:
        return JobPosting(
            source=SOURCE,
            external_id=urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1] if url else None,
            url=url,  # None fails validation and the item is skipped
            title=position,
            company=company,
            modality=Modality.REMOTE,
            published_at=_date(fields.get("pubDate")),
            fetched_at=fetched_at or utc_now(),
        )
    except ValidationError as error:
        label = fields.get("guid") or fields.get("title")
        raise ValueError(f"item {label!r} is not a valid posting: {error}") from error


# -- fetching --------------------------------------------------------------


@dataclass
class FetchReport:
    requests: int = 0
    jobs_seen: int = 0
    filtered_out: int = 0
    skipped: list[str] = field(default_factory=list)


class WeWorkRemotelyClient:
    """Polite client for the category RSS feeds."""

    def __init__(
        self,
        http: httpx.Client | None = None,
        *,
        min_interval: float = 5.0,
        max_retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http = http or httpx.Client(timeout=20.0, follow_redirects=True)
        self.http.headers["User-Agent"] = USER_AGENT
        self.http.headers["Accept"] = "application/rss+xml, application/xml;q=0.9"
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> WeWorkRemotelyClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _wait_turn(self) -> None:
        if self._last_request is not None:
            remaining = self.min_interval - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()

    def get_feed(self, category: str) -> list[ET.Element]:
        """The `<item>` elements of one category feed."""
        url = feed_url(category)
        for attempt in range(self.max_retries + 1):
            self._wait_turn()
            response = self.http.get(url)
            if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
                response.raise_for_status()
                root = _parse_xml(response.content)
                channel = root.find("channel")
                if root.tag != "rss" or channel is None:
                    raise ValueError("We Work Remotely answered with something other than RSS")
                return channel.findall("item")
            if attempt == self.max_retries:
                break
            delay = retry_after(response, default=30.0 * (attempt + 1))
            log.warning("We Work Remotely rate limit hit; waiting %.0f s", delay)
            self._sleep(delay)
        raise httpx.HTTPStatusError(
            "We Work Remotely kept answering 429 Too Many Requests",
            request=response.request,
            response=response,
        )

    def fetch(self, config: FeedConfig, report: FetchReport | None = None) -> Iterator[JobPosting]:
        """Postings from the configured feeds that match the keywords, each job once."""
        report = report if report is not None else FetchReport()
        seen: set[str] = set()
        for category in dict.fromkeys(config.categories):
            items = self.get_feed(category)
            report.requests += 1
            fetched_at = utc_now()
            for item in items:
                fields = _fields(item)
                key = fields.get("guid") or fields.get("link") or fields.get("title", "")
                if key in seen:
                    continue
                seen.add(key)
                report.jobs_seen += 1
                _, position = split_title(fields.get("title", ""))
                if not config.matches(position, _skills(fields.get("skills", ""))):
                    report.filtered_out += 1
                    continue
                try:
                    yield parse_item(item, fetched_at)
                except ValueError as error:
                    report.skipped.append(str(error))
                    log.warning("Skipping We Work Remotely job: %s", error)
