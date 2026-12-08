"""LinkedIn and Laborum job alerts read from the user's mailbox over IMAP (read-only).

Terms: LinkedIn and Laborum do not allow scraping or automating their sites, so this connector
never opens their pages. It only reads the job alert emails they send to the user's own
mailbox (Gmail with an app password, settings ``IMAP_*`` in ``.env``). The folder is opened
read-only and messages are fetched with ``BODY.PEEK[]``, so nothing is marked as read, moved or
deleted. A posting keeps only what the email shows (title, company, location, modality) and a
clean link to the posting on the source's site; there is no description.

Each run reads the alerts received in the last ``since_days`` days (``sources.email_alerts`` in
config.yaml); jobs already stored are refreshed by the repository's deduplication.
"""

from __future__ import annotations

import contextlib
import email
import imaplib
import logging
import re
import ssl
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError

from jobsearch.core.models import JobPosting, Modality, utc_now

LINKEDIN = "linkedin"
LABORUM = "laborum"
SOURCE_NAMES = {LINKEDIN: "LinkedIn", LABORUM: "Laborum"}
IMAP_PORT = 993

log = logging.getLogger(__name__)

_SENDER = re.compile(r"^(?:[\w.%+-]+@|@)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}$")


# -- configuration ---------------------------------------------------------


def _default_senders() -> dict[str, tuple[str, ...]]:
    # Whole domains: LinkedIn sends jobs from several addresses (job alerts, recommended jobs in
    # messages-noreply@). Emails without posting links are only counted as "without jobs".
    return {LINKEDIN: ("linkedin.com",), LABORUM: ("laborum.cl",)}


@dataclass(frozen=True)
class AlertsConfig:
    """Which alert emails to read (`sources.email_alerts` in config.yaml).

    ``senders`` maps each source to sender addresses (``alerts@site.com``) or domains
    (``site.com``, which also covers its subdomains); an empty list turns that source off.
    """

    senders: dict[str, tuple[str, ...]] = field(default_factory=_default_senders)
    since_days: int = 7
    max_messages: int = 200

    def __post_init__(self) -> None:
        unknown = sorted(set(self.senders) - set(SOURCE_NAMES))
        if unknown:
            raise ValueError(
                f"unknown sources in sources.email_alerts.senders: {', '.join(unknown)} "
                f"(valid: {', '.join(SOURCE_NAMES)})"
            )
        if not any(self.senders.values()):
            raise ValueError("sources.email_alerts.senders needs at least one sender")
        for sender in (s for senders in self.senders.values() for s in senders):
            if not _SENDER.match(sender):
                raise ValueError(f"invalid sender in sources.email_alerts.senders: {sender!r}")
        if not 1 <= self.since_days <= 365:
            raise ValueError("sources.email_alerts.since_days must be between 1 and 365")
        if not 1 <= self.max_messages <= 2000:
            raise ValueError("sources.email_alerts.max_messages must be between 1 and 2000")

    def source_of(self, from_header: str | None) -> str | None:
        """The source whose senders include the message's From address, if any."""
        address = parseaddr(from_header or "")[1].lower()
        domain = address.rpartition("@")[2]
        for source, senders in self.senders.items():
            for sender in senders:
                if "@" in sender.lstrip("@"):
                    if address == sender:
                        return source
                elif domain == sender.lstrip("@") or domain.endswith("." + sender.lstrip("@")):
                    return source
        return None


def load_alerts_config(config_path: Path) -> AlertsConfig:
    """Read `sources.email_alerts` from config.yaml; defaults when the file or key is missing."""
    if not config_path.is_file():
        return AlertsConfig()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    section = dict((data.get("sources") or {}).get("email_alerts") or {})
    unknown = set(section) - set(AlertsConfig.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown keys in sources.email_alerts: {', '.join(sorted(unknown))}")
    if "senders" in section:
        raw = section["senders"] or {}
        if not isinstance(raw, dict):
            raise ValueError("sources.email_alerts.senders must map each source to a list")
        section["senders"] = {
            str(source): tuple(str(s).strip().lower() for s in values or ())
            for source, values in raw.items()
        }
    for key in ("since_days", "max_messages"):
        if key in section and not isinstance(section[key], int):
            raise ValueError(f"sources.email_alerts.{key} must be a whole number")
    return AlertsConfig(**section)


# -- job links -------------------------------------------------------------

_LINKEDIN_PATH = re.compile(r"^/(?:comm/)?jobs/view/(?:[^/]*-)?(\d+)/?$")
_LABORUM_PATH = re.compile(r"^/empleos/([\w-]*?-?(\d+))\.html$")


def job_link(source: str, href: str) -> tuple[str, str] | None:
    """Clean posting URL and id for a link in an alert, or None when it is not a posting.

    Tracking parameters are dropped and only the source's own hosts are accepted.
    """
    try:
        parts = urlsplit(href.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    if source == LINKEDIN and (host == "linkedin.com" or host.endswith(".linkedin.com")):
        match = _LINKEDIN_PATH.match(parts.path)
        if match:
            return f"https://www.linkedin.com/jobs/view/{match[1]}/", match[1]
    if source == LABORUM and host in ("laborum.cl", "www.laborum.cl"):
        match = _LABORUM_PATH.match(parts.path)
        if match:
            return f"https://www.laborum.cl/empleos/{match[1]}.html", match[2]
    return None


# -- alert parsing ---------------------------------------------------------


@dataclass
class AlertJob:
    """One job found in an alert: its link, the title and the lines that follow it."""

    url: str
    external_id: str
    title: str
    details: list[str] = field(default_factory=list)


class _AlertHTML(HTMLParser):
    """Flatten an HTML email into text lines, each with the link it sits in (if any)."""

    _BLOCKS = frozenset(
        {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "tr", "td", "table"}
    )
    _HIDDEN = frozenset({"style", "script", "head", "title"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[tuple[str, str | None]] = []
        self._buffer: list[str] = []
        self._href: str | None = None
        self._hidden = 0

    def _flush(self) -> None:
        text = " ".join("".join(self._buffer).split())
        self._buffer = []
        if text:
            self.lines.append((text, self._href))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._HIDDEN:
            self._hidden += 1
        elif tag == "a":
            self._flush()
            self._href = dict(attrs).get("href")
        elif tag in self._BLOCKS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self._HIDDEN:
            self._hidden = max(self._hidden - 1, 0)
        elif tag == "a":
            self._flush()
            self._href = None
        elif tag in self._BLOCKS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self._buffer.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def _html_jobs(source: str, html: str) -> list[AlertJob]:
    """Jobs in an HTML alert: a posting link with text opens a job; text after it describes it.

    Further lines inside a link to the same posting (LinkedIn links every line of a card) are
    details, and then text outside the link (the email's footer) no longer describes the job.
    A link to another posting starts the next job.
    """
    parser = _AlertHTML()
    parser.feed(html)
    parser.close()
    jobs: list[AlertJob] = []
    card_in_link = False
    for text, href in parser.lines:
        link = job_link(source, href) if href else None
        if link and (not jobs or jobs[-1].external_id != link[1]):
            jobs.append(AlertJob(url=link[0], external_id=link[1], title=text))
            card_in_link = False
        elif link:
            jobs[-1].details.append(text)
            card_in_link = True
        elif jobs and not card_in_link:
            jobs[-1].details.append(text)
    return jobs


_URL = re.compile(r"https?://[^\s<>\"']+")
_SEPARATOR = re.compile(r"^[-=_*]{3,}$")


def _text_jobs(source: str, text: str) -> list[AlertJob]:
    """Jobs in a plain-text alert: the paragraph holding (or just before) a posting link.

    A paragraph is a run of non-blank lines; separator lines (``-----``) end it too. The first
    line of the paragraph is the title, the rest describe the job.
    """
    jobs: list[AlertJob] = []
    current: list[str] = []
    previous: list[str] = []
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line or _SEPARATOR.match(line):
            if current:
                previous, current = current, []
            if line:
                previous = []
            continue
        link = next((lk for url in _URL.findall(line) if (lk := job_link(source, url))), None)
        if link is None:
            current.append(line)
            continue
        described = [p for p in current or previous if not _NOISE.match(p)]
        if described:
            jobs.append(AlertJob(link[0], link[1], described[0], described[1:]))
        current, previous = [], []
    return jobs


_MODALITIES = {
    "remote": Modality.REMOTE,
    "remoto": Modality.REMOTE,
    "en remoto": Modality.REMOTE,
    "teletrabajo": Modality.REMOTE,
    "hybrid": Modality.HYBRID,
    "híbrido": Modality.HYBRID,
    "hibrido": Modality.HYBRID,
    "on-site": Modality.ONSITE,
    "onsite": Modality.ONSITE,
    "presencial": Modality.ONSITE,
    "in person": Modality.ONSITE,
}
_NOISE = re.compile(
    r"^(?:easy apply|solicitud sencilla|postulaci[oó]n sencilla|promoted|promocionado|"
    r"actively recruiting|contratando activamente|be an early applicant|"
    r"view|view job|ver|ver empleo|ver oferta|ver aviso|apply now|postular(?:me)?|new|nuevo|nueva|"
    r".*\b(?:alumni?|connections?|conexi[oó]n(?:es)?|applicants|solicitantes|postulantes)\b.*"
    r")[:.]?$",
    re.IGNORECASE,
)
_TRAILING_MODALITY = re.compile(r"\s*\(([^()]*)\)\s*$")
_MAX_LOCATION = 80


def describe(details: list[str]) -> tuple[str | None, str | None, Modality | None]:
    """Company, location and modality from the lines that follow a job's title.

    The first useful line is ``Company · Location`` or the company alone (then the next line is
    the location). A modality shows as ``(Remote)`` after the location or as a line of its own.
    """
    modality: Modality | None = None
    useful: list[str] = []
    for line in details:
        word = line.strip().lower()
        if word in _MODALITIES:
            modality = modality or _MODALITIES[word]
        elif not _NOISE.match(line):
            useful.append(line)
    if not useful:
        return None, None, modality
    company, sep, location = (part.strip() for part in useful[0].partition(" · "))
    if not sep:
        location = useful[1] if len(useful) > 1 else ""
    if len(location) > _MAX_LOCATION or "http" in location:
        location = ""
    trailing = _TRAILING_MODALITY.search(location)
    if trailing and trailing[1].strip().lower() in _MODALITIES:
        modality = modality or _MODALITIES[trailing[1].strip().lower()]
        location = location[: trailing.start()].strip()
    return company or None, location or None, modality


def _body(message: EmailMessage, kind: str) -> str | None:
    part = message.get_body(preferencelist=(kind,))
    if part is None:
        return None
    try:
        return part.get_content()
    except (LookupError, ValueError, AssertionError) as error:
        raise ValueError(f"unreadable {kind} part: {error}") from error


def _date(message: EmailMessage) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(str(message.get("Date", "")))
    except (TypeError, ValueError, IndexError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def find_jobs(source: str, message: EmailMessage) -> list[AlertJob]:
    """Jobs in one alert email, each posting once (HTML part first, plain text as fallback)."""
    html = _body(message, "html")
    jobs = _html_jobs(source, html) if html else []
    if not jobs:
        text = _body(message, "plain")
        jobs = _text_jobs(source, text) if text else []
    unique: dict[str, AlertJob] = {}
    for job in jobs:
        unique.setdefault(job.external_id, job)
    return list(unique.values())


def to_posting(
    source: str, job: AlertJob, published_at: datetime | None, fetched_at: datetime
) -> JobPosting:
    """A posting with what the alert shows; raises ValueError when title or company is missing."""
    company, location, modality = describe(job.details)
    try:
        return JobPosting(
            source=source,
            external_id=job.external_id,
            url=job.url,
            title=job.title,
            company=company or "",
            location=location,
            modality=modality,
            published_at=published_at,
            fetched_at=fetched_at,
        )
    except ValidationError as error:
        raise ValueError(f"{source} job {job.external_id} is not a valid posting") from error


def parse_message(raw: bytes) -> EmailMessage:
    return email.message_from_bytes(raw, policy=default_policy)  # type: ignore[return-value]


# -- fetching --------------------------------------------------------------


@dataclass
class FetchReport:
    emails: int = 0
    emails_without_jobs: int = 0
    jobs_seen: int = 0
    by_source: dict[str, int] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def imap_date(day: date) -> str:
    """IMAP date (RFC 3501), with English month names whatever the locale."""
    return f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}"


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _default_imap(host: str, port: int) -> Any:
    # The standard library does not verify certificates unless given a default context.
    return imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=30)


class EmailAlertsClient:
    """Reads alert emails from one IMAP folder, read-only; connects on the first fetch."""

    def __init__(
        self,
        host: str,
        user: str,
        password: str,
        folder: str = "INBOX",
        *,
        port: int = IMAP_PORT,
        imap_factory: Callable[[str, int], Any] = _default_imap,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.host = host
        self.user = user
        self._password = password
        self.folder = folder
        self.port = port
        self._imap_factory = imap_factory
        self._today = today
        self._conn: Any = None

    def __repr__(self) -> str:  # never show the password
        return f"EmailAlertsClient(host={self.host!r}, folder={self.folder!r})"

    def close(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(imaplib.IMAP4.error, OSError):
                self._conn.logout()
            self._conn = None

    def __enter__(self) -> EmailAlertsClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _connect(self) -> Any:
        try:
            conn = self._imap_factory(self.host, self.port)
        except OSError as error:
            raise ValueError(f"cannot connect to IMAP server {self.host}: {error}") from None
        self._conn = conn
        try:
            conn.login(self.user, self._password)
        except imaplib.IMAP4.error:
            raise ValueError(
                "IMAP login failed: check IMAP_USER and IMAP_PASSWORD in .env "
                "(Gmail needs an app password)"
            ) from None
        status, _ = conn.select(_quote(self.folder), readonly=True)
        if status != "OK":
            raise ValueError(f"IMAP folder {self.folder!r} not found (setting IMAP_FOLDER)")
        return conn

    def _command(self, *args: str) -> list[Any]:
        try:
            status, data = self._conn.uid(*args)
        except (imaplib.IMAP4.error, OSError) as error:
            raise ValueError(f"IMAP {args[0]} failed: {error}") from None
        if status != "OK":
            raise ValueError(f"IMAP {args[0]} failed: {data!r}")
        return data

    def _search(self, sender: str, since: date) -> list[int]:
        data = self._command("SEARCH", "FROM", _quote(sender), "SINCE", imap_date(since))
        return [int(uid) for uid in b" ".join(d for d in data if d).split()]

    def _fetch_raw(self, uid: int) -> bytes | None:
        for item in self._command("FETCH", str(uid), "(BODY.PEEK[])"):
            if isinstance(item, tuple) and len(item) == 2:
                return item[1]
        return None

    def fetch(
        self, config: AlertsConfig, report: FetchReport | None = None
    ) -> Iterator[JobPosting]:
        """Postings from the alerts of the last ``since_days`` days, newest emails first.

        A job repeated in several emails is yielded once (from the newest email).
        """
        report = report if report is not None else FetchReport()
        if self._conn is None:
            self._connect()
        since = self._today() - timedelta(days=config.since_days)
        uids: set[int] = set()
        for sender in dict.fromkeys(s for senders in config.senders.values() for s in senders):
            uids.update(self._search(sender, since))
        seen: set[tuple[str, str]] = set()
        for uid in sorted(uids, reverse=True)[: config.max_messages]:
            raw = self._fetch_raw(uid)
            message = parse_message(raw) if raw else None
            source = config.source_of(message.get("From")) if message is not None else None
            if message is None or source is None:
                continue  # matched the search but was not sent by a configured sender
            report.emails += 1
            try:
                jobs = find_jobs(source, message)
            except ValueError as error:
                jobs = []
                report.skipped.append(f"email {uid}: {error}")
            if not jobs:
                report.emails_without_jobs += 1
                continue
            published_at, fetched_at = _date(message), utc_now()
            for job in jobs:
                if (source, job.external_id) in seen:
                    continue
                seen.add((source, job.external_id))
                report.jobs_seen += 1
                report.by_source[source] = report.by_source.get(source, 0) + 1
                try:
                    yield to_posting(source, job, published_at, fetched_at)
                except ValueError as error:
                    report.skipped.append(str(error))
                    log.warning("Skipping %s job: %s", SOURCE_NAMES[source], error)
