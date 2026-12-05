from pathlib import Path

import pytest

from jobsearch.core.cv_master import CVFormatError, load_cv_master, main, parse_cv_master
from jobsearch.core.skills import SkillTaxonomy, load_synonyms

FIXTURE = Path(__file__).parent / "fixtures" / "cv_master_sample.md"


@pytest.fixture(scope="module")
def sample_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def cv(sample_text):
    return parse_cv_master(sample_text)


# CA-01: the five variants with their bullets in order


def test_reads_five_variants_with_bullets_in_order(cv):
    assert list(cv.variants) == ["A", "B", "C", "D", "E"]
    assert cv.variant("A").bullet_ids == ("API-1", "API-2", "WEB-1", "CLI-1")
    assert cv.variant("b").bullet_ids == ("BOT-1", "API-1")
    assert cv.variant("B").internship_bullet_ids == ("LOW-2", "LOW-1")
    assert cv.variant("C").internship_bullet_ids == ()


def test_variant_has_headline_and_summary_in_both_languages(cv):
    variant = cv.variant("E")
    assert variant.name == "Full Stack"
    assert variant.headline.get("en") == "Full Stack Developer · TypeScript · Python"
    assert variant.summary.get("es") == "Perfil full stack ficticio."


def test_skill_order_follows_variant_and_resolves_aliases(cv):
    names = [category.name.en for category in cv.skill_categories_for("C")]
    assert names == ["Data", "Languages", "Cloud"]  # "(Python primero)" is dropped
    names = [category.name.en for category in cv.skill_categories_for("D")]
    assert names[0] == "Low-code"  # "Power Platform" is an alias of the Low-code category


def test_unknown_variant_lists_known_ones(cv):
    with pytest.raises(KeyError, match="A, B, C, D, E"):
        cv.variant("Z")


def test_positions_and_role_lines(cv):
    current = cv.position("current")
    assert current.title.en == "Software Developer"
    assert current.company == "Empresa Ficticia"
    assert current.dates.es == "ene 2030 – presente"
    assert current.bullet_ids == ("API-1", "API-2", "BOT-1", "DAT-1", "WEB-1", "CLI-1")
    assert cv.position("internship").title.es == "Práctica en Desarrollo"


# CA-02: every bullet has ID, tags and Spanish and English text


def test_every_bullet_has_id_tags_and_both_texts(cv):
    assert len(cv.bullets) == 13
    for bullet in cv.bullets.values():
        assert bullet.id and bullet.tags
        assert bullet.text.es and bullet.text.en


def test_bullet_fields(cv):
    bullet = cv.bullet("API-2")
    assert bullet.title == "Confiabilidad"
    assert bullet.tags == ("backend", "cloud")
    assert bullet.group == "Servicio de pedidos"
    assert bullet.text.en == "FIFO queues with DLQ for fictitious retries."


def test_blank_line_between_bullet_header_and_text_is_accepted(cv):
    assert cv.bullet("BOT-1").text.en.startswith("**Invoice bot:**")


def test_placeholders_are_dropped_and_flagged(cv):
    fixed, unpublished, published, _ = cv.projects
    assert fixed.pending is False
    assert unpublished.text.en == "Fictitious demo API."
    assert unpublished.pending is True
    assert "[GitHub](https://example.com/demo-bot)" in published.text.en  # links are kept
    assert published.pending is False
    assert cv.languages.en == "Spanish (native) · English (basic)"
    assert cv.certifications == ("Certificado Ficticio de Nube · 2030",)


def test_education_and_notes(cv):
    assert cv.education[0].en == "Fictitious Technician · Example Institute · 2029"
    assert cv.education_notes[0].startswith("Proyectos académicos")


# JOB-024 CA-01: what the ATS rewrite of the master CV added


def test_bullet_ids_may_end_in_a_name(cv):
    assert cv.projects[0].id == "PROY-DEMO"
    assert cv.bullet("CLI-1").tags == ("consultoría", "habilidades blandas")


def test_projects_directly_under_heading_are_fixed_and_subsection_ones_are_own(cv):
    groups = {project.id: project.group for project in cv.projects}
    assert groups == {
        "PROY-DEMO": None,
        "PROJ-01": "Proyectos propios",
        "PROJ-02": "Proyectos propios",
        "PROJ-03": "Proyectos propios",
    }


def test_header_location_per_language(cv):
    assert cv.header_location.es == "Ciudad Ficticia, País Uno · Híbrido o remoto"
    assert cv.header_location.en == (
        "Ciudad Ficticia, Country One (UTC-3) · Open to hybrid or remote"
    )


def test_header_block_without_language_labels_serves_both(sample_text):
    start = sample_text.index("## Encabezado")
    end = sample_text.index("## Titulares")
    single = "## Encabezado\n\n```\n{nombre}\n[Titular]\nCiudad · Remoto\n{email}\n```\n\n"
    cv = parse_cv_master(sample_text[:start] + single + sample_text[end:])
    assert cv.header_location.es == cv.header_location.en == "Ciudad · Remoto"


def test_cv_without_header_section_has_no_location(sample_text):
    start = sample_text.index("## Encabezado")
    end = sample_text.index("## Titulares")
    assert parse_cv_master(sample_text[:start] + sample_text[end:]).header_location is None


def test_bilingual_education_notes(cv):
    projects, technologies = cv.education_details
    assert technologies.es == "Tecnologías vistas en la carrera: Java, MySQL."
    assert technologies.en == "Technologies from the degree: Java, MySQL."
    assert projects.es == "Proyectos académicos: apps ficticias"
    assert projects.en == "Academic projects: fictitious apps."


def test_code_fences_do_not_create_sections(sample_text):
    # The fixture has "## ..." inside a code block; parsing must not treat it as a section.
    assert "## Esto es un bloque" in sample_text
    assert parse_cv_master(sample_text).variants


# CA-03: skills taxonomy with configurable synonyms


@pytest.fixture(scope="module")
def taxonomy(cv):
    return SkillTaxonomy.from_cv(cv, synonyms={"Functions": ["Serverless Functions", "FaaS"]})


def test_taxonomy_has_one_skill_per_inventory_item(cv, taxonomy):
    assert len(taxonomy.skills) == sum(len(c.items_en) for c in cv.skills)


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("Functions (container images)", "Functions (container images)"),
        ("functions", "Functions (container images)"),  # without the qualifier
        ("Funciones", "Functions (container images)"),  # Spanish spelling
        ("FaaS", "Functions (container images)"),  # configured synonym
        ("serverless functions", "Functions (container images)"),
        ("Parser", "Extractor/Parser"),  # each side of a slash
        ("REST", "REST APIs"),  # default synonym
        ("APIs REST", "REST APIs"),
    ],
)
def test_lookup_by_any_spelling(taxonomy, term, expected):
    skill = taxonomy.lookup(term)
    assert skill is not None
    assert skill.name == expected


def test_lookup_never_invents_skills(taxonomy):
    assert taxonomy.lookup("Kubernetes") is None
    assert taxonomy.lookup("Repos") is None  # parenthetical details are not skills


def test_find_in_text_returns_skills_in_order_of_appearance(taxonomy):
    posting = "We need Python and FaaS experience; TypeScript is a plus. Kubernetes nice to have."
    names = [skill.name for skill in taxonomy.find_in_text(posting)]
    assert names == ["Python", "Functions (container images)", "TypeScript"]


def test_find_in_text_matches_whole_words_only(taxonomy):
    assert taxonomy.find_in_text("We use Vuex and SQLite") == []


def test_synonyms_from_config_file(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("skills:\n  synonyms:\n    BotKit: [RPA bots]\n", encoding="utf-8")
    assert load_synonyms(config) == {"BotKit": ["RPA bots"]}
    assert load_synonyms(tmp_path / "missing.yaml") == {}


# CA-04: a missing section produces an error that names it


@pytest.mark.parametrize(
    "section",
    ["Variantes", "Titulares", "Perfiles", "Habilidades (inventario completo)", "Educación"],
)
def test_missing_section_is_named_in_error(sample_text, section):
    broken = sample_text.replace(f"## {section}", "## Renamed")
    with pytest.raises(CVFormatError, match=f"Missing section '## {section.split()[0]}"):
        parse_cv_master(broken)


def test_variant_referencing_unknown_bullet_is_reported(sample_text):
    broken = sample_text.replace("| API-1, API-2, WEB-1, CLI-1 |", "| API-1, NOPE-9 |")
    with pytest.raises(CVFormatError, match="Variant A references bullet NOPE-9"):
        parse_cv_master(broken)


def test_unknown_skill_category_is_reported(sample_text):
    broken = sample_text.replace("Lenguajes · Nube · Backend", "Lenguajes · Robótica")
    with pytest.raises(CVFormatError, match="Variant A: skill category 'Robótica'"):
        parse_cv_master(broken)


def test_bullet_without_english_text_is_reported(sample_text):
    broken = sample_text.replace("- **EN:** FIFO queues with DLQ for fictitious retries.\n", "")
    with pytest.raises(CVFormatError, match=r"bullet API-2: missing '- \*\*EN:\*\*'"):
        parse_cv_master(broken)


def test_missing_current_role_subsection_is_reported(sample_text):
    broken = sample_text.replace("### Cargo actual", "### Otro cargo")
    with pytest.raises(CVFormatError, match="Cargo actual"):
        parse_cv_master(broken)


def test_skill_lists_with_different_lengths_are_reported(sample_text):
    broken = sample_text.replace("- **Data:** pandas, Warehouse", "- **Data:** pandas")
    with pytest.raises(CVFormatError, match="category 'Datos'"):
        parse_cv_master(broken)


# Loading from configuration


def test_load_uses_cv_master_path_setting(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CV_MASTER_PATH", str(FIXTURE))
    assert list(load_cv_master().variants) == ["A", "B", "C", "D", "E"]


def test_load_without_path_explains_what_to_set(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CV_MASTER_PATH", raising=False)
    with pytest.raises(CVFormatError, match="CV_MASTER_PATH"):
        load_cv_master()


def test_cli_prints_structure_summary(capsys):
    assert main([str(FIXTURE)]) == 0
    out = capsys.readouterr().out
    assert "Variants: 5 | bullets: 13 | projects: 4" in out
    assert "A Backend: bullets API-1, API-2, WEB-1, CLI-1" in out


def test_cli_reports_errors(capsys, tmp_path):
    assert main([str(tmp_path / "missing.md")]) == 1
    assert "Error:" in capsys.readouterr().err


def test_find_in_text_does_not_reuse_words_of_a_longer_match(cv):
    taxonomy = SkillTaxonomy.from_cv(cv, synonyms={"TypeScript": ["TypeScript Pro"]})
    names = [skill.name for skill in taxonomy.find_in_text("TypeScript Pro and SQL")]
    assert names == ["TypeScript", "SQL"]
    assert [s.name for s in taxonomy.find_in_text("REST APIs")] == ["REST APIs"]
