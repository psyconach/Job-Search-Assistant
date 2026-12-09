"""What the panel shows: the open postings ranked by match, with the filters applied live.

The match score and its breakdown come from the last ``python -m jobsearch.core.matcher`` run
(D-14). Filters run on every load with the current config.yaml and master CV (D-13), so
changing preferences needs no reprocessing. Postings already applied to or discarded, and
identical reposts of them, are only counted. The panel writes one thing: the decision taken
on a posting (discarded or applied), as a status event.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from jobsearch.core.cv_master import CVFormatError, load_cv_master
from jobsearch.core.filters import FilterResult, Flag, Reason, evaluate, load_filter_config
from jobsearch.core.models import (
    JobPosting,
    Modality,
    PostingStatus,
    SalaryPeriod,
    StoredPosting,
    utc_now,
)
from jobsearch.core.skills import SkillTaxonomy, load_synonyms
from jobsearch.db import PostingRepository, connect

DECISIONS = (PostingStatus.DISCARDED, PostingStatus.APPLIED)

MODALITY_LABELS = {
    Modality.REMOTE: "Remoto",
    Modality.HYBRID: "Híbrido",
    Modality.ONSITE: "Presencial",
}
REASON_LABELS = {
    Reason.SALARY: "sueldo bajo el mínimo",
    Reason.MODALITY: "modalidad no aceptada",
    Reason.LOCATION: "ubicación no aceptada",
    Reason.STACK: "stack bajo el mínimo",
}
FLAG_LABELS = {
    Flag.SALARY_UNKNOWN: "sin sueldo",
    Flag.SALARY_UNCONVERTED: "moneda sin convertir",
    Flag.MODALITY_UNKNOWN: "modalidad sin indicar",
    Flag.LOCATION_UNVERIFIED: "ubicación sin verificar",
    Flag.STACK_UNKNOWN: "sin skills reconocibles",
    Flag.ADVANCED_ENGLISH: "pide inglés avanzado",
}
_PERIODS = {SalaryPeriod.HOUR: "hora", SalaryPeriod.MONTH: "mes", SalaryPeriod.YEAR: "año"}


class PanelError(Exception):
    """Something the panel cannot show (no database, unreadable config or master CV)."""


@dataclass(frozen=True)
class PanelRow:
    posting: StoredPosting
    score: float | None  # None: the matcher found nothing to score
    details: dict[str, Any]  # the matcher's breakdown (empty without score)
    screening: FilterResult  # filters with the current config


@dataclass(frozen=True)
class PanelData:
    rows: tuple[PanelRow, ...] = ()  # open postings: scored ones by score, then unscored
    hidden: int = 0  # applied, discarded or identical reposts of handled postings

    @property
    def unscored(self) -> int:
        return sum(row.score is None for row in self.rows)

    @property
    def filtered_out(self) -> int:
        return sum(not row.screening.keep for row in self.rows)

    def visible(
        self, *, show_filtered: bool = False, show_unscored: bool = False
    ) -> list[PanelRow]:
        """Rows to list; by default only scored postings that pass the filters."""
        return [
            row
            for row in self.rows
            if (show_filtered or row.screening.keep) and (show_unscored or row.score is not None)
        ]


def build_panel(
    repo: PostingRepository,
    screen: Callable[[JobPosting], FilterResult],
    now: datetime | None = None,
) -> PanelData:
    """Open postings ranked by their stored match (newest first on ties).

    Postings past the closing date their source gave (``expires_at``) are hidden too: the
    terms of Himalayas and Jobicy ask to stop showing them (JOB-028).
    """
    now = now or utc_now()
    matches = {match.posting_id: match for match in repo.list_matches()}
    rows: list[PanelRow] = []
    hidden = 0
    for posting in repo.list_postings():
        expired = posting.expires_at is not None and posting.expires_at <= now
        if (
            expired
            or posting.status is not PostingStatus.NEW
            or repo.is_already_handled(posting.id)
        ):
            hidden += 1
            continue
        match = matches.get(posting.id)
        score, details = (match.score, match.details) if match else (None, {})
        rows.append(PanelRow(posting, score, details, screen(posting)))
    rows.sort(key=lambda row: (row.score is None, -(row.score or 0.0), -row.posting.id))
    return PanelData(tuple(rows), hidden)


def load_panel(db_path: Path, config_path: Path, cv_master_path: Path | None) -> PanelData:
    """The panel's data with the current filters; PanelError says what is missing."""
    if not db_path.is_file():
        raise PanelError(
            f"No hay base de datos en {db_path}. Trae ofertas primero con "
            "`python -m jobsearch.sources <fuente>`."
        )
    try:
        config = load_filter_config(config_path)
        master = load_cv_master(cv_master_path)  # type: ignore[arg-type]
        taxonomy = SkillTaxonomy.from_cv(master, load_synonyms(config_path))
    except (CVFormatError, OSError, ValueError, TypeError) as error:
        raise PanelError(f"No se pudo leer la configuración o el CV maestro: {error}") from error
    conn = connect(db_path)
    try:
        return build_panel(PostingRepository(conn), lambda p: evaluate(p, taxonomy, config))
    finally:
        conn.close()


def record_decision(db_path: Path, posting_id: int, status: PostingStatus) -> None:
    """Store the decision taken on a posting: the only write the panel makes."""
    if status not in DECISIONS:
        raise ValueError(f"the panel only records discarded or applied, not {status}")
    conn = connect(db_path)
    try:
        PostingRepository(conn).set_status(posting_id, status, note="panel")
    finally:
        conn.close()


def salary_text(posting: JobPosting) -> str:
    """``1.500.000–2.000.000 CLP/mes`` from the posting's range, or an empty string."""
    amounts = [a for a in (posting.salary_min, posting.salary_max) if a is not None]
    if not amounts:
        return ""
    text = "–".join(f"{a:,}".replace(",", ".") for a in dict.fromkeys(amounts))
    if posting.currency:
        text += f" {posting.currency}"
    if posting.salary_period:
        text += f"/{_PERIODS[posting.salary_period]}"
    return text
