import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import reportlab
from pypdf import PdfReader

from jobsearch.core.cv_master import parse_cv_master
from jobsearch.core.models import JobPosting
from jobsearch.core.skills import SkillTaxonomy
from jobsearch.cv.__main__ import main
from jobsearch.cv.pdf import (
    PAGE_SIZE,
    Contact,
    FontChoice,
    contact_markup,
    find_fonts,
    markup,
    render_pdf,
    skill_entries,
)
from jobsearch.cv.tailor import SkillLine, tailor_cv
from jobsearch.db import PostingRepository, connect

FIXTURE = Path(__file__).parent / "fixtures" / "cv_master_sample.md"
OFFER = "Buscamos desarrollador backend con Python y FastAPI para el equipo de la empresa."
CONTACT = Contact(
    full_name="Alex Ejemplo",
    phone="+00 0 0000 0000",
    email="alex@example.com",
    linkedin="linkedin.com/in/alex-ejemplo",
    github="https://github.com/alex-ejemplo",
)
HELVETICA = FontChoice("Helvetica", "Helvetica", "Helvetica-Bold")
VERA = Path(reportlab.__file__).parent / "fonts"


@pytest.fixture(scope="module")
def tailored():
    cv = parse_cv_master(FIXTURE.read_text(encoding="utf-8"))
    return tailor_cv(cv, SkillTaxonomy.from_cv(cv), OFFER)


def pdf_text(path: Path) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(path).pages)


def link_targets(path: Path) -> list[str]:
    page = PdfReader(path).pages[0]
    return [
        annotation.get_object()["/A"]["/URI"]
        for annotation in page.get("/Annots", [])
        if "/A" in annotation.get_object()
    ]


def test_markup_converts_bold_and_links_and_escapes_html():
    text = "**Bot:** a < b & [GitHub](https://example.com/x)"
    assert markup(text) == (
        "<b>Bot:</b> a &lt; b &amp; GitHub: "
        '<a href="https://example.com/x" color="#1F4E79">example.com/x</a>'
    )


def test_contact_line_has_clickable_links():
    line = contact_markup(CONTACT)
    assert line.startswith("+00 0 0000 0000 · ")
    assert '<a href="mailto:alex@example.com" color="#1F4E79">alex@example.com</a>' in line
    assert 'href="https://linkedin.com/in/alex-ejemplo"' in line
    assert ">github.com/alex-ejemplo</a>" in line  # shown without the scheme


def test_percent_encoded_links_are_shown_readable():
    line = contact_markup(Contact("Ana", linkedin="https://www.linkedin.com/in/ana-pe%C3%B1a/"))
    assert 'href="https://linkedin.com/in/ana-pe%C3%B1a"' in line  # link still valid
    assert ">linkedin.com/in/ana-peña</a>" in line


# CA-02: section order and format


def test_pdf_follows_the_ats_template(tmp_path, tailored):
    output = tmp_path / "cv.pdf"
    result = render_pdf(tailored, CONTACT, output, font=HELVETICA)
    assert result.pages == 1
    text = pdf_text(output)
    headings = ["PERFIL", "EXPERIENCIA", "PROYECTOS", "EDUCACIÓN", "HABILIDADES", "IDIOMAS"]
    positions = [text.index(heading) for heading in headings]
    assert positions == sorted(positions)
    assert "CERTIFICACIONES" in text  # the fixture has one, after education
    assert text.index("EDUCACIÓN") < text.index("CERTIFICACIONES") < text.index("HABILIDADES")
    assert "Alex Ejemplo\n" in text  # name as written, not upper-cased
    assert "Ciudad Ficticia, País Uno · Híbrido o remoto" in text  # from the master CV header
    assert "Desarrollador de Software\nEmpresa Ficticia · País Uno · ene 2030 – presente" in text
    assert "Tecnologías vistas en la carrera: Java, MySQL." in text
    assert "Servicio de pedidos:" in text
    page = PdfReader(output).pages[0]
    assert not page.images  # never a photo
    assert (round(float(page.mediabox.width)), round(float(page.mediabox.height))) == (612, 792)
    assert link_targets(output)[:3] == [
        "mailto:alex@example.com",
        "https://linkedin.com/in/alex-ejemplo",
        "https://github.com/alex-ejemplo",
    ]
    assert PdfReader(output).metadata.author == "Alex Ejemplo"


def test_location_falls_back_to_contact(tmp_path, tailored):
    output = tmp_path / "cv.pdf"
    contact = replace(CONTACT, location="Otra Ciudad · Remoto")
    render_pdf(replace(tailored, location=None), contact, output, font=HELVETICA)
    assert "Otra Ciudad · Remoto" in pdf_text(output)


# CA-03: at most five skill lines


def _line(category: str, count: int, wanted: bool = True) -> SkillLine:
    items = tuple(f"{category}-item-{i}" for i in range(count))
    return SkillLine(category, items, wanted=wanted)


def test_short_neighbouring_categories_share_a_line():
    skills = [_line(name, 2) for name in ("A", "B", "C", "D", "E", "F", "G")]
    entries = skill_entries(skills, HELVETICA, 480)
    assert len(entries) == 5
    assert [line.category for entry in entries for line in entry] == list("ABCDEFG")


def test_categories_that_do_not_fit_together_stay_apart():
    skills = [_line(name, 6) for name in ("A", "B", "C", "D", "E", "F")]
    assert len(skill_entries(skills, HELVETICA, 480)) == 6


def test_unwanted_categories_go_when_skills_need_more_than_five_lines(tmp_path, tailored):
    skills = (
        *(_line(name, 6) for name in ("A", "B", "C", "D")),
        _line("E", 6, wanted=False),
        _line("F", 6),
    )
    cv = replace(tailored, skills=skills)
    result = render_pdf(cv, CONTACT, tmp_path / "s.pdf", font=HELVETICA)
    assert result.trimmed == ("skill line E",)
    assert [line.category for line in result.cv.skills] == ["A", "B", "C", "D", "F"]


# CA-05: one page


def test_long_cv_is_trimmed_to_one_page(tmp_path, tailored):
    current, internship = tailored.positions
    long_text = "Texto ficticio largo para llenar la página con contenido de prueba. " * 3
    ids = tuple(f"FAKE-{i}" for i in range(14))
    long = replace(
        tailored,
        positions=(
            replace(current, bullets=(long_text,) * 14, bullet_ids=ids),
            internship,
        ),
    )
    full = render_pdf(long, CONTACT, tmp_path / "full.pdf", font=HELVETICA, one_page=False)
    assert full.pages == 2
    result = render_pdf(long, CONTACT, tmp_path / "cv.pdf", font=HELVETICA)
    assert result.pages == 1
    # The internship already is one line, so: the category the posting does not ask for,
    # then the last bullets (same fit).
    assert result.trimmed[0] == "skill line Nube"
    bullets = result.trimmed[1:]
    assert bullets and bullets[0] == "bullet FAKE-13"
    assert all(step.startswith("bullet FAKE-") for step in bullets)
    assert len(PdfReader(tmp_path / "cv.pdf").pages) == 1
    assert len(result.cv.positions[0].bullets) == 14 - len(bullets)


# CA-06: fonts


def test_calibri_or_carlito_is_used_when_installed(tmp_path, tailored):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    # Vera stands in for the real files; only the file names matter for the search.
    shutil.copy(VERA / "Vera.ttf", fonts / "Carlito-Regular.ttf")
    shutil.copy(VERA / "VeraBd.ttf", fonts / "Carlito-Bold.ttf")
    font = find_fonts([tmp_path / "missing", fonts])
    assert (font.family, font.bold, font.warning) == ("Carlito", "Carlito-Bold", None)

    output = tmp_path / "cv.pdf"
    render_pdf(tailored, CONTACT, output, font=font)
    used: set[str] = set()

    def visit(text, _cm, _tm, font_dict, _size):
        if text.strip() and font_dict:
            used.add(str(font_dict["/BaseFont"]).split("+")[-1])

    PdfReader(output).pages[0].extract_text(visitor_text=visit)
    # All visible text, bullets included, uses the embedded font (Vera's own name here).
    assert used == {"BitstreamVeraSans-Roman", "BitstreamVeraSans-Bold"}


def test_helvetica_with_a_warning_when_no_font_is_found(tmp_path):
    font = find_fonts([tmp_path])
    assert font.family == "Helvetica"
    assert "Helvetica" in font.warning


def test_page_is_letter():
    assert PAGE_SIZE == (612, 792)


# CLI


def test_cli_writes_pdf_outside_repo(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # no real .env or config.yaml
    posting = tmp_path / "posting.txt"
    posting.write_text(OFFER, encoding="utf-8")
    monkeypatch.setenv("CV_FULL_NAME", "Alex Ejemplo")
    out = tmp_path / "out"
    code = main([str(posting), "--cv", str(FIXTURE), "--company", "Acme", "--out", str(out)])
    assert code == 0
    assert (out / "CV_Alex_Ejemplo_A_Acme.pdf").is_file()
    printed = capsys.readouterr().out
    assert "Variant: A" in printed
    assert "| font: " in printed
    assert "Trimmed to fit one page: nothing" in printed
    assert "Pages: 1" in printed


def test_cli_builds_cv_from_stored_posting(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "jobs.db"
    conn = connect(db_path)
    posting_id = (
        PostingRepository(conn)
        .save(
            JobPosting(
                source="getonboard",
                url="https://jobs.example.com/fs",
                title="Full Stack Developer",
                company="Acme SpA",
                description="Buscamos desarrollador con TypeScript y Vue para el equipo.",
                skills=["TypeScript", "Vue"],
            )
        )
        .posting_id
    )
    conn.close()
    monkeypatch.setenv("DB_PATH", str(db_path))
    monkeypatch.setenv("CV_FULL_NAME", "Alex Ejemplo")
    out = tmp_path / "out"
    code = main(["--posting-id", str(posting_id), "--cv", str(FIXTURE), "--out", str(out)])
    assert code == 0
    assert (out / "CV_Alex_Ejemplo_E_Acme_Spa.pdf").is_file()  # company from the posting
    assert "Variant: E" in capsys.readouterr().out


def test_cli_reports_unknown_posting_id(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    connect(tmp_path / "jobs.db").close()
    monkeypatch.setenv("DB_PATH", str(tmp_path / "jobs.db"))
    assert main(["--posting-id", "99", "--cv", str(FIXTURE)]) == 1
    assert "no stored posting with id 99" in capsys.readouterr().err


def test_cli_needs_a_file_or_a_posting_id(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        main(["--cv", str(FIXTURE)])
    assert exit_info.value.code == 2
    assert "--posting-id" in capsys.readouterr().err


def test_cli_reports_missing_master_cv(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    posting = tmp_path / "posting.txt"
    posting.write_text(OFFER, encoding="utf-8")
    assert main([str(posting), "--cv", str(tmp_path / "missing.md")]) == 1
    assert "Error" in capsys.readouterr().err
