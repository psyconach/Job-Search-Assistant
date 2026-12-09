"""Data access for postings and their status history."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jobsearch.core.models import (
    JobPosting,
    PostingStatus,
    StatusEvent,
    StoredPosting,
    utc_now,
)
from jobsearch.db.schema import MIGRATIONS, SCHEMA, SCHEMA_VERSION

# An identical posting reposted more than this many times within the window is assumed to
# sit behind a misconfigured automatic rejection filter (D-06).
AUTO_REJECT_REPOSTS = 5
AUTO_REJECT_WINDOW = timedelta(days=7)


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open (and create if needed) the database at `db_path` with the current schema."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    with conn:
        if version == 0:
            conn.executescript(SCHEMA)
        else:
            for target in range(version + 1, SCHEMA_VERSION + 1):
                conn.executescript(MIGRATIONS[target])
            conn.executescript(SCHEMA)  # creates any missing index or table
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION:d}")
    return conn


@dataclass(frozen=True)
class SaveResult:
    posting_id: int
    created: bool
    possible_duplicate_of: int | None = None
    reposted_from: int | None = None


@dataclass(frozen=True)
class RepostStats:
    """Summary of an original posting and its identical reposts in the same source."""

    original_id: int
    first_seen_at: datetime
    last_seen_at: datetime
    repost_count: int
    times_seen: int
    suspected_auto_reject: bool


@dataclass(frozen=True)
class StoredMatch:
    """The latest match score of a posting (JOB-008)."""

    posting_id: int
    score: float
    details: dict[str, Any]
    computed_at: datetime


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _burst(times: list[datetime]) -> bool:
    """True when more than AUTO_REJECT_REPOSTS reposts fall inside one window."""
    times = sorted(times)
    needed = AUTO_REJECT_REPOSTS + 1
    return any(
        times[i + needed - 1] - times[i] <= AUTO_REJECT_WINDOW
        for i in range(len(times) - needed + 1)
    )


class PostingRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # -- postings -----------------------------------------------------------

    def save(self, posting: JobPosting) -> SaveResult:
        """Insert a posting, or refresh `fetched_at` if the same source already has it.

        A posting is the same when it comes from the same source and shares either the
        external id or the canonical URL. A new posting whose company and normalized title
        match one from another source is flagged with `possible_duplicate_of`.

        A repost in the same source with a new id and URL is always stored as a new row.
        When its company, title and description are identical after normalization, it also
        gets `reposted_from` (the first posting of the chain), so the dashboard can skip it
        if that posting was already applied to or discarded. Any change in the content
        makes it an unrelated new posting.
        """
        with self.conn:
            existing_id = self._find_same_source(posting)
            if existing_id is not None:
                self.conn.execute(
                    "UPDATE postings SET fetched_at = ?, times_seen = times_seen + 1, "
                    "expires_at = COALESCE(?, expires_at) WHERE id = ?",
                    (_iso(posting.fetched_at), _iso(posting.expires_at), existing_id),
                )
                return SaveResult(existing_id, created=False)

            duplicate_of = self._find_cross_source(posting)
            reposted_from = self._find_identical_repost(posting)
            cursor = self.conn.execute(
                """
                INSERT INTO postings (
                    source, external_id, url, canonical_url, title, title_key, company,
                    company_key, content_key, description, location, modality, salary_min,
                    salary_max, currency, salary_period, skills, language, published_at,
                    fetched_at, first_seen_at, status, possible_duplicate_of, reposted_from,
                    expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    posting.source,
                    posting.external_id,
                    str(posting.url),
                    posting.canonical_url,
                    posting.title,
                    posting.title_key,
                    posting.company,
                    posting.company_key,
                    posting.content_key,
                    posting.description,
                    posting.location,
                    posting.modality,
                    posting.salary_min,
                    posting.salary_max,
                    posting.currency,
                    posting.salary_period,
                    json.dumps(posting.skills),
                    posting.language,
                    _iso(posting.published_at),
                    _iso(posting.fetched_at),
                    _iso(posting.fetched_at),
                    PostingStatus.NEW,
                    duplicate_of,
                    reposted_from,
                    _iso(posting.expires_at),
                ),
            )
            posting_id = cursor.lastrowid
            if posting_id is None:  # pragma: no cover - always set after a successful INSERT
                raise RuntimeError("INSERT did not return a row id")
            note = f"identical repost of posting {reposted_from}" if reposted_from else None
            self._add_event(posting_id, PostingStatus.NEW, posting.fetched_at, note)
            return SaveResult(
                posting_id,
                created=True,
                possible_duplicate_of=duplicate_of,
                reposted_from=reposted_from,
            )

    def get(self, posting_id: int) -> StoredPosting | None:
        row = self.conn.execute("SELECT * FROM postings WHERE id = ?", (posting_id,)).fetchone()
        return self._to_posting(row) if row else None

    def list_postings(self, source: str | None = None) -> list[StoredPosting]:
        """Every stored posting (optionally from one source), oldest first."""
        if source is None:
            rows = self.conn.execute("SELECT * FROM postings ORDER BY id").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM postings WHERE source = ? ORDER BY id", (source,)
            ).fetchall()
        return [self._to_posting(row) for row in rows]

    def possible_duplicates(self, posting_id: int) -> list[StoredPosting]:
        """Postings from other sources with the same company and normalized title."""
        rows = self.conn.execute(
            """
            SELECT other.* FROM postings AS p
            JOIN postings AS other
              ON other.company_key = p.company_key
             AND other.title_key = p.title_key
             AND other.source <> p.source
            WHERE p.id = ?
            ORDER BY other.id
            """,
            (posting_id,),
        ).fetchall()
        return [self._to_posting(row) for row in rows]

    def reposts(self, posting_id: int) -> list[StoredPosting]:
        """Identical later reposts of a posting, oldest first."""
        rows = self.conn.execute(
            "SELECT * FROM postings WHERE reposted_from = ? ORDER BY id", (posting_id,)
        ).fetchall()
        return [self._to_posting(row) for row in rows]

    def repost_stats(self, posting_id: int) -> RepostStats | None:
        """First and last time seen, reposts and fetch count for the chain of `posting_id`.

        Works with the original or any of its reposts. Returns None for an unknown id.
        """
        root = self.conn.execute(
            "SELECT COALESCE(reposted_from, id) AS root FROM postings WHERE id = ?",
            (posting_id,),
        ).fetchone()
        if root is None:
            return None
        rows = self.conn.execute(
            """
            SELECT id, first_seen_at, fetched_at, times_seen FROM postings
            WHERE id = :root OR reposted_from = :root
            ORDER BY first_seen_at, id
            """,
            {"root": root["root"]},
        ).fetchall()
        repost_times = [_dt(r["first_seen_at"]) for r in rows if r["id"] != root["root"]]
        return RepostStats(
            original_id=root["root"],
            first_seen_at=min(_dt(r["first_seen_at"]) for r in rows),
            last_seen_at=max(_dt(r["fetched_at"]) for r in rows),
            repost_count=len(repost_times),
            times_seen=sum(r["times_seen"] for r in rows),
            suspected_auto_reject=_burst(repost_times),
        )

    def suspected_auto_reject(self) -> list[RepostStats]:
        """Originals whose identical reposts look like a misconfigured auto-reject filter."""
        roots = self.conn.execute(
            "SELECT DISTINCT reposted_from AS root FROM postings "
            "WHERE reposted_from IS NOT NULL ORDER BY root"
        ).fetchall()
        stats = (self.repost_stats(r["root"]) for r in roots)
        return [s for s in stats if s is not None and s.suspected_auto_reject]

    def original_status(self, posting_id: int) -> PostingStatus | None:
        """Status of the original posting when this one is an identical repost, else None."""
        row = self.conn.execute(
            """
            SELECT original.status FROM postings AS p
            JOIN postings AS original ON original.id = p.reposted_from
            WHERE p.id = ?
            """,
            (posting_id,),
        ).fetchone()
        return PostingStatus(row["status"]) if row else None

    def is_already_handled(self, posting_id: int) -> bool:
        """True when this is an identical repost of a posting already applied to or discarded.

        Any status other than `new` counts as handled.
        """
        status = self.original_status(posting_id)
        return status is not None and status is not PostingStatus.NEW

    # -- matches ------------------------------------------------------------

    def save_matches(
        self,
        matches: Iterable[tuple[int, float | None, dict[str, Any]]],
        *,
        at: datetime | None = None,
    ) -> int:
        """Replace the stored match of each ``(posting_id, score, details)`` in one transaction.

        A posting keeps a single row: the previous one is deleted. A ``None`` score (nothing
        to score) only deletes it. Returns how many rows were written.
        """
        computed_at = _iso(at or utc_now())
        written = 0
        with self.conn:
            for posting_id, score, details in matches:
                self.conn.execute("DELETE FROM matches WHERE posting_id = ?", (posting_id,))
                if score is None:
                    continue
                self.conn.execute(
                    "INSERT INTO matches (posting_id, score, details, computed_at) "
                    "VALUES (?, ?, ?, ?)",
                    (posting_id, score, json.dumps(details, ensure_ascii=False), computed_at),
                )
                written += 1
        return written

    def get_match(self, posting_id: int) -> StoredMatch | None:
        row = self.conn.execute(
            "SELECT * FROM matches WHERE posting_id = ? ORDER BY id DESC LIMIT 1", (posting_id,)
        ).fetchone()
        return self._to_match(row) if row else None

    def list_matches(self) -> list[StoredMatch]:
        """Every stored match, highest score first."""
        rows = self.conn.execute("SELECT * FROM matches ORDER BY score DESC, posting_id").fetchall()
        return [self._to_match(row) for row in rows]

    # -- status -------------------------------------------------------------

    def set_status(
        self,
        posting_id: int,
        status: PostingStatus,
        *,
        note: str | None = None,
        at: datetime | None = None,
    ) -> StatusEvent:
        occurred_at = at or utc_now()
        with self.conn:
            updated = self.conn.execute(
                "UPDATE postings SET status = ? WHERE id = ?", (status, posting_id)
            ).rowcount
            if not updated:
                raise LookupError(f"posting {posting_id} does not exist")
            return self._add_event(posting_id, status, occurred_at, note)

    def history(self, posting_id: int) -> list[StatusEvent]:
        rows = self.conn.execute(
            "SELECT * FROM events WHERE posting_id = ? ORDER BY occurred_at, id",
            (posting_id,),
        ).fetchall()
        return [
            StatusEvent(
                posting_id=row["posting_id"],
                status=row["status"],
                occurred_at=row["occurred_at"],
                note=row["note"],
            )
            for row in rows
        ]

    # -- helpers ------------------------------------------------------------

    def _find_same_source(self, posting: JobPosting) -> int | None:
        row = None
        if posting.external_id:
            row = self.conn.execute(
                "SELECT id FROM postings WHERE source = ? AND external_id = ?",
                (posting.source, posting.external_id),
            ).fetchone()
        if row is None:
            row = self.conn.execute(
                "SELECT id FROM postings WHERE source = ? AND canonical_url = ?",
                (posting.source, posting.canonical_url),
            ).fetchone()
        return row["id"] if row else None

    def _find_cross_source(self, posting: JobPosting) -> int | None:
        row = self.conn.execute(
            """
            SELECT id FROM postings
            WHERE company_key = ? AND title_key = ? AND source <> ?
            ORDER BY id LIMIT 1
            """,
            (posting.company_key, posting.title_key, posting.source),
        ).fetchone()
        return row["id"] if row else None

    def _find_identical_repost(self, posting: JobPosting) -> int | None:
        row = self.conn.execute(
            """
            SELECT COALESCE(reposted_from, id) AS origin FROM postings
            WHERE source = ? AND content_key = ?
            ORDER BY id LIMIT 1
            """,
            (posting.source, posting.content_key),
        ).fetchone()
        return row["origin"] if row else None

    def _add_event(
        self, posting_id: int, status: PostingStatus, occurred_at: datetime, note: str | None
    ) -> StatusEvent:
        self.conn.execute(
            "INSERT INTO events (posting_id, status, occurred_at, note) VALUES (?, ?, ?, ?)",
            (posting_id, status, _iso(occurred_at), note),
        )
        return StatusEvent(posting_id=posting_id, status=status, occurred_at=occurred_at, note=note)

    @staticmethod
    def _to_match(row: sqlite3.Row) -> StoredMatch:
        computed_at = _dt(row["computed_at"])
        if computed_at is None:  # pragma: no cover - the column is NOT NULL
            raise ValueError(f"match {row['id']} has no computed_at")
        return StoredMatch(
            posting_id=row["posting_id"],
            score=row["score"],
            details=json.loads(row["details"]),
            computed_at=computed_at,
        )

    @staticmethod
    def _to_posting(row: sqlite3.Row) -> StoredPosting:
        return StoredPosting(
            id=row["id"],
            source=row["source"],
            external_id=row["external_id"],
            url=row["url"],
            title=row["title"],
            company=row["company"],
            description=row["description"],
            location=row["location"],
            modality=row["modality"],
            salary_min=row["salary_min"],
            salary_max=row["salary_max"],
            currency=row["currency"],
            salary_period=row["salary_period"],
            skills=json.loads(row["skills"]),
            language=row["language"],
            published_at=_dt(row["published_at"]),
            fetched_at=_dt(row["fetched_at"]),
            first_seen_at=_dt(row["first_seen_at"]),
            status=row["status"],
            possible_duplicate_of=row["possible_duplicate_of"],
            reposted_from=row["reposted_from"],
            times_seen=row["times_seen"],
            expires_at=_dt(row["expires_at"]),
        )
