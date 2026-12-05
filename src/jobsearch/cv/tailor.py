"""Assemble a tailored CV for one posting from pieces of the master CV.

Everything here is deterministic and only selects or reorders content that already exists in
the master CV: headline, summary, skills and bullets are copied as written. The posting is used
to pick the language, suggest a variant, order skills and report which of its keywords the CV
backs. Nothing is rewritten, and a skill from the posting that the master CV does not have is
never added.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from jobsearch.core.cv_master import Bullet, CVMaster, Language
from jobsearch.core.normalize import normalize_text
from jobsearch.core.skills import Skill, SkillTaxonomy

# Country names and codes as written in postings, normalized (see ``normalize_text``).
_US_CA = "us|usa|eeuu|ee uu|united states|united states of america|estados unidos|ca|canada"
_UK_IE_AU_NZ = (
    "gb|uk|united kingdom|reino unido|ie|ireland|irlanda|au|australia|nz|new zealand|nueva zelanda"
)


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split("|"))


# US Letter paper instead of A4.
LETTER_COUNTRIES = _names(_US_CA)
# Recruiters there expect no photo on a CV (anti-discrimination practice).
NO_PHOTO_COUNTRIES = LETTER_COUNTRIES | _names(_UK_IE_AU_NZ)

MAX_PROJECTS = 2

# Common words used to tell Spanish from English postings.
_SPANISH_TEXT = """de la el en y que los las del con para por una un se experiencia conocimientos
requisitos desarrollo empresa trabajo buscamos"""
_ENGLISH_TEXT = """the and of to in with for a an is are you we our experience skills requirements
development team work years"""
_SPANISH_WORDS = frozenset(_SPANISH_TEXT.split())
_ENGLISH_WORDS = frozenset(_ENGLISH_TEXT.split())


def detect_language(text: str) -> Language:
    """Spanish or English, by counting common words. Ties go to Spanish."""
    words = normalize_text(text).split()
    spanish = sum(word in _SPANISH_WORDS for word in words)
    english = sum(word in _ENGLISH_WORDS for word in words)
    return Language.EN if english > spanish else Language.ES


def wants_photo(country: str | None) -> bool:
    """Photo only when the posting's country is known and photos are customary there."""
    if not country or not normalize_text(country):
        return False
    return normalize_text(country) not in NO_PHOTO_COUNTRIES


def uses_letter(country: str | None) -> bool:
    return bool(country) and normalize_text(country) in LETTER_COUNTRIES


@dataclass(frozen=True)
class PositionBlock:
    title: str
    company: str
    location: str
    dates: str
    bullets: tuple[str, ...]


@dataclass(frozen=True)
class SkillLine:
    category: str
    items: tuple[str, ...]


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
    photo: bool
    letter: bool  # US Letter page instead of A4
    # Posting keywords that the master CV backs (English inventory names), in posting order.
    matched_keywords: tuple[str, ...] = ()
    # Why this variant was chosen, for the person to review.
    variant_reason: str = ""
    bullet_ids: tuple[str, ...] = ()


def _variant_text(cv: CVMaster, variant_id: str, language: Language) -> str:
    variant = cv.variant(variant_id)
    bullets = (*variant.bullet_ids, *variant.internship_bullet_ids)
    parts = [variant.headline.get(language), variant.summary.get(language)]
    parts += [cv.bullet(bullet_id).text.get(language) for bullet_id in bullets]
    return "\n".join(parts)


def suggest_variant(
    cv: CVMaster, taxonomy: SkillTaxonomy, offer_skills: list[Skill]
) -> tuple[str, str]:
    """Variant whose own headline, summary and bullets mention most of the posting's skills.

    Provisional rule until JOB-008 (match) exists. Ties go to the first variant listed.
    """
    wanted = set(offer_skills)
    best_id, best_hits = next(iter(cv.variants)), -1
    scores = []
    for variant_id in cv.variants:
        shown = set(taxonomy.find_in_text(_variant_text(cv, variant_id, Language.EN)))
        hits = len(wanted & shown)
        scores.append(f"{variant_id}={hits}")
        if hits > best_hits:
            best_id, best_hits = variant_id, hits
    reason = (
        f"posting skills shown by each variant: {', '.join(scores)} "
        f"(out of {len(wanted)} found in the posting)"
    )
    return best_id, reason


def _order_items(items: tuple[str, ...], taxonomy: SkillTaxonomy, wanted: set[Skill]):
    """Items the posting asks for first, keeping the master CV order inside each group."""
    hits = [item for item in items if taxonomy.lookup(item) in wanted]
    return tuple(hits + [item for item in items if item not in hits])


def _project_rank(project: Bullet, taxonomy: SkillTaxonomy, wanted: set[Skill], lang: Language):
    return len(wanted & set(taxonomy.find_in_text(project.text.get(lang))))


def tailor_cv(
    cv: CVMaster,
    taxonomy: SkillTaxonomy,
    offer_text: str,
    *,
    variant_id: str | None = None,
    language: Language | str | None = None,
    country: str | None = None,
) -> TailoredCV:
    """Pick the pieces of the master CV for one posting."""
    offer_skills = taxonomy.find_in_text(offer_text)
    wanted = set(offer_skills)
    lang = Language(language) if language else detect_language(offer_text)

    if variant_id:
        variant = cv.variant(variant_id)
        reason = "chosen by hand"
    else:
        suggested, reason = suggest_variant(cv, taxonomy, offer_skills)
        variant = cv.variant(suggested)

    skills = tuple(
        SkillLine(
            category=category.name.get(lang),
            items=_order_items(category.items(lang), taxonomy, wanted),
        )
        for category in cv.skill_categories_for(variant.id)
    )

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
                title=position.title.get(lang),
                company=position.company,
                location=position.location.get(lang),
                dates=position.dates.get(lang),
                bullets=tuple(cv.bullet(bullet_id).text.get(lang) for bullet_id in bullet_ids),
            )
        )

    # Projects with unfilled placeholders (e.g. no link yet) never go in the CV (D-07).
    ready = [project for project in cv.projects if not project.pending]
    ready.sort(key=lambda project: -_project_rank(project, taxonomy, wanted, lang))
    projects = tuple(project.text.get(lang) for project in ready[:MAX_PROJECTS])

    return TailoredCV(
        variant_id=variant.id,
        variant_name=variant.name,
        language=lang,
        headline=variant.headline.get(lang),
        summary=variant.summary.get(lang),
        skills=skills,
        positions=tuple(positions),
        projects=projects,
        education=tuple(entry.get(lang) for entry in cv.education),
        languages=cv.languages.get(lang),
        certifications=cv.certifications,
        photo=wants_photo(country),
        letter=uses_letter(country),
        matched_keywords=tuple(skill.name for skill in offer_skills),
        variant_reason=reason,
        bullet_ids=(*variant.bullet_ids, *variant.internship_bullet_ids),
    )


_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9]+")


def cv_filename(full_name: str | None, variant_id: str, company: str | None) -> str:
    """``CV_<Name>_<Variant>_<Company>.pdf`` with only ASCII letters, digits and underscores."""
    parts = ["CV", full_name or "", variant_id, company or ""]
    cleaned = [_UNSAFE_FILENAME.sub("_", normalize_text(part).title()).strip("_") for part in parts]
    cleaned[0], cleaned[2] = "CV", variant_id.upper()
    return "_".join(part for part in cleaned if part) + ".pdf"
