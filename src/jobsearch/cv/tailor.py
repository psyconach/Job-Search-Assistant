"""Assemble a tailored CV for one posting from pieces of the master CV.

Everything here is deterministic and only selects, reorders or drops content that already
exists in the master CV: headline, summary, skills and bullets are copied as written (skill
names lose the inventory's detail in parentheses, as the master CV's ATS template asks). The
posting is used to pick the language, suggest a variant (with the matcher's rule, see
:mod:`jobsearch.core.matcher`), order skills and projects, and decide what to trim when the CV
does not fit on one page. Nothing is rewritten, and a skill from the posting that the master CV
does not have is never added.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from jobsearch.core.cv_master import Bullet, CVMaster, Language, SkillCategory
from jobsearch.core.matcher import choose_variant, variant_profiles
from jobsearch.core.normalize import normalize_text
from jobsearch.core.skills import Skill, SkillTaxonomy

# Own projects (under a "###" subsection of "## Proyectos") shown before the fixed ones.
MAX_OWN_PROJECTS = 2

# Common words used to tell Spanish from English postings.
_SPANISH_TEXT = """de la el en y que los las del con para por una un se experiencia conocimientos
requisitos desarrollo empresa trabajo buscamos"""
_ENGLISH_TEXT = """the and of to in with for a an is are you we our experience skills requirements
development team work years"""
_SPANISH_WORDS = frozenset(_SPANISH_TEXT.split())
_ENGLISH_WORDS = frozenset(_ENGLISH_TEXT.split())

# Skill categories that only go in the CV when the posting asks for them (normalized names).
OPTIONAL_CATEGORIES = frozenset({"consultoria", "consulting"})
# Phrases (normalized) that show a posting asks for client work or consulting.
_CLIENT_WORK_TEXT = """trato con clientes|trato con el cliente|relacion con clientes|
reuniones con clientes|levantamiento de requerimientos|levantar requerimientos|
levantamiento de requisitos|consultoria|consultor|consultora|client facing|customer facing|
client meetings|requirements gathering|gathering requirements|consulting|consultant|
stakeholder management"""
CLIENT_WORK_PHRASES = tuple(
    phrase.strip() for phrase in _CLIENT_WORK_TEXT.replace("\n", "").split("|")
)

# Bullet tags that keep a bullet when trimming (the client-work bullet stays, per the template).
PROTECTED_TAGS = frozenset({"consultoria", "habilidades blandas", "soft skills"})

# Education notes that go in the CV: the technologies of the degree.
_TECH_NOTE = re.compile(r"tecnolog|technolog", re.IGNORECASE)


def detect_language(text: str) -> Language:
    """Spanish or English, by counting common words. Ties go to Spanish."""
    words = normalize_text(text).split()
    spanish = sum(word in _SPANISH_WORDS for word in words)
    english = sum(word in _ENGLISH_WORDS for word in words)
    return Language.EN if english > spanish else Language.ES


def asks_for_client_work(text: str) -> bool:
    """True when a posting mentions client work, requirements gathering or consulting."""
    haystack = f" {normalize_text(text)} "
    return any(f" {phrase} " in haystack for phrase in CLIENT_WORK_PHRASES)


_PARENTHETICAL = re.compile(r"\s*\(([^)]*)\)")


def short_name(item: str) -> str:
    """Inventory item without its detail in parentheses, keeping an acronym of the name.

    "Lambda (container images)" -> "Lambda", but "Model Context Protocol (MCP, Python SDK)"
    -> "Model Context Protocol (MCP)", because MCP is how postings name it.
    """
    match = _PARENTHETICAL.search(item)
    if not match:
        return item
    base = _PARENTHETICAL.sub("", item).strip()
    first = match.group(1).split(",")[0].strip()
    initials = "".join(word[0] for word in re.split(r"[\s-]+", base) if word).upper()
    if len(first) > 1 and first == initials:
        return f"{base} ({first})"
    return base


@dataclass(frozen=True)
class PositionBlock:
    key: str  # "current" or "internship"
    title: str
    company: str
    location: str
    dates: str
    bullets: tuple[str, ...]
    bullet_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillLine:
    category: str
    items: tuple[str, ...]
    # The posting asks for an item of this category or for the whole platform ("AWS").
    wanted: bool = False
    # Only in the CV because the posting asks for it (Consulting); first to go when trimming.
    optional: bool = False


@dataclass(frozen=True)
class TailoredCV:
    variant_id: str
    variant_name: str
    language: Language
    headline: str
    summary: str
    skills: tuple[SkillLine, ...]
    positions: tuple[PositionBlock, ...]
    projects: tuple[str, ...]
    education: tuple[str, ...]
    languages: str
    certifications: tuple[str, ...]
    # City and modality line of the master CV header, in the CV's language.
    location: str | None = None
    # Technologies of the degree, shown under the education entries.
    education_notes: tuple[str, ...] = ()
    # Posting keywords that the master CV backs (English inventory names), in posting order.
    matched_keywords: tuple[str, ...] = ()
    # Why this variant was chosen, for the person to review.
    variant_reason: str = ""
    # One-line internship bullet (ID ending in "-0") used when the CV must be shorter.
    internship_summary: tuple[str, str] | None = None  # (bullet id, text)
    # Posting skills found in each bullet, to drop the one that fits least.
    bullet_scores: Mapping[str, int] = field(default_factory=dict)
    # Bullets that are never trimmed (client work).
    protected_bullets: frozenset[str] = frozenset()

    @property
    def bullet_ids(self) -> tuple[str, ...]:
        return tuple(bullet_id for position in self.positions for bullet_id in position.bullet_ids)

    def shorten(self) -> tuple[TailoredCV, str] | None:
        """This CV with one more piece trimmed and what was trimmed, or None if nothing is left.

        Order from the master CV's ATS template: the optional Consulting line, the internship
        down to its one-line bullet, the last skill category the posting does not ask for, and
        the technical bullet of the current role that fits the posting least.
        """
        for step in (
            self.drop_optional_skills,
            self._shorten_internship,
            self.drop_unwanted_skills,
            self._drop_weakest_bullet,
        ):
            result = step()
            if result is not None:
                return result
        return None

    def drop_optional_skills(self) -> tuple[TailoredCV, str] | None:
        for line in reversed(self.skills):
            if line.optional:
                skills = tuple(other for other in self.skills if other is not line)
                return replace(self, skills=skills), f"skill line {line.category}"
        return None

    def _shorten_internship(self) -> tuple[TailoredCV, str] | None:
        if self.internship_summary is None:
            return None
        bullet_id, text = self.internship_summary
        for index, position in enumerate(self.positions):
            if position.key != "internship" or not position.bullet_ids:
                continue
            if position.bullet_ids == (bullet_id,):
                return None
            shorter = replace(position, bullets=(text,), bullet_ids=(bullet_id,))
            positions = (*self.positions[:index], shorter, *self.positions[index + 1 :])
            return replace(self, positions=positions), f"internship to {bullet_id}"
        return None

    def drop_unwanted_skills(self) -> tuple[TailoredCV, str] | None:
        if len(self.skills) <= 1:
            return None
        for line in reversed(self.skills):
            if not line.wanted:
                skills = tuple(other for other in self.skills if other is not line)
                return replace(self, skills=skills), f"skill line {line.category}"
        return None

    def _drop_weakest_bullet(self) -> tuple[TailoredCV, str] | None:
        for index, position in enumerate(self.positions):
            if position.key != "current":
                continue
            candidates = [
                (self.bullet_scores.get(bullet_id, 0), -order, bullet_id)
                for order, bullet_id in enumerate(position.bullet_ids)
                if bullet_id not in self.protected_bullets
            ]
            if len(candidates) <= 1:
                return None
            # Lowest score; on a tie, the last one in the variant's order.
            _, _, weakest = min(candidates)
            keep = [i for i, bullet_id in enumerate(position.bullet_ids) if bullet_id != weakest]
            shorter = replace(
                position,
                bullets=tuple(position.bullets[i] for i in keep),
                bullet_ids=tuple(position.bullet_ids[i] for i in keep),
            )
            positions = (*self.positions[:index], shorter, *self.positions[index + 1 :])
            return replace(self, positions=positions), f"bullet {weakest}"
        return None


def _order_items(items: tuple[str, ...], taxonomy: SkillTaxonomy, wanted: set[Skill]):
    """Items the posting asks for first, keeping the master CV order inside each group."""
    hits = [item for item in items if taxonomy.lookup(item) in wanted]
    return tuple(hits + [item for item in items if item not in hits])


def _skill_line(
    category: SkillCategory,
    lang: Language,
    taxonomy: SkillTaxonomy,
    wanted: set[Skill],
    *,
    optional: bool = False,
) -> SkillLine:
    names: list[str] = []
    for item in _order_items(category.items(lang), taxonomy, wanted):
        name = short_name(item)
        if name not in names:
            names.append(name)
    return SkillLine(
        category=category.name.get(lang),
        items=tuple(names),
        wanted=any(skill.category == category.name.en for skill in wanted),
        optional=optional,
    )


def _is_optional(category: SkillCategory) -> bool:
    return bool(
        {normalize_text(category.name.es), normalize_text(category.name.en)} & OPTIONAL_CATEGORIES
    )


def _fit(bullet: Bullet, taxonomy: SkillTaxonomy, wanted: set[Skill], lang: Language) -> int:
    return len(wanted & set(taxonomy.find_in_text(bullet.text.get(lang))))


def _projects(cv: CVMaster, taxonomy: SkillTaxonomy, wanted: set[Skill], lang: Language):
    """Up to two own projects that fit best, then the fixed ones; never pending ones (D-07)."""
    ready = [project for project in cv.projects if not project.pending]
    own = [project for project in ready if project.group is not None]
    own.sort(key=lambda project: -_fit(project, taxonomy, wanted, lang))  # stable on ties
    fixed = [project for project in ready if project.group is None]
    return tuple(project.text.get(lang) for project in (*own[:MAX_OWN_PROJECTS], *fixed))


def tailor_cv(
    cv: CVMaster,
    taxonomy: SkillTaxonomy,
    offer_text: str,
    *,
    title: str = "",
    skills: Sequence[Skill] | None = None,
    variant_id: str | None = None,
    language: Language | str | None = None,
) -> TailoredCV:
    """Pick the pieces of the master CV for one posting.

    ``skills`` are the posting's master CV skills when the caller already has them (a stored
    posting's tags, see :func:`jobsearch.core.filters.posting_skills`); otherwise they are found
    in ``offer_text``. Without ``variant_id``, the variant is chosen as the matcher does, so a
    stored posting gets the same variant here and in its match.
    """
    offer_skills = list(skills) if skills is not None else taxonomy.find_in_text(offer_text)
    wanted = set(offer_skills)
    lang = Language(language) if language else detect_language(offer_text)

    if variant_id:
        variant = cv.variant(variant_id)
        reason = "chosen by hand"
    else:
        choice = choose_variant(variant_profiles(cv, taxonomy), title, offer_skills)
        variant = cv.variant(choice.id)
        reason = choice.reason

    lines = [
        _skill_line(category, lang, taxonomy, wanted)
        for category in cv.skill_categories_for(variant.id)
        if not _is_optional(category)
    ]
    client_work = asks_for_client_work(f"{title}\n{offer_text}")
    for category in cv.skills:
        if _is_optional(category):
            line = _skill_line(category, lang, taxonomy, wanted, optional=True)
            if line.wanted or client_work:
                lines.append(line)

    positions = []
    for key, bullet_ids in (
        ("current", variant.bullet_ids),
        ("internship", variant.internship_bullet_ids),
    ):
        try:
            position = cv.position(key)
        except KeyError:
            continue
        positions.append(
            PositionBlock(
                key=key,
                title=position.title.get(lang),
                company=position.company,
                location=position.location.get(lang),
                dates=position.dates.get(lang),
                bullets=tuple(cv.bullet(bullet_id).text.get(lang) for bullet_id in bullet_ids),
                bullet_ids=tuple(bullet_ids),
            )
        )

    summary_id = None
    if variant.internship_bullet_ids:
        try:
            internship = cv.position("internship")
        except KeyError:
            internship = None
        if internship is not None:
            summary_id = next((i for i in internship.bullet_ids if i.endswith("-0")), None)

    used = [
        cv.bullet(bullet_id) for bullet_id in (*variant.bullet_ids, *variant.internship_bullet_ids)
    ]
    protected = {
        bullet.id
        for bullet in used
        if {normalize_text(tag) for tag in bullet.tags} & PROTECTED_TAGS
    }
    tech_notes = (note.get(lang) for note in cv.education_details)

    return TailoredCV(
        variant_id=variant.id,
        variant_name=variant.name,
        language=lang,
        headline=variant.headline.get(lang),
        summary=variant.summary.get(lang),
        skills=tuple(lines),
        positions=tuple(positions),
        projects=_projects(cv, taxonomy, wanted, lang),
        education=tuple(entry.get(lang) for entry in cv.education),
        languages=cv.languages.get(lang),
        certifications=cv.certifications,
        location=cv.header_location.get(lang) if cv.header_location else None,
        education_notes=tuple(note for note in tech_notes if _TECH_NOTE.search(note)),
        matched_keywords=tuple(skill.name for skill in offer_skills),
        variant_reason=reason,
        internship_summary=(
            (summary_id, cv.bullet(summary_id).text.get(lang)) if summary_id else None
        ),
        bullet_scores={bullet.id: _fit(bullet, taxonomy, wanted, lang) for bullet in used},
        protected_bullets=frozenset(protected),
    )


_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9]+")


def cv_filename(full_name: str | None, variant_id: str, company: str | None) -> str:
    """``CV_<Name>_<Variant>_<Company>.pdf`` with only ASCII letters, digits and underscores."""
    parts = ["CV", full_name or "", variant_id, company or ""]
    cleaned = [_UNSAFE_FILENAME.sub("_", normalize_text(part).title()).strip("_") for part in parts]
    cleaned[0], cleaned[2] = "CV", variant_id.upper()
    return "_".join(part for part in cleaned if part) + ".pdf"
