from pathlib import Path

import pytest

from jobsearch.core.cv_master import Bilingual, Bullet, Language, parse_cv_master
from jobsearch.core.skills import SkillTaxonomy
from jobsearch.cv.tailor import (
    asks_for_client_work,
    cv_filename,
    detect_language,
    short_name,
    tailor_cv,
)

FIXTURE = Path(__file__).parent / "fixtures" / "cv_master_sample.md"

BACKEND_OFFER_ES = (
    "Buscamos desarrollador backend con experiencia en Python y FastAPI para el equipo de "
    "la empresa. Requisitos: APIs REST, colas FIFO y DLQ, SQL. Deseable Kubernetes."
)
AUTOMATION_OFFER_EN = (
    "We are looking for an automation developer with experience in BotKit and FlowAutomate. "
    "You will work with the team on approvals and reports with pandas."
)
CLIENT_OFFER_EN = (
    "We are looking for an automation developer with BotKit. Client facing role: you will "
    "work with the team and our customers."
)


@pytest.fixture(scope="module")
def cv():
    return parse_cv_master(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def taxonomy(cv):
    return SkillTaxonomy.from_cv(cv)


def master_texts(cv) -> set[str]:
    texts = set()
    for bullet in (*cv.bullets.values(), *cv.projects):
        texts |= {bullet.text.es, bullet.text.en}
    return texts


def test_detect_language():
    assert detect_language(BACKEND_OFFER_ES) is Language.ES
    assert detect_language(AUTOMATION_OFFER_EN) is Language.EN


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
    ids = ("API-1", "API-2", "WEB-1", "CLI-1")
    assert current.key == "current" and current.bullet_ids == ids
    assert current.bullets == tuple(cv.bullet(i).text.es for i in ids)
    assert internship.bullets == (cv.bullet("LOW-0").text.es,)
    assert tailored.bullet_ids == (*ids, "LOW-0")
    assert current.title == "Desarrollador de Software"
    every_text = {b for position in tailored.positions for b in position.bullets}
    assert every_text <= master_texts(cv)  # nothing invented or rewritten


def test_variant_without_internship_bullets_keeps_the_role_line(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES, variant_id="C")
    assert tailored.positions[1].bullets == ()
    assert tailored.internship_summary is None  # nothing to shorten there


# CA-03: skills


def test_short_names_drop_the_inventory_detail_but_keep_an_acronym():
    assert short_name("Lambda (imágenes de contenedor)") == "Lambda"
    assert short_name("API Gateway (HTTP API)") == "API Gateway"
    assert short_name("Model Context Protocol (MCP, SDK de Python)") == (
        "Model Context Protocol (MCP)"
    )
    assert short_name("ONNX Runtime (GPU)") == "ONNX Runtime"
    assert short_name("SQS FIFO y DLQ") == "SQS FIFO y DLQ"


def test_skills_follow_variant_order_with_posting_skills_first(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES, variant_id="A")
    assert [line.category for line in tailored.skills] == ["Lenguajes", "Nube", "Backend"]
    languages, cloud, _ = tailored.skills
    assert languages.items == ("Python", "SQL", "TypeScript")  # same items, posting's first
    assert cloud.items == ("Colas FIFO y DLQ", "Funciones", "Pipelines")  # short names
    assert languages.wanted and not languages.optional


def test_category_is_wanted_only_when_the_posting_asks_for_it(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, "Buscamos Python para el equipo.", variant_id="E")
    wanted = {line.category: line.wanted for line in tailored.skills}
    assert wanted == {"Lenguajes": True, "Frontend": False, "Backend": False, "Nube": False}


def test_never_adds_skills_missing_from_master(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES)
    shown = {item for line in tailored.skills for item in line.items}
    assert "Kubernetes" not in shown
    assert "Kubernetes" not in tailored.matched_keywords
    assert {"Python", "FastAPI", "REST APIs"} <= set(tailored.matched_keywords)


def test_consulting_line_only_when_the_posting_asks_for_client_work(cv, taxonomy):
    plain = tailor_cv(cv, taxonomy, AUTOMATION_OFFER_EN)
    assert "Consulting" not in [line.category for line in plain.skills]

    client = tailor_cv(cv, taxonomy, CLIENT_OFFER_EN)
    last = client.skills[-1]
    assert last.category == "Consulting" and last.optional
    assert last.items == ("requirements gathering", "client meetings")

    gathering = tailor_cv(cv, taxonomy, "Buscamos levantamiento de requerimientos y Python.")
    assert gathering.skills[-1].category == "Consultoría"


def test_client_work_phrases():
    assert asks_for_client_work("Experiencia en levantamiento de requerimientos")
    assert asks_for_client_work("Trato con clientes y reuniones")
    assert asks_for_client_work("Client-facing consultant")
    assert not asks_for_client_work("Backend developer with Python")


# CA-04: projects


def test_own_published_projects_go_before_the_fixed_one(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, AUTOMATION_OFFER_EN)
    # PROJ-03 mentions pandas, which the posting asks for; PROJ-01 is pending (D-07).
    assert tailored.projects == tuple(
        cv.bullet(project_id).text.en for project_id in ("PROJ-03", "PROJ-02", "PROY-DEMO")
    )
    assert all("demo API" not in project for project in tailored.projects)


def test_at_most_two_own_projects_and_the_fixed_one_always(cv, taxonomy):
    extra = Bullet(
        id="PROJ-04",
        title="demo-web",
        tags=("web",),
        text=Bilingual(es="Web ficticia con Vue.", en="Fictitious Vue site."),
        group="Proyectos propios",
    )
    bigger = cv.model_copy(update={"projects": (*cv.projects, extra)})
    tailored = tailor_cv(bigger, taxonomy, "Buscamos Vue y pandas para el equipo.", variant_id="E")
    assert len(tailored.projects) == 3
    assert tailored.projects[-1] == cv.projects[0].text.es  # fixed project, last
    assert "Web ficticia con Vue." in tailored.projects[:2]


# Header, education and placeholders


def test_location_and_education_notes_in_the_cv_language(cv, taxonomy):
    spanish = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES)
    assert spanish.location == "Ciudad Ficticia, País Uno · Híbrido o remoto"
    assert spanish.education_notes == ("Tecnologías vistas en la carrera: Java, MySQL.",)
    english = tailor_cv(cv, taxonomy, AUTOMATION_OFFER_EN)
    assert english.location.startswith("Ciudad Ficticia, Country One")
    assert english.education_notes == ("Technologies from the degree: Java, MySQL.",)


def test_placeholders_never_reach_the_cv(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, BACKEND_OFFER_ES)
    assert tailored.certifications == ("Certificado Ficticio de Nube · 2030",)
    assert "[" not in tailored.languages


# CA-05: trimming order


def test_shorten_follows_the_template_order(cv, taxonomy):
    offer = "Client facing automation developer with BotKit, Python and FIFO queues & DLQ."
    tailored = tailor_cv(cv, taxonomy, offer, variant_id="B", language="en")
    assert [line.category for line in tailored.skills] == [
        "Automation",
        "Languages",
        "Cloud",
        "Consulting",
    ]
    steps = []
    while (result := tailored.shorten()) is not None:
        tailored, what = result
        steps.append(what)
    assert steps == [
        "skill line Consulting",  # optional line first
        "internship to LOW-0",  # internship down to its one-line bullet
        "bullet API-1",  # BOT-1 backs BotKit; API-1 backs nothing the posting asks for
    ]
    assert tailored.positions[0].bullet_ids == ("BOT-1",)
    assert tailored.positions[1].bullets == (cv.bullet("LOW-0").text.en,)


def test_shorten_drops_unwanted_categories_from_the_end_and_keeps_client_bullet(cv, taxonomy):
    tailored = tailor_cv(cv, taxonomy, "Buscamos Python para el equipo.", variant_id="A")
    steps = []
    while (result := tailored.shorten()) is not None:
        tailored, what = result
        steps.append(what)
    assert steps[:2] == ["skill line Backend", "skill line Nube"]
    assert [line.category for line in tailored.skills] == ["Lenguajes"]
    # Equal fit (no posting skill in any bullet): the last technical one goes first.
    assert steps[2:] == ["bullet WEB-1", "bullet API-2"]
    assert tailored.positions[0].bullet_ids == ("API-1", "CLI-1")  # CLI-1 stays


def test_cv_filename():
    assert cv_filename("Alex Ejemplo", "a", "Acme S.A.") == "CV_Alex_Ejemplo_A_Acme_S_A.pdf"
    assert cv_filename(None, "B", None) == "CV_B.pdf"
    assert cv_filename("José Núñez", "C", "../../etc") == "CV_Jose_Nunez_C_Etc.pdf"
