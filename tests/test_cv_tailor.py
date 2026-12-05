from pathlib import Path

import pytest

from jobsearch.core.cv_master import Language, parse_cv_master
from jobsearch.core.skills import SkillTaxonomy
from jobsearch.cv.tailor import cv_filename, detect_language, tailor_cv, uses_letter, wants_photo

FIXTURE = Path(__file__).parent / "fixtures" / "cv_master_sample.md"

BACKEND_OFFER_ES = (
    "Buscamos desarrollador backend con experiencia en Python y FastAPI para el equipo de "
    "la empresa. Requisitos: APIs REST, colas FIFO y DLQ, SQL. Deseable Kubernetes."
)
AUTOMATION_OFFER_EN = (
    "We are looking for an automation developer with experience in BotKit and FlowAutomate. "
    "You will work with the team on approvals and reports with pandas."
)


@pytest.fixture(scope="module")
def cv():
    return parse_cv_master(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def taxonomy(cv):
    return SkillTaxonomy.from_cv(cv)


def master_texts(cv) -> set[str]:
    texts = set()
    for bullet in cv.bullets.values():
        texts |= {bullet.text.es, bullet.text.en}
    return texts


def test_detect_language():
    assert detect_language(BACKEND_OFFER_ES) is Language.ES
    assert detect_language(AUTOMATION_OFFER_EN) is Language.EN


def test_photo_depends_on_country():
    assert wants_photo("CL") is True
    assert wants_photo("Chile") is True
    assert wants_photo("US") is False
    assert wants_photo("Estados Unidos") is False
    assert wants_photo("United Kingdom") is False
    assert wants_photo(None) is False  # unknown country: no photo


def test_letter_page_only_for_us_and_canada():
    assert uses_letter("USA") and uses_letter("Canada")
    assert not uses_letter("CL") and not uses_letter(None)


def test_suggests_variant_from_posting(cv, taxonomy):
    assert tailor_cv(cv, taxonomy, BACKEND_OFFER_ES).variant_id == "A"
    assert tailor_cv(cv, taxonomy, AUTOMATION_OFFER_EN).variant_id == "B"


def test_title_terms_decide_the_variant(cv, taxonomy):
    # Same rule as the matcher (JOB-008): the title names a "use for" term of variant E.
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES, title="Full Stack Developer")
    assert tailored.variant_id == "E"
    assert "title names Full Stack" in tailored.variant_reason


def test_given_skills_replace_detection_in_text(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, "Oferta sin detalle.", skills=[taxonomy.lookup("BotKit")])
    assert tailored.matched_keywords == ("BotKit",)
    assert tailored.variant_id == "B"


def test_variant_and_language_can_be_forced(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES, variant_id="e", language="en")
    assert tailored.variant_id == "E"
    assert tailored.language is Language.EN
    assert tailored.headline == "Full Stack Developer · TypeScript · Python"
    assert tailored.variant_reason == "chosen by hand"


def test_bullets_are_copied_from_master_in_variant_order(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES, variant_id="A")
    current, internship = tailored.positions
    assert current.bullets == tuple(cv.bullet(i).text.es for i in ("API-1", "API-2", "WEB-1"))
    assert internship.bullets == (cv.bullet("LOW-0").text.es,)
    assert current.title == "Desarrollador de Software"
    every_text = {b for position in tailored.positions for b in position.bullets}
    assert every_text <= master_texts(cv)  # nothing invented or rewritten


def test_variant_without_internship_bullets_keeps_the_role_line(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES, variant_id="C")
    assert tailored.positions[1].bullets == ()


def test_skills_follow_variant_order_with_posting_skills_first(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES, variant_id="A")
    assert [line.category for line in tailored.skills] == ["Lenguajes", "Nube", "Backend"]
    languages = tailored.skills[0]
    assert languages.items == ("Python", "SQL", "TypeScript")  # same items, posting's first


def test_never_adds_skills_missing_from_master(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES)
    shown = {item for line in tailored.skills for item in line.items}
    assert "Kubernetes" not in shown
    assert "Kubernetes" not in tailored.matched_keywords
    assert {"Python", "FastAPI", "REST APIs"} <= set(tailored.matched_keywords)


def test_pending_projects_are_left_out(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, AUTOMATION_OFFER_EN)
    assert len(tailored.projects) == 1
    assert "demo bot" in tailored.projects[0]
    assert all("demo API" not in project for project in tailored.projects)


def test_placeholders_never_reach_the_cv(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES)
    assert tailored.certifications == ("Certificado Ficticio de Nube · 2030",)
    assert "[" not in tailored.languages


def test_cv_filename():
    assert cv_filename("Alex Ejemplo", "a", "Acme S.A.") == "CV_Alex_Ejemplo_A_Acme_S_A.pdf"
    assert cv_filename(None, "B", None) == "CV_B.pdf"
    assert cv_filename("José Núñez", "C", "../../etc") == "CV_Jose_Nunez_C_Etc.pdf"
