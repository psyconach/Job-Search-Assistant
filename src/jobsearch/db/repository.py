"""Data access for postings and their status history."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from jobsearch.core.models import (
    JobPosting,
    PostingStatus,
    StatusEvent,
    StoredPosting,
    utc_now,
)
from jobsearch.db.schema import SCHEMA, SCHEMA_VERSION


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open (and create if needed) the database at `db_path` with the current schema."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    with conn:
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION:d}")
    return conn


@dataclass(frozen=True)
class SaveResult:
    posting_id: int
    created: bool
    possible_duplicate_of: int | None = None
    reposted_from: int | None = None


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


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
                    "UPDATE postings SET fetched_at = ? WHERE id = ?",
                    (_iso(posting.fetched_at), existing_id),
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
                    fetched_at, first_seen_at, status, possible_duplicate_of, reposted_from
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        )
