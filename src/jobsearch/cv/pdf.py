"""Render a tailored CV as an ATS-friendly PDF with the master CV's ATS template.

ATS rules: one column, real selectable text in reading order, standard section headings, no
tables, icons, photo, skill bars or text inside images, and nothing in page headers or footers.
Format of the template: US Letter, 2 cm margins, Calibri 11 pt (Carlito, with the same metrics,
where Calibri is missing), name in 18 pt and section headings in 12 pt bold with a grey rule.
The CV must fit on one page: when it does not, pieces are trimmed in the template's order (see
:meth:`jobsearch.cv.tailor.TailoredCV.shorten`); letter size, margins and spacing never shrink.
"""

from __future__ import annotations

import io
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path
from urllib.parse import quote, unquote

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    KeepTogether,
    PageTemplate,
    Paragraph,
)

from jobsearch.core.cv_master import Language
from jobsearch.cv.tailor import SkillLine, TailoredCV

HEADINGS = {
    Language.ES: {
        "summary": "Perfil",
        "experience": "Experiencia",
        "projects": "Proyectos",
        "education": "Educación",
        "certifications": "Certificaciones",
        "skills": "Habilidades",
        "languages": "Idiomas",
    },
    Language.EN: {
        "summary": "Summary",
        "experience": "Experience",
        "projects": "Projects",
        "education": "Education",
        "certifications": "Certifications",
        "skills": "Skills",
        "languages": "Languages",
    },
}

PAGE_SIZE = LETTER
MARGIN = 2 * cm
TEXT = HexColor("#000000")
RULE = HexColor("#808080")
LINK = "#1F4E79"
BODY_SIZE = 11
MAX_SKILL_LINES = 5
SKILL_SEPARATOR = " · "


# --- Fonts -----------------------------------------------------------------------------------

# Font families in order of preference: (family, regular file, bold file).
FONT_CANDIDATES = (
    ("Calibri", "calibri.ttf", "calibrib.ttf"),
    ("Carlito", "Carlito-Regular.ttf", "Carlito-Bold.ttf"),
)


@dataclass(frozen=True)
class FontChoice:
    family: str
    regular: str
    bold: str
    warning: str | None = None


def font_dirs() -> list[Path]:
    """Folders where Calibri or Carlito are usually installed on Windows, Linux and macOS."""
    dirs: list[Path] = []
    for variable, sub in (("WINDIR", "Fonts"), ("LOCALAPPDATA", "Microsoft/Windows/Fonts")):
        if os.environ.get(variable):
            dirs.append(Path(os.environ[variable]) / sub)
    home = Path.home()
    dirs += [
        Path("/usr/share/fonts/truetype/crosextra"),
        Path("/usr/share/fonts/crosextra"),
        Path("/usr/share/fonts/truetype/carlito"),
        Path("/usr/share/fonts/carlito"),
        home / ".local/share/fonts",
        home / ".fonts",
        Path("/Library/Fonts"),
        home / "Library/Fonts",
    ]
    return dirs


def _find_file(folder: Path, name: str) -> Path | None:
    exact = folder / name
    if exact.is_file():
        return exact
    try:
        return next((p for p in folder.iterdir() if p.name.lower() == name.lower()), None)
    except OSError:
        return None


def find_fonts(search_dirs: Iterable[Path] | None = None) -> FontChoice:
    """Register Calibri or Carlito (regular and bold) for ReportLab, or fall back to Helvetica."""
    folders = [Path(folder) for folder in (search_dirs if search_dirs is not None else font_dirs())]
    for family, regular_name, bold_name in FONT_CANDIDATES:
        for folder in folders:
            regular, bold = _find_file(folder, regular_name), _find_file(folder, bold_name)
            if regular is None or bold is None:
                continue
            try:
                pdfmetrics.registerFont(TTFont(family, str(regular)))
                pdfmetrics.registerFont(TTFont(f"{family}-Bold", str(bold)))
            except Exception:  # noqa: BLE001, S112 - a broken font file: try the next one
                continue
            pdfmetrics.registerFontFamily(
                family,
                normal=family,
                bold=f"{family}-Bold",
                italic=family,
                boldItalic=f"{family}-Bold",
            )
            return FontChoice(family, family, f"{family}-Bold")
    return FontChoice(
        "Helvetica",
        "Helvetica",
        "Helvetica-Bold",
        warning="Calibri and Carlito not found; using Helvetica (the layout may differ)",
    )


# --- Contact and markup ----------------------------------------------------------------------


@dataclass(frozen=True)
class Contact:
    full_name: str
    location: str | None = None
    phone: str | None = None
    email: str | None = None
    linkedin: str | None = None
    github: str | None = None


def _link(url: str, shown: str) -> str:
    href = escape(quote(url, safe=":/?#=&%@+~"))
    return f'<a href="{href}" color="{LINK}">{escape(shown)}</a>'


def _web_link(value: str) -> str:
    path = re.sub(r"^https?://(www\.)?", "", value.strip()).rstrip("/")
    # Browsers copy URLs percent-encoded ("ja%C3%B1a"); show them readable ("jaña").
    return _link(f"https://{path}", unquote(path))


def contact_markup(contact: Contact) -> str:
    """Phone, email, LinkedIn and GitHub separated by " · ", with clickable links."""
    parts = []
    if contact.phone:
        parts.append(escape(contact.phone))
    if contact.email:
        parts.append(_link(f"mailto:{contact.email.strip()}", contact.email.strip()))
    parts += [_web_link(value) for value in (contact.linkedin, contact.github) if value]
    return " · ".join(parts)


_BOLD = re.compile(r"\*\*(.+?)\*\*")
_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def markup(text: str) -> str:
    """Master CV Markdown (bold and links) to ReportLab paragraph markup, escaping the rest."""
    links: list[tuple[str, str]] = []

    def keep_link(match: re.Match[str]) -> str:
        links.append((match.group(1), match.group(2)))
        return f"\x00{len(links) - 1}\x00"

    safe = escape(_MD_LINK.sub(keep_link, text), quote=False)
    safe = _BOLD.sub(r"<b>\1</b>", safe)
    for index, (label, url) in enumerate(links):
        shown = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
        safe = safe.replace(f"\x00{index}\x00", f"{escape(label)}: {_link(url, shown)}")
    return safe


# --- Layout ----------------------------------------------------------------------------------


def _styles(font: FontChoice) -> dict[str, ParagraphStyle]:
    body = ParagraphStyle(
        "body",
        fontName=font.regular,
        bulletFontName=font.regular,
        bulletFontSize=BODY_SIZE,
        fontSize=BODY_SIZE,
        leading=13.4,
        textColor=TEXT,
        alignment=TA_LEFT,
        spaceAfter=1,
    )
    return {
        "name": ParagraphStyle("name", parent=body, fontName=font.bold, fontSize=18, leading=21),
        "headline": ParagraphStyle(
            "headline", parent=body, fontName=font.bold, fontSize=12, leading=14.8, spaceAfter=1
        ),
        "contact": ParagraphStyle("contact", parent=body, spaceAfter=0),
        "heading": ParagraphStyle(
            "heading", parent=body, fontName=font.bold, fontSize=12, leading=14.4, spaceBefore=8.5
        ),
        "role": ParagraphStyle(
            "role", parent=body, fontName=font.bold, spaceBefore=5, spaceAfter=0
        ),
        # Right after a section heading, the rule's space is enough (as in the template).
        "first_role": ParagraphStyle(
            "first_role", parent=body, fontName=font.bold, spaceBefore=0, spaceAfter=0
        ),
        "where": ParagraphStyle("where", parent=body, spaceAfter=2),
        "bullet": ParagraphStyle(
            "bullet", parent=body, leftIndent=17, bulletIndent=6, spaceAfter=1.5
        ),
        "body": body,
    }


def _section(title: str, styles: dict[str, ParagraphStyle]) -> list:
    return [
        Paragraph(escape(title.upper()), styles["heading"]),
        HRFlowable(width="100%", thickness=0.75, color=RULE, spaceBefore=0, spaceAfter=3.8),
    ]


def _skill_text(line: SkillLine) -> tuple[str, str]:
    return f"{line.category}:", " " + ", ".join(line.items)


def _width(lines: Sequence[SkillLine], font: FontChoice) -> float:
    width = 0.0
    for index, line in enumerate(lines):
        label, items = _skill_text(line)
        width += pdfmetrics.stringWidth(label, font.bold, BODY_SIZE)
        width += pdfmetrics.stringWidth(items, font.regular, BODY_SIZE)
        if index:
            width += pdfmetrics.stringWidth(SKILL_SEPARATOR, font.regular, BODY_SIZE)
    return width


def skill_entries(
    skills: Sequence[SkillLine], font: FontChoice, width: float, max_lines: int = MAX_SKILL_LINES
) -> list[tuple[SkillLine, ...]]:
    """Skill categories grouped in at most ``max_lines`` lines when they fit.

    Neighbouring categories are joined with " · ", narrowest pair first, and only when the pair
    fits on one line, so the variant's order is kept. May return more lines than ``max_lines``.
    """
    entries: list[tuple[SkillLine, ...]] = [(line,) for line in skills]
    while len(entries) > max_lines:
        pairs = [
            (_width(entries[i] + entries[i + 1], font), i)
            for i in range(len(entries) - 1)
            if _width(entries[i] + entries[i + 1], font) <= width
        ]
        if not pairs:
            break
        _, index = min(pairs)
        entries[index : index + 2] = [entries[index] + entries[index + 1]]
    return entries


def _skill_markup(entry: tuple[SkillLine, ...]) -> str:
    parts = []
    for line in entry:
        label, items = _skill_text(line)
        parts.append(f"<b>{escape(label)}</b>{escape(items)}")
    return SKILL_SEPARATOR.join(parts)


def _education(entry: str) -> str:
    title, separator, rest = entry.partition(" · ")
    return f"<b>{markup(title)}</b>{escape(separator)}{markup(rest)}"


def build_story(cv: TailoredCV, contact: Contact, font: FontChoice | None = None) -> list:
    font = font or find_fonts()
    styles = _styles(font)
    headings = HEADINGS[cv.language]
    width = PAGE_SIZE[0] - 2 * MARGIN

    story: list = [
        Paragraph(escape(contact.full_name), styles["name"]),
        Paragraph(escape(cv.headline), styles["headline"]),
    ]
    location = cv.location or contact.location
    if location:
        story.append(Paragraph(escape(location), styles["contact"]))
    if contact_markup(contact):
        story.append(Paragraph(contact_markup(contact), styles["contact"]))

    story += _section(headings["summary"], styles)
    story.append(Paragraph(markup(cv.summary), styles["body"]))

    story += _section(headings["experience"], styles)
    for index, position in enumerate(cv.positions):
        where = " · ".join(
            part for part in (position.company, position.location, position.dates) if part
        )
        block = [
            Paragraph(escape(position.title), styles["first_role" if index == 0 else "role"]),
            Paragraph(escape(where), styles["where"]),
        ]
        block += [Paragraph(markup(b), styles["bullet"], bulletText="•") for b in position.bullets]
        # Keep the role lines with at least the first bullet.
        story.append(KeepTogether(block[:3]))
        story.extend(block[3:])

    if cv.projects:
        story += _section(headings["projects"], styles)
        story += [Paragraph(markup(project), styles["body"]) for project in cv.projects]

    story += _section(headings["education"], styles)
    story += [Paragraph(_education(entry), styles["body"]) for entry in cv.education]
    story += [Paragraph(markup(note), styles["body"]) for note in cv.education_notes]

    if cv.certifications:
        story += _section(headings["certifications"], styles)
        story += [Paragraph(markup(item), styles["body"]) for item in cv.certifications]

    if cv.skills:
        story += _section(headings["skills"], styles)
        entries = skill_entries(cv.skills, font, width)
        story += [Paragraph(_skill_markup(entry), styles["body"]) for entry in entries]

    story += _section(headings["languages"], styles)
    story.append(Paragraph(markup(cv.languages), styles["body"]))
    return story


def _build(cv: TailoredCV, contact: Contact, font: FontChoice, target) -> int:
    pages = 0

    def count_page(canvas, _doc) -> None:
        nonlocal pages
        pages = canvas.getPageNumber()

    frame = Frame(
        MARGIN,
        MARGIN,
        PAGE_SIZE[0] - 2 * MARGIN,
        PAGE_SIZE[1] - 2 * MARGIN,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id="body",
    )
    document = BaseDocTemplate(
        target,
        pagesize=PAGE_SIZE,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=MARGIN,
        bottomMargin=MARGIN,
        pageTemplates=[PageTemplate(id="cv", frames=[frame], onPage=count_page)],
        title=f"{contact.full_name} - {cv.headline}",
        author=contact.full_name,
        subject=cv.headline,
        creator="jobsearch",
        lang=cv.language.value,
    )
    document.build(build_story(cv, contact, font))
    return pages


@dataclass(frozen=True)
class RenderResult:
    pages: int
    font: FontChoice
    trimmed: tuple[str, ...]  # what was left out to fit, in order
    cv: TailoredCV  # the CV as rendered


def _fit_skills(cv: TailoredCV, font: FontChoice, trimmed: list[str]) -> TailoredCV:
    """Drop optional, then unwanted, skill categories while they need more than 5 lines."""
    width = PAGE_SIZE[0] - 2 * MARGIN
    while len(skill_entries(cv.skills, font, width)) > MAX_SKILL_LINES:
        result = cv.drop_optional_skills() or cv.drop_unwanted_skills()
        if result is None:
            break
        cv, what = result
        trimmed.append(what)
    return cv


def render_pdf(
    cv: TailoredCV,
    contact: Contact,
    output: Path,
    *,
    font: FontChoice | None = None,
    one_page: bool = True,
) -> RenderResult:
    """Write the PDF, trimming pieces until it fits on one page (unless ``one_page`` is off)."""
    font = font or find_fonts()
    trimmed: list[str] = []
    cv = _fit_skills(cv, font, trimmed)
    pages = _build(cv, contact, font, io.BytesIO())
    while one_page and pages > 1:
        result = cv.shorten()
        if result is None:
            break  # nothing left to trim; the caller sees pages > 1
        cv, what = result
        trimmed.append(what)
        pages = _build(cv, contact, font, io.BytesIO())
    output.parent.mkdir(parents=True, exist_ok=True)
    pages = _build(cv, contact, font, str(output))
    return RenderResult(pages=pages, font=font, trimmed=tuple(trimmed), cv=cv)
