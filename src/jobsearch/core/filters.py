"""Hard filters on stored postings: salary, work modality and location, and stack.

A posting is discarded only when the data proves it does not fit; missing data never discards
it (it is kept with a flag so the dashboard can show what is unknown). Years of experience are
never checked, and asking for advanced English only adds a flag.

- **Salary:** the top of the published range (or the only value) is turned into a monthly
  amount, converted to Chilean pesos with a fixed rate, and reduced to an estimated net pay
  with ``net_ratio`` (published salaries are gross). It must reach ``min_clp_net``. If
  ``min_usd_monthly`` is set, salaries in US dollars are compared with it instead (gross).
- **Modality:** the modality must be accepted. Hybrid and on-site postings must name one of
  the accepted cities (in the location, title or description); when the location is known and
  is neither one of them nor Chile, the posting is discarded.
- **Stack:** the share of the posting's skills that the master CV has (posting tags, plus CV
  skills mentioned in the title or description) must be at least ``min_match`` percent.
  Missing skills do not discard a posting above that share (the user trains in them). A
  posting without skill tags has an unknown share (its text never shows what is missing).
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from jobsearch.core.models import JobPosting, Modality, SalaryPeriod
from jobsearch.core.normalize import normalize_text
from jobsearch.core.skills import Skill, SkillTaxonomy

HOURS_PER_MONTH = 160

# Tags that describe the role, seniority or contract rather than a skill. They would count as
# "missing" skills and lower the stack share of every posting, so they are not counted.
DEFAULT_IGNORED_TAGS = frozenset(
    {
        "dev",
        "developer",
        "development",
        "engineer",
        "engineering",
        "software",
        "software engineer",
        "software development",
        "programming",
        "programmer",
        "tech",
        "technical",
        "code",
        "coding",
        "senior",
        "junior",
        "mid",
        "mid level",
        "lead",
        "principal",
        "staff",
        "intern",
        "internship",
        "trainee",
        "full time",
        "part time",
        "contract",
        "contractor",
        "freelance",
        "remote",
        "digital nomad",
        "worldwide",
        "anywhere",
        "english",
        "spanish",
        "ingles",
        "backend",
        "back end",
        "frontend",
        "front end",
        "full stack",
        "fullstack",
        "web",
        "startup",
        "saas",
    }
)

# Advanced English requests ("C1", "fluent English", "inglés avanzado"...), on normalized text.
_ADVANCED_ENGLISH = re.compile(
    r"\b(?:"
    r"(?:advanced|fluent|fluency|native|proficient|excellent|bilingual|full professional)"
    r"(?: \w+){0,3} english"
    r"|english(?: \w+){0,3} (?:advanced|fluent|fluency|native|c1|c2|bilingual)"
    r"|ingles(?: \w+){0,3} (?:avanzado|fluido|nativo|c1|c2|bilingue)"
    r"|(?:avanzado|fluido|nativo|bilingue)(?: \w+){0,3} ingles"
    r"|bilingue"
    r")\b"
)


class Reason(StrEnum):
    """Why a posting is discarded."""

    SALARY = "salary_below_minimum"
    MODALITY = "modality_not_accepted"
    LOCATION = "location_not_accepted"
    STACK = "stack_match_below_minimum"


class Flag(StrEnum):
    """Something to show next to a kept posting."""

    SALARY_UNKNOWN = "salary_unknown"
    SALARY_UNCONVERTED = "salary_currency_unknown"
    MODALITY_UNKNOWN = "modality_unknown"
    LOCATION_UNVERIFIED = "location_unverified"
    STACK_UNKNOWN = "stack_unknown"
    ADVANCED_ENGLISH = "advanced_english"


@dataclass(frozen=True)
class SalaryRule:
    min_clp_net: int = 1_000_000
    usd_to_clp: float = 1000.0
    net_ratio: float = 0.8
    min_usd_monthly: float | None = None
    keep_without_salary: bool = True

    def __post_init__(self) -> None:
        if self.min_clp_net < 0:
            raise ValueError("salary.min_clp_net cannot be negative")
        if self.usd_to_clp <= 0:
            raise ValueError("salary.usd_to_clp must be positive")
        if not 0 < self.net_ratio <= 1:
            raise ValueError("salary.net_ratio must be between 0 (exclusive) and 1")
        if self.min_usd_monthly is not None and self.min_usd_monthly < 0:
            raise ValueError("salary.min_usd_monthly cannot be negative")


@dataclass(frozen=True)
class ModalityRule:
    accept: tuple[Modality, ...] = (Modality.REMOTE, Modality.HYBRID, Modality.ONSITE)
    hybrid_locations: tuple[str, ...] = ("Santiago", "Los Andes")
    onsite_locations: tuple[str, ...] = ("Santiago", "Los Andes")
    home_country: str = "Chile"
    keep_unknown: bool = True


@dataclass(frozen=True)
class StackRule:
    min_match: float = 60.0
    ignore_tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not 0 <= self.min_match <= 100:
            raise ValueError("stack.min_match must be between 0 and 100")


@dataclass(frozen=True)
class FilterConfig:
    salary: SalaryRule = field(default_factory=SalaryRule)
    modality: ModalityRule = field(default_factory=ModalityRule)
    stack: StackRule = field(default_factory=StackRule)


@dataclass(frozen=True)
class FilterResult:
    keep: bool
    reasons: tuple[Reason, ...] = ()
    flags: tuple[Flag, ...] = ()
    net_monthly_clp: int | None = None  # estimated net pay (top of the range)
    stack_match: float | None = None  # percent of the posting's skills the CV has
    matched_skills: tuple[str, ...] = ()  # master CV names
    missing_skills: tuple[str, ...] = ()  # posting tags the CV does not have


# -- config ----------------------------------------------------------------


def config_section(data: dict[str, Any], key: str, rule: type) -> dict[str, Any]:
    """The ``key`` mapping of a parsed config.yaml, rejecting keys ``rule`` does not define."""
    section = data.get(key) or {}
    if not isinstance(section, dict):
        raise ValueError(f"'{key}' must be a mapping")
    unknown = set(section) - {f.name for f in fields(rule)}
    if unknown:
        raise ValueError(f"unknown keys in {key}: {', '.join(sorted(unknown))}")
    return dict(section)


def _strings(value: Any) -> tuple[str, ...]:
    return tuple(str(item) for item in value or ())


def load_filter_config(config_path: Path) -> FilterConfig:
    """Read ``salary``, ``modality`` and ``stack`` from config.yaml; defaults when missing."""
    if not config_path.is_file():
        return FilterConfig()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    salary = config_section(data, "salary", SalaryRule)
    modality = config_section(data, "modality", ModalityRule)
    stack = config_section(data, "stack", StackRule)
    if "accept" in modality:
        try:
            modality["accept"] = tuple(Modality(str(m)) for m in modality["accept"] or ())
        except ValueError as error:
            raise ValueError(f"modality.accept: {error}") from error
    for key in ("hybrid_locations", "onsite_locations"):
        if key in modality:
            modality[key] = _strings(modality[key])
    if "ignore_tags" in stack:
        stack["ignore_tags"] = _strings(stack["ignore_tags"])
    return FilterConfig(
        salary=SalaryRule(**salary), modality=ModalityRule(**modality), stack=StackRule(**stack)
    )


# -- rules -----------------------------------------------------------------


def _contains(haystack: str, term: str) -> bool:
    needle = normalize_text(term)
    return bool(needle) and f" {needle} " in haystack


def monthly_amount(posting: JobPosting) -> int | None:
    """Top of the published salary range per month, in the posting's currency."""
    amount = posting.salary_max or posting.salary_min
    if amount is None:
        return None
    if posting.salary_period is SalaryPeriod.YEAR:
        return round(amount / 12)
    if posting.salary_period is SalaryPeriod.HOUR:
        return amount * HOURS_PER_MONTH
    return amount  # monthly, or no period given


def _check_salary(posting: JobPosting, rule: SalaryRule) -> tuple[Reason | Flag | None, int | None]:
    monthly = monthly_amount(posting)
    if monthly is None:
        return (None if rule.keep_without_salary else Reason.SALARY), None
    if posting.currency == "USD":
        net_clp = round(monthly * rule.usd_to_clp * rule.net_ratio)
        if rule.min_usd_monthly is not None:
            return (None if monthly >= rule.min_usd_monthly else Reason.SALARY), net_clp
    elif posting.currency == "CLP":
        net_clp = round(monthly * rule.net_ratio)
    else:
        return Flag.SALARY_UNCONVERTED, None
    return (None if net_clp >= rule.min_clp_net else Reason.SALARY), net_clp


def _check_modality(posting: JobPosting, rule: ModalityRule) -> Reason | Flag | None:
    if posting.modality is None:
        return Flag.MODALITY_UNKNOWN if rule.keep_unknown else Reason.MODALITY
    if posting.modality not in rule.accept:
        return Reason.MODALITY
    if posting.modality is Modality.REMOTE:
        return None
    cities = rule.hybrid_locations if posting.modality is Modality.HYBRID else rule.onsite_locations
    where = " ".join([posting.location or "", posting.title, posting.description])
    text = f" {normalize_text(where)} "
    if any(_contains(text, city) for city in cities):
        return None
    location = f" {normalize_text(posting.location or '')} "
    if location.strip() and not _contains(location, rule.home_country):
        return Reason.LOCATION
    return Flag.LOCATION_UNVERIFIED if rule.keep_unknown else Reason.LOCATION


@dataclass(frozen=True)
class PostingSkills:
    """The skills a posting asks for: the ones the master CV has and the tags it lacks."""

    matched: tuple[Skill, ...]
    missing: tuple[str, ...]  # tags as the posting writes them
    tagged: bool  # at least one tag is a skill (not a role, seniority or contract word)

    @property
    def share(self) -> float | None:
        """Percent of the skills that the master CV has, or None when it cannot be told.

        Without a skill tag, the description shows which CV skills it mentions but never which
        ones are missing, so the share would always be 100%: it is unknown instead.
        """
        total = len(self.matched) + len(self.missing)
        if not self.tagged or not total:
            return None
        return round(100 * len(self.matched) / total, 1)


def posting_skills(
    posting: JobPosting, taxonomy: SkillTaxonomy, ignore_tags: Iterable[str] = ()
) -> PostingSkills:
    """Master CV skills the posting asks for, and the posting tags the CV does not have.

    The posting's skills are its tags (minus role and seniority words) and the master CV
    skills mentioned in its title or description. A tag that is exactly a platform category
    of the CV ("AWS") counts as that umbrella skill (see :mod:`jobsearch.core.skills`).
    """
    ignored = DEFAULT_IGNORED_TAGS | {normalize_text(tag) for tag in ignore_tags}
    matched: dict[str, Skill] = {}
    missing: dict[str, str] = {}
    tagged = False
    for tag in posting.skills:
        key = normalize_text(tag)
        if not key or key in ignored:
            continue
        tagged = True
        skill = taxonomy.lookup(tag)
        found = [skill] if skill else taxonomy.find_in_text(tag)
        if found:
            for item in found:
                matched.setdefault(item.name, item)
        else:
            missing.setdefault(key, tag)
    for skill in taxonomy.find_in_text(f"{posting.title}\n{posting.description}"):
        matched.setdefault(skill.name, skill)
    return PostingSkills(tuple(matched.values()), tuple(missing.values()), tagged)


def stack_match(
    posting: JobPosting, taxonomy: SkillTaxonomy, ignore_tags: Iterable[str] = ()
) -> tuple[float | None, tuple[str, ...], tuple[str, ...]]:
    """Percent of the posting's skills that the master CV has, with matched and missing ones.

    The percent is ``None`` when the posting has no skill tag (see
    :attr:`PostingSkills.share`); the CV skills its text mentions are still returned.
    """
    skills = posting_skills(posting, taxonomy, ignore_tags)
    return skills.share, tuple(skill.name for skill in skills.matched), skills.missing


def asks_advanced_english(posting: JobPosting) -> bool:
    return bool(_ADVANCED_ENGLISH.search(normalize_text(f"{posting.title}\n{posting.description}")))


def evaluate(posting: JobPosting, taxonomy: SkillTaxonomy, config: FilterConfig) -> FilterResult:
    """Apply every filter to one posting."""
    reasons: list[Reason] = []
    flags: list[Flag] = []

    def note(outcome: Reason | Flag | None) -> None:
        if isinstance(outcome, Reason):
            reasons.append(outcome)
        elif isinstance(outcome, Flag):
            flags.append(outcome)

    salary_outcome, net_clp = _check_salary(posting, config.salary)
    note(salary_outcome)
    if monthly_amount(posting) is None:
        flags.append(Flag.SALARY_UNKNOWN)
    note(_check_modality(posting, config.modality))
    share, matched, missing = stack_match(posting, taxonomy, config.stack.ignore_tags)
    if share is None:
        flags.append(Flag.STACK_UNKNOWN)
    elif share < config.stack.min_match:
        reasons.append(Reason.STACK)
    if asks_advanced_english(posting):
        flags.append(Flag.ADVANCED_ENGLISH)
    return FilterResult(
        keep=not reasons,
        reasons=tuple(reasons),
        flags=tuple(flags),
        net_monthly_clp=net_clp,
        stack_match=share,
        matched_skills=matched,
        missing_skills=missing,
    )


# -- command line ----------------------------------------------------------


def _report(results: list[tuple[Any, FilterResult]], show: str, limit: int) -> str:
    kept = [r for r in results if r[1].keep]
    lines = [
        f"Postings: {len(results)} | kept: {len(kept)} | discarded: {len(results) - len(kept)}"
    ]
    by_source = Counter((p.source, res.keep) for p, res in results)
    for source in sorted({p.source for p, _ in results}):
        lines.append(
            f"  {source}: kept {by_source[(source, True)]}, discarded {by_source[(source, False)]}"
        )
    reasons = Counter(reason for _, res in results for reason in res.reasons)
    flags = Counter(flag for _, res in results if res.keep for flag in res.flags)
    missing = Counter(tag.lower() for _, res in results for tag in res.missing_skills)
    lines.append(
        "Discard reasons: " + (", ".join(f"{k} {v}" for k, v in reasons.most_common()) or "none")
    )
    lines.append(
        "Flags on kept: " + (", ".join(f"{k} {v}" for k, v in flags.most_common()) or "none")
    )
    lines.append(
        "Most common missing tags: "
        + (", ".join(f"{k} {v}" for k, v in missing.most_common(15)) or "none")
    )
    chosen = [r for r in results if show == "all" or r[1].keep == (show == "kept")]
    if chosen and limit:
        lines.append(f"\n{show.capitalize()} postings (up to {limit}):")
        for posting, res in chosen[:limit]:
            share = "?" if res.stack_match is None else f"{res.stack_match:.0f}%"
            net = (
                "?" if res.net_monthly_clp is None else f"{res.net_monthly_clp:,}".replace(",", ".")
            )
            why = ", ".join([*res.reasons, *res.flags]) or "-"
            lines.append(
                f"  #{posting.id} [{posting.source}] {posting.title} | {posting.company} | "
                f"{posting.modality or '?'} | stack {share} | net CLP {net} | {why}"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Evaluate the stored postings and print a summary (nothing is written)."""
    import argparse

    from jobsearch.config import get_settings
    from jobsearch.core.cv_master import CVFormatError, load_cv_master
    from jobsearch.core.skills import load_synonyms
    from jobsearch.db import PostingRepository, connect

    parser = argparse.ArgumentParser(
        prog="python -m jobsearch.core.filters",
        description="Apply the salary, modality and stack filters to the stored postings.",
    )
    parser.add_argument("--source", help="only postings from this source, e.g. getonboard")
    parser.add_argument("--show", choices=["kept", "discarded", "all"], default="kept")
    parser.add_argument("--limit", type=int, default=20, help="postings to list (0 = none)")
    args = parser.parse_args(argv)

    settings = get_settings()
    try:
        config = load_filter_config(settings.config_path)
        master = load_cv_master(settings.cv_master_path)
        taxonomy = SkillTaxonomy.from_cv(master, load_synonyms(settings.config_path))
    except (CVFormatError, OSError, ValueError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    if not settings.db_path.is_file():
        print(f"Error: no database at {settings.db_path}; fetch postings first", file=sys.stderr)
        return 1
    conn = connect(settings.db_path)
    try:
        postings = PostingRepository(conn).list_postings(source=args.source)
    finally:
        conn.close()
    results = [(posting, evaluate(posting, taxonomy, config)) for posting in postings]
    print(_report(results, args.show, args.limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
