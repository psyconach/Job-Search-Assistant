from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image as PILImage
from pypdf import PdfReader

from jobsearch.core.cv_master import parse_cv_master
from jobsearch.core.models import JobPosting
from jobsearch.core.skills import SkillTaxonomy
from jobsearch.cv.__main__ import main
from jobsearch.cv.pdf import Contact, markup, render_pdf
from jobsearch.cv.tailor import tailor_cv
from jobsearch.db import PostingRepository, connect

FIXTURE = Path(__file__).parent / "fixtures" / "cv_master_sample.md"
OFFER = "Buscamos desarrollador backend con Python y FastAPI para el equipo de la empresa."
CONTACT = Contact(full_name="Alex Ejemplo", location="Ciudad Ficticia", email="alex@example.com")


@pytest.fixture(scope="module")
def tailored():
    cv = parse_cv_master(FIXTURE.read_text(encoding="utf-8"))
    return tailor_cv(cv, SkillTaxonomy.from_cv(cv), OFFER, country="CL")


def pdf_text(path: Path) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(path).pages)


def test_markup_converts_bold_and_links_and_escapes_html():
    text = "**Bot:** a < b & [GitHub](https://example.com/x)"
    assert markup(text) == (
        '<b>Bot:</b> a &lt; b &amp; GitHub: <a href="https://example.com/x">example.com/x</a>'
    )


def test_pdf_has_selectable_text_with_standard_headings(tmp_path, tailored):
    output = tmp_path / "cv.pdf"
    pages = render_pdf(tailored, CONTACT, output)
    assert pages == 1
    text = pdf_text(output)
    for heading in ("PERFIL", "HABILIDADES", "EXPERIENCIA", "EDUCACIÓN", "IDIOMAS"):
        assert heading in text
    assert "Servicio de pedidos:" in text
    assert "alex@example.com" in text
    reader = PdfReader(output)
    assert reader.metadata.author == "Alex Ejemplo"
    assert not reader.pages[0].images  # no photo when none is configured


def test_photo_is_added_only_when_allowed(tmp_path, tailored):
    photo = tmp_path / "photo.png"
    PILImage.new("RGB", (60, 60), (180, 180, 180)).save(photo)
    with_photo = tmp_path / "with.pdf"
    render_pdf(tailored, CONTACT, with_photo, photo_path=photo)
    assert len(PdfReader(with_photo).pages[0].images) == 1

    no_photo = tmp_path / "us.pdf"
    us = replace(tailored, photo=False, letter=True)
    render_pdf(us, CONTACT, no_photo, photo_path=photo)
    page = PdfReader(no_photo).pages[0]
    assert not page.images
    assert round(float(page.mediabox.width)) == 612  # US Letter


def test_cli_writes_pdf_outside_repo(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # no real .env or config.yaml
    posting = tmp_path / "posting.txt"
    posting.write_text(OFFER, encoding="utf-8")
    monkeypatch.setenv("CV_FULL_NAME", "Alex Ejemplo")
    out = tmp_path / "out"
    code = main([str(posting), "--cv", str(FIXTURE), "--company", "Acme", "--out", str(out)])
    assert code == 0
    assert (out / "CV_Alex_Ejemplo_A_Acme.pdf").is_file()
    assert "Variant: A" in capsys.readouterr().out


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
