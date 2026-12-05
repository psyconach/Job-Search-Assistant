"""Match score and master CV variant for each stored posting.

The score (0-100) combines two parts, weighted by ``match.skills_weight`` (0.7 by default):

- **Skills:** the share of the posting's skills that the master CV has. It is the same stack
  share the filters use (:func:`jobsearch.core.filters.stack_match`).
- **Role:** 100 when the title names something from a variant's "use for" column of the master
  CV ("Backend", "AI Engineer", "Power Platform"...), 50 otherwise. 50 is neutral: a generic
  title ("Software Engineer") gets no bonus, but no penalty either.

A posting is suggested when it passes the filters and its score reaches ``match.threshold``
(65 by default). A posting whose skills share is unknown gets no score: one without skill tags
(We Work Remotely stores none; Remote OK often tags only "programming") can show which CV
skills its text mentions, but not which ones it asks for and the CV lacks.

The variant (A-E) is the one whose "use for" terms the title names most, as the master CV
says which variant to use for which postings. Ties are broken by how many of the posting's
skills the variant shows (in its skill categories, headline, summary or bullets), then by the
order of the variants table.

Scoring is pure; the command line stores the results in the ``matches`` table (one row per
posting, replaced on every run) unless ``--dry-run`` is given.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

import yaml

from jobsearch.core.cv_master import CVMaster
from jobsearch.core.filters import (
    FilterConfig,
    FilterResult,
    config_section,
    evaluate,
    posting_skills,
)
from jobsearch.core.models import JobPosting, StoredPosting
from jobsearch.core.normalize import normalize_text
from jobsearch.core.skills import Skill, SkillTaxonomy

ROLE_NAMED = 100.0
ROLE_NEUTRAL = 50.0

# Seniority words dropped from "use for" terms ("ML Engineer junior" -> "ML Engineer").
_SENIORITY = frozenset({"junior", "jr", "senior", "sr", "ssr", "semisenior"})
_TERM_SEPARATORS = re.compile(r",|/|;|\s+(?:o|or|y|and)\s+", re.IGNORECASE)
_PARENTHETICAL = re.compile(r"\([^)]*\)")


# -- config ----------------------------------------------------------------


@dataclass(frozen=True)
class MatchConfig:
    threshold: float = 65.0  # minimum score to suggest a posting
    skills_weight: float = 0.7  # the rest of the score is role fit

    def __post_init__(self) -> None:
        if not 0 <= self.threshold <= 100:
            raise ValueError("match.threshold must be between 0 and 100")
        if not 0 <= self.skills_weight <= 1:
            raise ValueError("match.skills_weight must be between 0 and 1")


def load_match_config(config_path: Path) -> MatchConfig:
    """Read the ``match`` section of config.yaml; defaults when missing."""
    if not config_path.is_file():
        return MatchConfig()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    return MatchConfig(**config_section(data, "match", MatchConfig))


# -- variants --------------------------------------------------------------


def use_for_terms(text: str) -> tuple[str, ...]:
    """Terms of a variant's "use for" cell, split on commas, slashes and "o"/"or".

    Parentheses and seniority words are dropped: "ETL o datos junior" -> ("ETL", "datos").
    """
    terms: dict[str, None] = {}
    for part in _TERM_SEPARATORS.split(_PARENTHETICAL.sub(" ", text)):
        words = [word for word in part.split() if normalize_text(word) not in _SENIORITY]
        term = " ".join(words).strip(" .")
        if normalize_text(term):
            terms.setdefault(term, None)
    return tuple(terms)


def _title_index(title: str) -> tuple[str, frozenset[str]]:
    """Padded normalized title, and its words plus each pair of adjacent words joined."""
    words = normalize_text(title).split()
    joined = set(words) | {first + second for first, second in pairwise(words)}
    return f" {' '.join(words)} ", frozenset(joined)


def _names(index: tuple[str, frozenset[str]], term: str) -> bool:
    """Whole-word match that ignores spacing: "Full Stack" ~ "Fullstack", "Backend" ~ "Back-end"."""
    padded, joined = index
    key = normalize_text(term)
    return bool(key) and (f" {key} " in padded or key.replace(" ", "") in joined)


@dataclass(frozen=True)
class VariantProfile:
    """What a variant targets ("use for" terms) and which master CV skills it shows."""

    id: str
    name: str
    terms: tuple[str, ...]
    shown: frozenset[str]  # English skill names

    def title_terms(self, title: str) -> tuple[str, ...]:
        index = _title_index(title)
        return tuple(term for term in self.terms if _names(index, term))


def _variant_text(cv: CVMaster, variant_id: str) -> str:
    variant = cv.variant(variant_id)
    bullets = (*variant.bullet_ids, *variant.internship_bullet_ids)
    parts = [variant.headline.en, variant.summary.en]
    parts += [cv.bullet(bullet_id).text.en for bullet_id in bullets]
    return "\n".join(parts)


def variant_profiles(cv: CVMaster, taxonomy: SkillTaxonomy) -> tuple[VariantProfile, ...]:
    """One profile per variant, in the order of the variants table."""
    profiles = []
    for variant_id, variant in cv.variants.items():
        categories = {category.name.en for category in cv.skill_categories_for(variant_id)}
        everything = (*taxonomy.skills, *taxonomy.umbrellas)
        shown = {skill.name for skill in everything if skill.category in categories}
        shown |= {skill.name for skill in taxonomy.find_in_text(_variant_text(cv, variant_id))}
        profiles.append(
            VariantProfile(
                id=variant_id,
                name=variant.name,
                terms=use_for_terms(variant.use_for),
                shown=frozenset(shown),
            )
        )
    return tuple(profiles)


@dataclass(frozen=True)
class VariantChoice:
    id: str
    name: str
    reason: str
    title_terms: tuple[str, ...] = ()  # this variant's "use for" terms named in the title
    not_shown: tuple[str, ...] = ()  # posting skills the CV has but this variant does not show


def choose_variant(
    profiles: Sequence[VariantProfile], title: str, skills: Iterable[Skill]
) -> VariantChoice:
    """Most "use for" terms named in the title, then most posting skills shown, then order."""
    names = list(dict.fromkeys(skill.name for skill in skills))
    best: tuple[tuple[int, int], VariantProfile, tuple[str, ...]] | None = None
    tallies = []
    for profile in profiles:
        terms = profile.title_terms(title)
        rank = (len(terms), sum(name in profile.shown for name in names))
        tallies.append(f"{profile.id} {rank[0]}/{rank[1]}")
        if best is None or rank > best[0]:
            best = (rank, profile, terms)
    if best is None:
        raise ValueError("the master CV has no variants")
    _, profile, terms = best
    reason = f"title terms/skills shown (of {len(names)}) per variant: {', '.join(tallies)}"
    if terms:
        reason += f"; title names {', '.join(terms)}"
    not_shown = tuple(name for name in names if name not in profile.shown)
    return VariantChoice(profile.id, profile.name, reason, terms, not_shown)


# -- score -----------------------------------------------------------------


@dataclass(frozen=True)
class MatchResult:
    score: float | None  # None when the stack share is unknown (no skill tags)
    suggested: bool
    skills_pct: float | None
    role_pct: float
    title_terms: tuple[str, ...]  # "use for" terms of any variant named in the title
    variant: VariantChoice
    filter_result: FilterResult
    config: MatchConfig

    @property
    def matched(self) -> tuple[str, ...]:
        return self.filter_result.matched_skills

    @property
    def missing(self) -> tuple[str, ...]:
        return self.filter_result.missing_skills

    def details(self) -> dict[str, Any]:
        """JSON-ready breakdown stored next to the score."""
        screening = self.filter_result
        return {
            "suggested": self.suggested,
            "threshold": self.config.threshold,
            "skills_weight": self.config.skills_weight,
            "skills_pct": self.skills_pct,
            "role_pct": self.role_pct,
            "title_terms": list(self.title_terms),
            "variant": self.variant.id,
            "variant_reason": self.variant.reason,
            "not_shown": list(self.variant.not_shown),
            "matched": list(self.matched),
            "missing": list(self.missing),
            "filter": {
                "keep": screening.keep,
                "reasons": [str(reason) for reason in screening.reasons],
                "flags": [str(flag) for flag in screening.flags],
                "net_monthly_clp": screening.net_monthly_clp,
            },
        }


class Matcher:
    """Scores postings against one master CV (variant profiles are built once)."""

    def __init__(
        self,
        cv: CVMaster,
        taxonomy: SkillTaxonomy,
        config: MatchConfig | None = None,
        filter_config: FilterConfig | None = None,
    ) -> None:
        self.taxonomy = taxonomy
        self.config = config or MatchConfig()
        self.filter_config = filter_config or FilterConfig()
        self.profiles = variant_profiles(cv, taxonomy)

    def score(self, posting: JobPosting) -> MatchResult:
        screening = evaluate(posting, self.taxonomy, self.filter_config)
        skills = posting_skills(posting, self.taxonomy, self.filter_config.stack.ignore_tags)
        variant = choose_variant(self.profiles, posting.title, skills.matched)
        named = tuple(
            dict.fromkeys(term for p in self.profiles for term in p.title_terms(posting.title))
        )
        role = ROLE_NAMED if named else ROLE_NEUTRAL
        share = screening.stack_match
        score = None
        if share is not None:
            weight = self.config.skills_weight
            score = round(weight * share + (1 - weight) * role, 1)
        return MatchResult(
            score=score,
            suggested=screening.keep and score is not None and score >= self.config.threshold,
            skills_pct=share,
            role_pct=role,
            title_terms=named,
            variant=variant,
            filter_result=screening,
            config=self.config,
        )


# -- command line ----------------------------------------------------------


def _ranked(rows: list[tuple[StoredPosting, MatchResult]]):
    return sorted(rows, key=lambda row: (row[1].score is None, -(row[1].score or 0), row[0].id))


def _report(rows: list[tuple[StoredPosting, MatchResult]], show: str, limit: int) -> str:
    threshold = rows[0][1].config.threshold if rows else MatchConfig().threshold
    scored = [row for row in rows if row[1].score is not None]
    suggested = [row for row in rows if row[1].suggested]
    lines = [
        f"Postings: {len(rows)} | scored: {len(scored)} | no data: {len(rows) - len(scored)} | "
        f"suggested (>= {threshold:g}%): {len(suggested)}"
    ]
    for source in sorted({posting.source for posting, _ in rows}):
        mine = [result for posting, result in rows if posting.source == source]
        lines.append(
            f"  {source}: scored {sum(r.score is not None for r in mine)}, "
            f"suggested {sum(r.suggested for r in mine)}, "
            f"no data {sum(r.score is None for r in mine)}"
        )
    variants = Counter(result.variant.id for _, result in suggested)
    missing = Counter(tag.lower() for _, result in suggested for tag in result.missing)
    lines.append(
        "Variants of suggested: "
        + (", ".join(f"{k} {v}" for k, v in sorted(variants.items())) or "none")
    )
    lines.append(
        "Skills missing in suggested: "
        + (", ".join(f"{k} {v}" for k, v in missing.most_common(10)) or "none")
    )
    if show == "suggested":
        chosen = suggested
    elif show == "kept":
        chosen = [row for row in rows if row[1].filter_result.keep]
    else:
        chosen = rows
    if chosen and limit:
        lines.append(f"\n{show.capitalize()} postings, best first (up to {limit}):")
        for posting, result in _ranked(chosen)[:limit]:
            score = "  ?  " if result.score is None else f"{result.score:5.1f}"
            stack = "?" if result.skills_pct is None else f"{result.skills_pct:.0f}%"
            line = (
                f"  {score} #{posting.id} [{posting.source}] {posting.title} | {posting.company} "
                f"| variant {result.variant.id} | stack {stack} | role {result.role_pct:.0f}"
            )
            if result.missing:
                line += f" | missing: {', '.join(result.missing)}"
            elif result.score is None and result.matched:
                line += f" | CV skills in its text: {', '.join(result.matched)}"
            if not result.filter_result.keep:
                line += f" | discarded: {', '.join(result.filter_result.reasons)}"
            lines.append(line)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Score the stored postings, store the results and print a ranking."""
    import argparse

    from jobsearch.config import get_settings
    from jobsearch.core.cv_master import CVFormatError, load_cv_master
    from jobsearch.core.filters import load_filter_config
    from jobsearch.core.skills import load_synonyms
    from jobsearch.db import PostingRepository, connect

    parser = argparse.ArgumentParser(
        prog="python -m jobsearch.core.matcher",
        description="Score the stored postings against the master CV and pick a CV variant.",
    )
    parser.add_argument("--source", help="only postings from this source, e.g. getonboard")
    parser.add_argument("--show", choices=["suggested", "kept", "all"], default="suggested")
    parser.add_argument("--limit", type=int, default=20, help="postings to list (0 = none)")
    parser.add_argument(
        "--dry-run", action="store_true", help="print the ranking without saving it"
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    try:
        filter_config = load_filter_config(settings.config_path)
        config = load_match_config(settings.config_path)
        master = load_cv_master(settings.cv_master_path)
        taxonomy = SkillTaxonomy.from_cv(master, load_synonyms(settings.config_path))
    except (CVFormatError, OSError, ValueError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    if not settings.db_path.is_file():
        print(f"Error: no database at {settings.db_path}; fetch postings first", file=sys.stderr)
        return 1
    matcher = Matcher(master, taxonomy, config, filter_config)
    conn = connect(settings.db_path)
    try:
        repo = PostingRepository(conn)
        rows = [(posting, matcher.score(posting)) for posting in repo.list_postings(args.source)]
        written = None
        if not args.dry_run:
            written = repo.save_matches(
                (posting.id, result.score, result.details()) for posting, result in rows
            )
    finally:
        conn.close()
    print(_report(rows, args.show, args.limit))
    if written is None:
        print("\nDry run: nothing was saved.")
    else:
        print(f"\nSaved {written} matches; postings without data: {len(rows) - written}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
