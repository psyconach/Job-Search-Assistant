"""Parser for the master CV: the single source of truth for every tailored CV.

The master CV is a Markdown file kept outside this repository (its path comes from
``CV_MASTER_PATH``). It holds variants A-E, bilingual headlines and summaries, a skills
inventory, a bank of bullets identified by ID and tagged, personal projects, education and
languages. This module turns it into typed objects; it never adds or rewrites content.

Expected layout (level-2 headings, Spanish names as written in the file):

* ``## Variantes`` - table: ID | name | use for | skill order | current-role bullets | internship
* ``## Titulares`` - table: variant | Spanish | English
* ``## Perfiles`` - one ``### <ID> · <name>`` block per variant with ``- **ES:**`` / ``- **EN:**``
* ``## Habilidades`` - ``**Español**`` and ``**English**`` lists of ``- **Category:** a, b``
* ``## Experiencia`` - ``### Cargo actual`` and ``### Práctica`` with a role line and bullets
  written as ``**BRK-1 · Title** · `tag` `tag``` followed by ES/EN lines
* ``## Encabezado`` (optional) - header template per language (code blocks); its city and
  modality line is read
* ``## Proyectos`` (optional) - bullets in the same format (IDs like ``PROJ-01`` or
  ``PROY-MIMS``); the ones directly under the heading always go in a CV, the ones under a
  ``###`` subsection ("Proyectos propios") are picked per posting
* ``## Educación`` (notes like "Tecnologías / Technologies: Java, MySQL" are read in both
  languages), ``## Idiomas`` and ``## Certificaciones`` (optional)

Text between square brackets that is not a Markdown link (``[link]``, ``[email]``) is a
placeholder the owner has not filled in yet, so it is dropped.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable, Mapping
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from jobsearch.core.normalize import normalize_text


class CVFormatError(ValueError):
    """The master CV does not follow the expected layout."""


class Language(StrEnum):
    ES = "es"
    EN = "en"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class Bilingual(_Frozen):
    es: str
    en: str

    def get(self, language: Language | str) -> str:
        return self.es if Language(language) is Language.ES else self.en


class Bullet(_Frozen):
    id: str
    title: str
    tags: tuple[str, ...]
    text: Bilingual
    group: str | None = None
    # True when the source text had unfilled [placeholders] (e.g. a project without its link).
    pending: bool = False


class Position(_Frozen):
    key: str  # "current" or "internship"
    title: Bilingual
    company: str
    location: Bilingual
    dates: Bilingual
    bullet_ids: tuple[str, ...]


class SkillCategory(_Frozen):
    name: Bilingual
    items_es: tuple[str, ...]
    items_en: tuple[str, ...]

    def items(self, language: Language | str) -> tuple[str, ...]:
        return self.items_es if Language(language) is Language.ES else self.items_en


class Variant(_Frozen):
    id: str
    name: str
    use_for: str
    skill_order: tuple[str, ...]  # category names as written in the variants table
    bullet_ids: tuple[str, ...]  # current role, in order
    internship_bullet_ids: tuple[str, ...]
    headline: Bilingual
    summary: Bilingual


class CVMaster(_Frozen):
    variants: dict[str, Variant]
    positions: tuple[Position, ...]
    bullets: dict[str, Bullet]
    projects: tuple[Bullet, ...]
    skills: tuple[SkillCategory, ...]
    education: tuple[Bilingual, ...]
    education_notes: tuple[str, ...]
    languages: Bilingual
    certifications: tuple[str, ...]
    # Education notes written in both languages ("Tecnologías / Technologies: ...").
    education_details: tuple[Bilingual, ...] = ()
    # City and modality line of the header template ("## Encabezado"), when the CV has one.
    header_location: Bilingual | None = None

    def variant(self, variant_id: str) -> Variant:
        try:
            return self.variants[variant_id.upper()]
        except KeyError:
            known = ", ".join(self.variants)
            raise KeyError(f"Unknown variant {variant_id!r}; known variants: {known}") from None

    def bullet(self, bullet_id: str) -> Bullet:
        return self.bullets[bullet_id]

    def position(self, key: str) -> Position:
        for position in self.positions:
            if position.key == key:
                return position
        raise KeyError(f"No position with key {key!r}")

    def skill_categories_for(self, variant_id: str) -> tuple[SkillCategory, ...]:
        """Skill categories in the order the variant asks for, without repeats."""
        variant = self.variant(variant_id)
        ordered: list[SkillCategory] = []
        for name in variant.skill_order:
            for category in _resolve_category(name, self.skills, variant.id):
                if category not in ordered:
                    ordered.append(category)
        return tuple(ordered)


# --- Parsing helpers -------------------------------------------------------------------------

REQUIRED_SECTIONS = (
    "Variantes",
    "Titulares",
    "Perfiles",
    "Habilidades",
    "Experiencia",
    "Educación",
    "Idiomas",
)
OPTIONAL_SECTIONS = ("Encabezado", "Proyectos", "Certificaciones")

# Names in the variants table that stand for several inventory categories.
DEFAULT_CATEGORY_ALIASES: Mapping[str, tuple[str, ...]] = {
    "cloud": ("AWS", "Azure"),
    "power platform": ("Low-code",),
}

_BILINGUAL_LINE = re.compile(r"^\s*-\s*\*\*(ES|EN):\*\*\s*(.+?)\s*$")
# Bullet IDs are a capital prefix and a number or name: BRK-1, PROJ-01, PROY-MIMS.
_BULLET_HEADER = re.compile(r"^\*\*([A-Z]+-[A-Z0-9]+)\s*·\s*(.+?)\*\*\s*(?:·\s*(.*))?$")
# Education note in both languages: "ES label / EN label: items" or "...: ES items / EN items".
_BILINGUAL_NOTE = re.compile(r"^(?P<es>[^/:]+?)\s*/\s*(?P<en>[^:]+?):\s*(?P<items>.+)$")
_TAG = re.compile(r"`([^`]+)`")
_SKILL_LINE = re.compile(r"^\s*-\s*\*\*(.+?):\*\*\s*(.+?)\s*$")
_ROLE_LINE = re.compile(r"^\*\*(.+?)\*\*\s*,\s*(.+)$")
_PLACEHOLDER = re.compile(r"\s*\[[^\]]*\](?!\()")
_PARENTHETICAL = re.compile(r"\s*\([^)]*\)")
_EMPTY_CELL = {"", "—", "-", "–"}


def _strip_placeholders(text: str) -> str:
    return re.sub(r"\s{2,}", " ", _PLACEHOLDER.sub("", text)).strip()


def _split_sections(markdown: str, marker: str) -> dict[str, list[str]]:
    """Split by headings of one level (``marker`` is "## " or "### "), ignoring code fences."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    in_fence = False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            if current is not None:
                current.append(line)
            continue
        if not in_fence and line.startswith(marker):
            current = sections.setdefault(line[len(marker) :].strip(), [])
            continue
        if current is not None:
            current.append(line)
    return sections


def _find_section(sections: dict[str, list[str]], prefix: str) -> list[str] | None:
    wanted = normalize_text(prefix)
    for title, body in sections.items():
        if normalize_text(title).startswith(wanted):
            return body
    return None


def _require(sections: dict[str, list[str]], prefix: str) -> list[str]:
    body = _find_section(sections, prefix)
    if body is None:
        raise CVFormatError(f"Missing section '## {prefix}' in the master CV")
    return body


def _table_rows(lines: Iterable[str], section: str, columns: int) -> list[list[str]]:
    rows = [line.strip() for line in lines if line.strip().startswith("|")]
    body = [row for row in rows[1:] if not re.fullmatch(r"\|[\s:|-]+\|", row)]
    parsed = []
    for row in body:
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        if len(cells) != columns:
            raise CVFormatError(
                f"Section '{section}': expected {columns} columns, found {len(cells)} in: {row}"
            )
        parsed.append(cells)
    if not parsed:
        raise CVFormatError(f"Section '{section}': the table is missing or empty")
    return parsed


def _id_list(cell: str) -> tuple[str, ...]:
    if cell in _EMPTY_CELL:
        return ()
    return tuple(part.strip() for part in cell.split(",") if part.strip())


def _bilingual(lines: Iterable[str], context: str) -> Bilingual:
    found: dict[str, str] = {}
    for line in lines:
        match = _BILINGUAL_LINE.match(line)
        if match and match.group(1) not in found:
            found[match.group(1)] = _strip_placeholders(match.group(2))
    missing = [lang for lang in ("ES", "EN") if lang not in found]
    if missing:
        raise CVFormatError(f"{context}: missing '- **{missing[0]}:**' line")
    return Bilingual(es=found["ES"], en=found["EN"])


def _split_items(text: str) -> tuple[str, ...]:
    """Split a comma-separated list, keeping commas inside parentheses."""
    items, depth, current = [], 0, []
    for char in text:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        if char == "," and depth == 0:
            items.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    items.append("".join(current).strip())
    return tuple(item for item in items if item)


_VariantRow = tuple[str, str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...]]


def _parse_variants(body: list[str]) -> list[_VariantRow]:
    rows = _table_rows(body, "Variantes", 6)
    parsed = []
    for variant_id, name, use_for, order, bullets, internship in rows:
        skill_order = tuple(
            _PARENTHETICAL.sub("", part).strip() for part in order.split("·") if part.strip()
        )
        parsed.append(
            (
                variant_id.strip("*"),
                name,
                use_for,
                skill_order,
                _id_list(bullets),
                _id_list(internship),
            )
        )
    return parsed


def _parse_profiles(body: list[str]) -> dict[str, Bilingual]:
    profiles = {}
    for title, lines in _split_sections("\n".join(body), "### ").items():
        variant_id = title.split("·")[0].strip()
        profiles[variant_id] = _bilingual(lines, f"Section 'Perfiles', variant {variant_id}")
    return profiles


def _parse_skills(body: list[str]) -> tuple[SkillCategory, ...]:
    lists: dict[str, list[tuple[str, tuple[str, ...]]]] = {"es": [], "en": []}
    current: str | None = None
    for line in body:
        stripped = line.strip()
        if stripped == "**Español**":
            current = "es"
        elif stripped == "**English**":
            current = "en"
        elif current and (match := _SKILL_LINE.match(line)):
            lists[current].append((match.group(1).strip(), _split_items(match.group(2))))
    if not lists["es"] or not lists["en"]:
        missing = "Español" if not lists["es"] else "English"
        raise CVFormatError(f"Section 'Habilidades': missing the '**{missing}**' list")
    if len(lists["es"]) != len(lists["en"]):
        raise CVFormatError(
            "Section 'Habilidades': the Spanish and English lists have a different number of "
            f"categories ({len(lists['es'])} vs {len(lists['en'])})"
        )
    categories = []
    for (name_es, items_es), (name_en, items_en) in zip(lists["es"], lists["en"], strict=True):
        if len(items_es) != len(items_en):
            raise CVFormatError(
                f"Section 'Habilidades', category '{name_es}': {len(items_es)} items in Spanish "
                f"but {len(items_en)} in English"
            )
        categories.append(
            SkillCategory(
                name=Bilingual(es=name_es, en=name_en), items_es=items_es, items_en=items_en
            )
        )
    return tuple(categories)


def _parse_bullets(lines: list[str], context: str) -> list[Bullet]:
    bullets: list[Bullet] = []
    group: str | None = None
    for index, raw in enumerate(lines):
        line = raw.strip()
        if line.startswith(("### ", "#### ")):
            group = line.lstrip("#").strip()
            continue
        match = _BULLET_HEADER.match(line)
        if not match:
            continue
        bullet_id, title, tag_text = match.groups()
        block = []
        for following in lines[index + 1 :]:
            if following.strip().startswith("#") or _BULLET_HEADER.match(following.strip()):
                break
            block.append(following)
        bullets.append(
            Bullet(
                id=bullet_id,
                title=title.strip(),
                tags=tuple(_TAG.findall(tag_text or "")),
                text=_bilingual(block, f"{context}, bullet {bullet_id}"),
                group=group,
                pending=any(_PLACEHOLDER.search(text) for text in block),
            )
        )
    return bullets


def _parse_role(lines: list[str], context: str) -> tuple[Bilingual, str, Bilingual, Bilingual]:
    role = _bilingual(lines, context)
    parts = {}
    for lang, text in (("es", role.es), ("en", role.en)):
        match = _ROLE_LINE.match(text)
        details = match.group(2).split("·") if match else []
        if not match or len(details) != 3:
            raise CVFormatError(
                f"{context}: role line must look like '**Title**, Company · Location · Dates'"
            )
        parts[lang] = (match.group(1).strip(), *(part.strip() for part in details))
    return (
        Bilingual(es=parts["es"][0], en=parts["en"][0]),
        parts["en"][1],
        Bilingual(es=parts["es"][2], en=parts["en"][2]),
        Bilingual(es=parts["es"][3], en=parts["en"][3]),
    )


def _parse_experience(body: list[str]) -> tuple[tuple[Position, ...], list[Bullet]]:
    subsections = _split_sections("\n".join(body), "### ")
    keys = {"cargo actual": "current", "practica": "internship"}
    positions, bullets = [], []
    for prefix, key in keys.items():
        lines = next(
            (lines for title, lines in subsections.items() if normalize_text(title) == prefix),
            None,
        )
        if lines is None:
            if key == "current":
                raise CVFormatError("Missing subsection '### Cargo actual' in 'Experiencia'")
            continue
        context = f"Section 'Experiencia', subsection '{prefix}'"
        first_bullet = next(
            (i for i, line in enumerate(lines) if _BULLET_HEADER.match(line.strip())), len(lines)
        )
        title, company, location, dates = _parse_role(lines[:first_bullet], context)
        own_bullets = _parse_bullets(lines, context)
        bullets.extend(own_bullets)
        positions.append(
            Position(
                key=key,
                title=title,
                company=company,
                location=location,
                dates=dates,
                bullet_ids=tuple(bullet.id for bullet in own_bullets),
            )
        )
    return tuple(positions), bullets


def _parse_education(body: list[str]) -> tuple[tuple[Bilingual, ...], tuple[str, ...]]:
    entries, notes = [], []
    pending: list[str] = []
    for line in body:
        if _BILINGUAL_LINE.match(line):
            pending.append(line)
            if len(pending) == 2:
                entries.append(_bilingual(pending, "Section 'Educación'"))
                pending = []
        elif line.strip().startswith("- "):
            notes.append(_strip_placeholders(line.strip()[2:]))
    if not entries:
        raise CVFormatError("Section 'Educación': missing '- **ES:**' / '- **EN:**' lines")
    return tuple(entries), tuple(note for note in notes if note)


def _bilingual_note(note: str) -> Bilingual | None:
    """'Tecnologías vistas / Technologies: Java, MySQL.' as one line per language, if bilingual."""
    match = _BILINGUAL_NOTE.match(note)
    if not match:
        return None
    es_items, separator, en_items = match.group("items").partition(" / ")
    if not separator:
        en_items = es_items
    return Bilingual(
        es=f"{match.group('es').strip()}: {es_items.strip()}",
        en=f"{match.group('en').strip()}: {en_items.strip()}",
    )


def _code_blocks(body: list[str]) -> dict[str, list[str]]:
    """Code blocks of a section by language label ('**Español**', '**English**', or 'both')."""
    blocks: dict[str, list[str]] = {}
    label = "both"
    current: list[str] | None = None
    for line in body:
        stripped = line.strip()
        if current is None and stripped in ("**Español**", "**English**"):
            label = "es" if stripped == "**Español**" else "en"
        elif stripped.startswith("```"):
            if current is None:
                current = []
            else:
                blocks.setdefault(label, current)
                current = None
        elif current is not None:
            current.append(stripped)
    return blocks


def _header_line(block: list[str]) -> str | None:
    """The city and modality line: the first plain line after the headline placeholder."""
    after_headline = False
    for line in block:
        if not after_headline:
            after_headline = "[" in line
        elif line and "{" not in line and "[" not in line:
            return line
    return None


def _parse_header(body: list[str] | None) -> Bilingual | None:
    """City and modality line of the '## Encabezado' template, per language.

    Each language has a code block with the name, the headline placeholder, this line and the
    contact line; a single block without language labels serves both languages.
    """
    if body is None:
        return None
    blocks = _code_blocks(body)
    lines = {
        lang: _header_line(blocks.get(lang) or blocks.get("both") or []) for lang in ("es", "en")
    }
    if not lines["es"] and not lines["en"]:
        return None
    return Bilingual(es=lines["es"] or lines["en"] or "", en=lines["en"] or lines["es"] or "")


def _parse_certifications(body: list[str] | None) -> tuple[str, ...]:
    if body is None:
        return ()
    items = (
        _strip_placeholders(line.strip()[2:]) for line in body if line.strip().startswith("- ")
    )
    return tuple(item for item in items if item)


def _find_category(name: str, categories: list[SkillCategory]) -> SkillCategory | None:
    """Exact Spanish or English name first, then a Spanish name that starts with ``name``."""
    wanted = normalize_text(name)
    for category in categories:
        if wanted in (normalize_text(category.name.es), normalize_text(category.name.en)):
            return category
    for category in categories:
        if normalize_text(category.name.es).startswith(wanted):
            return category
    return None


def _resolve_category(
    name: str,
    categories: Iterable[SkillCategory],
    variant_id: str,
    aliases: Mapping[str, tuple[str, ...]] = DEFAULT_CATEGORY_ALIASES,
) -> list[SkillCategory]:
    """Inventory categories a name in the variants table stands for."""
    categories = list(categories)
    direct = _find_category(name, categories)
    if direct is not None:
        return [direct]
    resolved = []
    for target in aliases.get(normalize_text(name), ()):
        match = _find_category(target, categories)
        if match is not None:
            resolved.append(match)
    if not resolved:
        raise CVFormatError(
            f"Variant {variant_id}: skill category '{name}' does not exist in 'Habilidades'"
        )
    return resolved


# --- Public API ------------------------------------------------------------------------------


def parse_cv_master(markdown: str) -> CVMaster:
    """Parse the master CV text. Raises CVFormatError naming what is missing or malformed."""
    sections = _split_sections(markdown, "## ")
    for prefix in REQUIRED_SECTIONS:
        _require(sections, prefix)

    headlines = {
        row[0]: Bilingual(es=row[1], en=row[2])
        for row in _table_rows(_require(sections, "Titulares"), "Titulares", 3)
    }
    profiles = _parse_profiles(_require(sections, "Perfiles"))
    skills = _parse_skills(_require(sections, "Habilidades"))
    positions, experience_bullets = _parse_experience(_require(sections, "Experiencia"))
    projects_body = _find_section(sections, "Proyectos")
    projects = tuple(_parse_bullets(projects_body, "Section 'Proyectos'")) if projects_body else ()

    bullets: dict[str, Bullet] = {}
    for bullet in (*experience_bullets, *projects):
        if bullet.id in bullets:
            raise CVFormatError(f"Bullet ID {bullet.id} appears more than once")
        bullets[bullet.id] = bullet

    variants: dict[str, Variant] = {}
    for variant_id, name, use_for, order, bullet_ids, internship_ids in _parse_variants(
        _require(sections, "Variantes")
    ):
        if variant_id not in headlines:
            raise CVFormatError(f"Section 'Titulares': missing headline for variant {variant_id}")
        if variant_id not in profiles:
            raise CVFormatError(f"Section 'Perfiles': missing profile for variant {variant_id}")
        for bullet_id in (*bullet_ids, *internship_ids):
            if bullet_id not in bullets:
                raise CVFormatError(
                    f"Variant {variant_id} references bullet {bullet_id}, which is not defined"
                )
        for category in order:
            _resolve_category(category, skills, variant_id)
        variants[variant_id] = Variant(
            id=variant_id,
            name=name,
            use_for=use_for,
            skill_order=order,
            bullet_ids=bullet_ids,
            internship_bullet_ids=internship_ids,
            headline=headlines[variant_id],
            summary=profiles[variant_id],
        )

    education, education_notes = _parse_education(_require(sections, "Educación"))
    return CVMaster(
        variants=variants,
        positions=positions,
        bullets=bullets,
        projects=projects,
        skills=skills,
        education=education,
        education_notes=education_notes,
        education_details=tuple(
            note for note in map(_bilingual_note, education_notes) if note is not None
        ),
        languages=_bilingual(_require(sections, "Idiomas"), "Section 'Idiomas'"),
        certifications=_parse_certifications(_find_section(sections, "Certificaciones")),
        header_location=_parse_header(_find_section(sections, "Encabezado")),
    )


def load_cv_master(path: Path | None = None) -> CVMaster:
    """Read the master CV from ``path`` or from the ``CV_MASTER_PATH`` setting."""
    if path is None:
        from jobsearch.config import get_settings

        path = get_settings().cv_master_path
    if path is None:
        raise CVFormatError("CV_MASTER_PATH is not set; add it to your .env file")
    return parse_cv_master(Path(path).read_text(encoding="utf-8"))


def summarize(cv: CVMaster) -> str:
    """Short, structure-only summary (IDs and counts) for a quick manual check."""
    lines = [
        f"Variants: {len(cv.variants)} | bullets: {len(cv.bullets)} | "
        f"projects: {len(cv.projects)} | skill categories: {len(cv.skills)}"
    ]
    for variant in cv.variants.values():
        categories = " · ".join(c.name.en for c in cv.skill_categories_for(variant.id))
        lines.append(
            f"  {variant.id} {variant.name}: bullets {', '.join(variant.bullet_ids)}"
            f" | internship {', '.join(variant.internship_bullet_ids) or '-'}"
            f" | skills {categories}"
        )
    for position in cv.positions:
        lines.append(f"  Position {position.key}: {len(position.bullet_ids)} bullets")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        cv = load_cv_master(Path(args[0]) if args else None)
    except (CVFormatError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(summarize(cv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
