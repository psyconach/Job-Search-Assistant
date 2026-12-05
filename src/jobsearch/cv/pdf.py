"""Render a tailored CV as an ATS-friendly PDF.

ATS rules: one column, real selectable text in reading order, standard section headings, no
tables, icons, skill bars or text inside images. The optional photo is a separate image next to
the header; the text flows beside it and stays plain text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (
    HRFlowable,
    Image,
    ImageAndFlowables,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
)

from jobsearch.core.cv_master import Language
from jobsearch.cv.tailor import TailoredCV

HEADINGS = {
    Language.ES: {
        "summary": "Perfil",
        "skills": "Habilidades",
        "experience": "Experiencia",
        "projects": "Proyectos",
        "education": "Educación",
        "certifications": "Certificaciones",
        "languages": "Idiomas",
    },
    Language.EN: {
        "summary": "Summary",
        "skills": "Skills",
        "experience": "Experience",
        "projects": "Projects",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
    },
}

ACCENT = HexColor("#1F3A5F")
TEXT = HexColor("#222222")
BASE_FONT, BOLD_FONT = "Helvetica", "Helvetica-Bold"
PHOTO_SIZE = 2.6 * cm


@dataclass(frozen=True)
class Contact:
    full_name: str
    location: str | None = None
    phone: str | None = None
    email: str | None = None
    linkedin: str | None = None
    github: str | None = None

    def line(self) -> str:
        parts = (self.phone, self.email, self.linkedin, self.github)
        return " · ".join(part for part in parts if part)


def _styles() -> dict[str, ParagraphStyle]:
    body = ParagraphStyle(
        "body", fontName=BASE_FONT, fontSize=9.5, leading=12.2, textColor=TEXT, alignment=TA_LEFT
    )
    return {
        "name": ParagraphStyle(
            "name", parent=body, fontName=BOLD_FONT, fontSize=17, leading=20, textColor=ACCENT
        ),
        "headline": ParagraphStyle("headline", parent=body, fontName=BOLD_FONT, fontSize=10.5),
        "contact": ParagraphStyle("contact", parent=body, fontSize=9),
        "heading": ParagraphStyle(
            "heading",
            parent=body,
            fontName=BOLD_FONT,
            fontSize=10.5,
            textColor=ACCENT,
            spaceBefore=7,
            spaceAfter=1,
        ),
        "role": ParagraphStyle("role", parent=body, spaceBefore=3, spaceAfter=1),
        "bullet": ParagraphStyle(
            "bullet", parent=body, leftIndent=11, bulletIndent=2, spaceAfter=1.5
        ),
        "body": body,
    }


_BOLD = re.compile(r"\*\*(.+?)\*\*")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def markup(text: str) -> str:
    """Master CV Markdown (bold and links) to ReportLab paragraph markup, escaping the rest."""
    links: list[tuple[str, str]] = []

    def keep_link(match: re.Match[str]) -> str:
        links.append((match.group(1), match.group(2)))
        return f"\x00{len(links) - 1}\x00"

    safe = escape(_LINK.sub(keep_link, text), quote=False)
    safe = _BOLD.sub(r"<b>\1</b>", safe)
    for index, (label, url) in enumerate(links):
        shown = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
        anchor = f'{escape(label)}: <a href="{escape(url)}">{escape(shown)}</a>'
        safe = safe.replace(f"\x00{index}\x00", anchor)
    return safe


def _section(title: str, styles: dict[str, ParagraphStyle]) -> list:
    return [
        Paragraph(escape(title.upper()), styles["heading"]),
        HRFlowable(width="100%", thickness=0.6, color=ACCENT, spaceBefore=0, spaceAfter=3),
    ]


def build_story(cv: TailoredCV, contact: Contact, photo_path: Path | None = None) -> list:
    styles = _styles()
    headings = HEADINGS[cv.language]

    header = [
        Paragraph(escape(contact.full_name.upper()), styles["name"]),
        Paragraph(escape(cv.headline), styles["headline"]),
    ]
    if contact.location:
        header.append(Paragraph(escape(contact.location), styles["contact"]))
    if contact.line():
        header.append(Paragraph(escape(contact.line()), styles["contact"]))

    story: list = []
    if cv.photo and photo_path and photo_path.is_file():
        image = Image(str(photo_path), width=PHOTO_SIZE, height=PHOTO_SIZE, kind="proportional")
        story.append(ImageAndFlowables(image, header, imageSide="right", imageLeftPadding=8))
    else:
        story.extend(header)

    story += _section(headings["summary"], styles)
    story.append(Paragraph(markup(cv.summary), styles["body"]))

    story += _section(headings["skills"], styles)
    for line in cv.skills:
        text = f"<b>{escape(line.category)}:</b> {escape(', '.join(line.items))}"
        story.append(Paragraph(text, styles["bullet"], bulletText="•"))

    story += _section(headings["experience"], styles)
    for position in cv.positions:
        role = (
            f"<b>{escape(position.title)}</b> · {escape(position.company)} · "
            f"{escape(position.location)} · {escape(position.dates)}"
        )
        block = [Paragraph(role, styles["role"])]
        block += [Paragraph(markup(b), styles["bullet"], bulletText="•") for b in position.bullets]
        # Keep a role line with at least its first bullet.
        story.append(KeepTogether(block[:2]))
        story.extend(block[2:])

    if cv.projects:
        story += _section(headings["projects"], styles)
        story += [Paragraph(markup(p), styles["bullet"], bulletText="•") for p in cv.projects]

    story += _section(headings["education"], styles)
    story += [Paragraph(markup(entry), styles["body"]) for entry in cv.education]

    if cv.certifications:
        story += _section(headings["certifications"], styles)
        story += [Paragraph(markup(c), styles["bullet"], bulletText="•") for c in cv.certifications]

    story += _section(headings["languages"], styles)
    story.append(Paragraph(markup(cv.languages), styles["body"]))
    story.append(Spacer(1, 2))
    return story


def render_pdf(
    cv: TailoredCV,
    contact: Contact,
    output: Path,
    *,
    photo_path: Path | None = None,
) -> int:
    """Write the PDF and return its page count."""
    output.parent.mkdir(parents=True, exist_ok=True)
    pages = 0

    def count_page(canvas, _doc) -> None:
        nonlocal pages
        pages = canvas.getPageNumber()

    document = SimpleDocTemplate(
        str(output),
        pagesize=LETTER if cv.letter else A4,
        leftMargin=1.6 * cm,
        rightMargin=1.6 * cm,
        topMargin=1.3 * cm,
        bottomMargin=1.3 * cm,
        title=f"{contact.full_name} - {cv.headline}",
        author=contact.full_name,
        subject=cv.headline,
        creator="jobsearch",
        lang=cv.language.value,
    )
    document.build(
        build_story(cv, contact, photo_path), onFirstPage=count_page, onLaterPages=count_page
    )
    return pages
