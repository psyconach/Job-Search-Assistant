"""Posting filter tests. All data here is fictitious."""

from pathlib import Path

import pytest

from jobsearch.core import filters
from jobsearch.core.cv_master import parse_cv_master
from jobsearch.core.filters import (
    FilterConfig,
    Flag,
    ModalityRule,
    Reason,
    SalaryRule,
    StackRule,
    asks_advanced_english,
    evaluate,
    load_filter_config,
    monthly_amount,
    stack_match,
)
from jobsearch.core.models import JobPosting, Modality, SalaryPeriod
from jobsearch.core.skills import SkillTaxonomy
from jobsearch.db import PostingRepository, connect

FIXTURE = Path(__file__).parent / "fixtures" / "cv_master_sample.md"
CONFIG = FilterConfig(salary=SalaryRule(usd_to_clp=1000, net_ratio=0.8))


@pytest.fixture(scope="module")
def taxonomy():
    return SkillTaxonomy.from_cv(parse_cv_master(FIXTURE.read_text(encoding="utf-8")))


def make_posting(**overrides) -> JobPosting:
    data = {
        "source": "getonboard",
        "url": "https://jobs.example.com/1",
        "title": "Backend Developer",
        "company": "Acme SpA",
        "description": "Build REST APIs with FastAPI and SQL.",
        "location": "Remote",
        "modality": Modality.REMOTE,
        "skills": ["Python", "FastAPI"],
    }
    data.update(overrides)
    return JobPosting(**data)


# -- salary ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("period", "amount", "expected"),
    [
        (SalaryPeriod.MONTH, 2000, 2000),
        (SalaryPeriod.YEAR, 24000, 2000),
        (SalaryPeriod.HOUR, 10, 1600),
        (None, 2000, 2000),
    ],
)
def test_monthly_amount_by_period(period, amount, expected):
    posting = make_posting(salary_max=amount, currency="USD", salary_period=period)
    assert monthly_amount(posting) == expected


def test_monthly_amount_uses_top_of_range_or_only_value():
    assert monthly_amount(make_posting(salary_min=1000, salary_max=1500)) == 1500
    assert monthly_amount(make_posting(salary_min=1000)) == 1000
    assert monthly_amount(make_posting()) is None


def test_usd_salary_converted_to_net_clp_and_kept(taxonomy):
    # 1300 USD gross * 1000 CLP * 0.8 = 1.040.000 CLP net >= 1.000.000
    posting = make_posting(
        salary_min=1000, salary_max=1300, currency="USD", salary_period=SalaryPeriod.MONTH
    )
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.keep
    assert result.net_monthly_clp == 1_040_000


def test_salary_below_minimum_is_discarded(taxonomy):
    # 14400 USD/year = 1200/month -> 960.000 CLP net
    posting = make_posting(salary_max=14400, currency="USD", salary_period=SalaryPeriod.YEAR)
    result = evaluate(posting, taxonomy, CONFIG)
    assert not result.keep
    assert result.reasons == (Reason.SALARY,)
    assert result.net_monthly_clp == 960_000


def test_clp_salary_is_treated_as_gross(taxonomy):
    keep = make_posting(salary_max=1_250_000, currency="CLP", salary_period=SalaryPeriod.MONTH)
    drop = make_posting(salary_max=1_200_000, currency="CLP", salary_period=SalaryPeriod.MONTH)
    assert evaluate(keep, taxonomy, CONFIG).keep
    assert evaluate(drop, taxonomy, CONFIG).reasons == (Reason.SALARY,)


def test_min_usd_monthly_overrides_conversion_for_usd(taxonomy):
    config = FilterConfig(salary=SalaryRule(min_usd_monthly=2000))
    low = make_posting(salary_max=1900, currency="USD", salary_period=SalaryPeriod.MONTH)
    high = make_posting(salary_max=2000, currency="USD", salary_period=SalaryPeriod.MONTH)
    assert evaluate(low, taxonomy, config).reasons == (Reason.SALARY,)
    assert evaluate(high, taxonomy, config).keep


def test_posting_without_salary_is_kept_with_flag(taxonomy):
    result = evaluate(make_posting(), taxonomy, CONFIG)
    assert result.keep
    assert Flag.SALARY_UNKNOWN in result.flags
    assert result.net_monthly_clp is None


def test_posting_without_salary_discarded_when_configured(taxonomy):
    config = FilterConfig(salary=SalaryRule(keep_without_salary=False))
    assert evaluate(make_posting(), taxonomy, config).reasons == (Reason.SALARY,)


def test_unknown_currency_is_kept_with_flag(taxonomy):
    posting = make_posting(salary_max=100, currency="EUR", salary_period=SalaryPeriod.MONTH)
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.keep
    assert Flag.SALARY_UNCONVERTED in result.flags


# -- modality and location ---------------------------------------------------


def test_remote_is_kept_anywhere(taxonomy):
    posting = make_posting(modality=Modality.REMOTE, location="Argentina")
    assert evaluate(posting, taxonomy, CONFIG).keep


@pytest.mark.parametrize("modality", [Modality.HYBRID, Modality.ONSITE])
@pytest.mark.parametrize(
    ("location", "description"),
    [
        ("Santiago, Chile", "Build REST APIs."),
        ("Chile", "Oficina en Los Andes, Valparaíso."),
        (None, "Trabajo en Santiago centro."),
    ],
)
def test_hybrid_or_onsite_in_accepted_city_is_kept(taxonomy, modality, location, description):
    posting = make_posting(modality=modality, location=location, description=description)
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.keep
    assert Flag.LOCATION_UNVERIFIED not in result.flags


@pytest.mark.parametrize("modality", [Modality.HYBRID, Modality.ONSITE])
def test_hybrid_or_onsite_in_another_country_is_discarded(taxonomy, modality):
    posting = make_posting(modality=modality, location="Argentina", description="Python, SQL.")
    assert evaluate(posting, taxonomy, CONFIG).reasons == (Reason.LOCATION,)


def test_onsite_in_chile_without_city_is_kept_but_unverified(taxonomy):
    posting = make_posting(modality=Modality.ONSITE, location="Chile", description="Python.")
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.keep
    assert Flag.LOCATION_UNVERIFIED in result.flags


def test_unverified_location_discarded_when_keep_unknown_is_off(taxonomy):
    config = FilterConfig(modality=ModalityRule(keep_unknown=False))
    posting = make_posting(modality=Modality.ONSITE, location="Chile", description="Python.")
    assert evaluate(posting, taxonomy, config).reasons == (Reason.LOCATION,)


def test_modality_not_accepted_is_discarded(taxonomy):
    config = FilterConfig(modality=ModalityRule(accept=(Modality.REMOTE, Modality.HYBRID)))
    posting = make_posting(modality=Modality.ONSITE, location="Santiago")
    assert evaluate(posting, taxonomy, config).reasons == (Reason.MODALITY,)


def test_unknown_modality_is_kept_with_flag(taxonomy):
    result = evaluate(make_posting(modality=None), taxonomy, CONFIG)
    assert result.keep
    assert Flag.MODALITY_UNKNOWN in result.flags


# -- stack -------------------------------------------------------------------


def test_stack_match_counts_tags_and_cv_skills_in_text(taxonomy):
    posting = make_posting(
        skills=["Python", "Kubernetes", "senior"],
        description="We use FastAPI and SQL.",
    )
    share, matched, missing = stack_match(posting, taxonomy)
    # matched: Python, FastAPI, SQL; missing: Kubernetes ("senior" is ignored)
    assert share == 75.0
    assert set(matched) == {"Python", "FastAPI", "SQL"}
    assert missing == ("Kubernetes",)


def test_stack_match_uses_synonyms_and_extra_ignored_tags(taxonomy):
    posting = make_posting(skills=["REST", "Go", "Rust"], description="")
    share, matched, missing = stack_match(posting, taxonomy, ignore_tags=["Go"])
    assert matched == ("REST APIs",)
    assert missing == ("Rust",)
    assert share == 50.0


def test_stack_below_minimum_is_discarded(taxonomy):
    posting = make_posting(
        title="Marketing Manager", description="SEO campaigns.", skills=["marketing", "seo"]
    )
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.reasons == (Reason.STACK,)
    assert result.stack_match == 0.0


def test_stack_at_minimum_is_kept_despite_missing_skills(taxonomy):
    # 3 of 5 = 60%: missing skills never discard above the threshold (D-11, P-05)
    posting = make_posting(
        skills=["Python", "FastAPI", "Vue", "Kubernetes", "Terraform"], description=""
    )
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.keep
    assert result.stack_match == 60.0
    assert set(result.missing_skills) == {"Kubernetes", "Terraform"}


def test_posting_without_skills_is_kept_with_flag(taxonomy):
    # We Work Remotely stores only title and company (D-12)
    posting = make_posting(
        source="weworkremotely", title="Account Executive", description="", skills=[]
    )
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.keep
    assert Flag.STACK_UNKNOWN in result.flags
    assert result.stack_match is None


def test_posting_with_skills_only_in_its_text_has_unknown_stack(taxonomy):
    # Remote OK often tags only "programming": the text shows matches but never what is
    # missing, so the share would always be 100%.
    posting = make_posting(skills=["programming", "senior"], description="Python and FastAPI.")
    share, matched, missing = stack_match(posting, taxonomy)
    assert share is None
    assert matched == ("Python", "FastAPI")
    assert missing == ()
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.keep
    assert Flag.STACK_UNKNOWN in result.flags


def test_years_of_experience_are_ignored(taxonomy):
    posting = make_posting(description="Requisito: 8+ años de experiencia con Python y FastAPI.")
    assert evaluate(posting, taxonomy, CONFIG).keep


# -- english -----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Advanced English required.",
        "Fluent English is a must.",
        "English level: C1 or higher",
        "Inglés avanzado excluyente.",
        "Nivel de inglés: C1",
        "Buscamos persona bilingüe.",
    ],
)
def test_advanced_english_is_flagged_but_kept(taxonomy, text):
    posting = make_posting(description=f"Python and FastAPI. {text}")
    assert asks_advanced_english(posting)
    result = evaluate(posting, taxonomy, CONFIG)
    assert result.keep
    assert Flag.ADVANCED_ENGLISH in result.flags


@pytest.mark.parametrize(
    "text", ["Intermediate English.", "Inglés intermedio deseable.", "English B1."]
)
def test_intermediate_english_is_not_flagged(text):
    assert not asks_advanced_english(make_posting(description=text))


# -- config ------------------------------------------------------------------


def test_load_filter_config_defaults_when_file_missing(tmp_path):
    assert load_filter_config(tmp_path / "missing.yaml") == FilterConfig()


def test_load_filter_config_reads_sections(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
salary:
  min_clp_net: 1200000
  usd_to_clp: 950
  net_ratio: 0.75
  keep_without_salary: false
modality:
  accept: [remote, hybrid]
  hybrid_locations: [Santiago]
stack:
  min_match: 70
  ignore_tags: [agile]
keywords:
  required: []
""",
        encoding="utf-8",
    )
    config = load_filter_config(path)
    assert config.salary == SalaryRule(
        min_clp_net=1_200_000, usd_to_clp=950, net_ratio=0.75, keep_without_salary=False
    )
    assert config.modality.accept == (Modality.REMOTE, Modality.HYBRID)
    assert config.modality.hybrid_locations == ("Santiago",)
    assert config.modality.onsite_locations == ("Santiago", "Los Andes")
    assert config.stack == StackRule(min_match=70, ignore_tags=("agile",))


@pytest.mark.parametrize(
    ("yaml_text", "message"),
    [
        ("salary:\n  minimum: 1\n", "unknown keys in salary"),
        ("salary:\n  net_ratio: 1.5\n", "net_ratio"),
        ("salary:\n  usd_to_clp: 0\n", "usd_to_clp"),
        ("modality:\n  accept: [office]\n", "modality.accept"),
        ("stack:\n  min_match: 120\n", "min_match"),
        ("stack: [1, 2]\n", "must be a mapping"),
    ],
)
def test_load_filter_config_rejects_invalid_values(tmp_path, yaml_text, message):
    path = tmp_path / "config.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_filter_config(path)


def test_example_config_loads():
    example = Path(__file__).parent.parent / "config.example.yaml"
    config = load_filter_config(example)
    assert config.salary.min_clp_net == 1_000_000
    assert config.modality.hybrid_locations == ("Santiago", "Los Andes")
    assert config.modality.onsite_locations == ("Santiago", "Los Andes")
    assert config.stack.min_match == 60


# -- command line ------------------------------------------------------------


def test_cli_reports_kept_and_discarded(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "jobs.db"
    conn = connect(db_path)
    repo = PostingRepository(conn)
    repo.save(make_posting(url="https://jobs.example.com/keep", title="Python Developer"))
    repo.save(
        make_posting(
            url="https://jobs.example.com/drop",
            title="Marketing Lead",
            description="SEO.",
            skills=["marketing"],
        )
    )
    conn.close()
    monkeypatch.setenv("DB_PATH", str(db_path))
    monkeypatch.setenv("CV_MASTER_PATH", str(FIXTURE))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.chdir(tmp_path)  # ignore any real .env

    assert filters.main(["--show", "all"]) == 0
    out = capsys.readouterr().out
    assert "Postings: 2 | kept: 1 | discarded: 1" in out
    assert "stack_match_below_minimum 1" in out
    assert "Python Developer" in out
    assert "Marketing Lead" in out


def test_cli_fails_without_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "none.db"))
    monkeypatch.setenv("CV_MASTER_PATH", str(FIXTURE))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.chdir(tmp_path)
    assert filters.main([]) == 1
    assert "no database" in capsys.readouterr().err


def test_list_postings_filters_by_source(tmp_path):
    conn = connect(tmp_path / "jobs.db")
    repo = PostingRepository(conn)
    repo.save(make_posting(url="https://jobs.example.com/a"))
    repo.save(make_posting(source="remoteok", url="https://remoteok.com/remote-jobs/1"))
    assert [p.source for p in repo.list_postings()] == ["getonboard", "remoteok"]
    assert [p.source for p in repo.list_postings(source="remoteok")] == ["remoteok"]
    conn.close()
