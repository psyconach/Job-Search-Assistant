"""Match score and variant choice tests. All data here is fictitious."""

import json
from pathlib import Path

import pytest

from jobsearch.core import matcher
from jobsearch.core.cv_master import parse_cv_master
from jobsearch.core.filters import FilterConfig, Flag, ModalityRule, Reason, StackRule, evaluate
from jobsearch.core.matcher import (
    MatchConfig,
    Matcher,
    choose_variant,
    load_match_config,
    use_for_terms,
    variant_profiles,
)
from jobsearch.core.models import JobPosting, Modality
from jobsearch.core.skills import SkillTaxonomy
from jobsearch.db import PostingRepository, connect

FIXTURE = Path(__file__).parent / "fixtures" / "cv_master_sample.md"
EXAMPLE_CONFIG = Path(__file__).parents[1] / "config.example.yaml"


@pytest.fixture(scope="module")
def cv():
    return parse_cv_master(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def taxonomy(cv):
    return SkillTaxonomy.from_cv(cv)


@pytest.fixture(scope="module")
def profiles(cv, taxonomy):
    return {profile.id: profile for profile in variant_profiles(cv, taxonomy)}


@pytest.fixture(scope="module")
def scorer(cv, taxonomy):
    return Matcher(cv, taxonomy)


def make_posting(**overrides) -> JobPosting:
    data = {
        "source": "getonboard",
        "url": "https://jobs.example.com/1",
        "title": "Python Developer",
        "company": "Acme SpA",
        "description": "",
        "location": "Remote",
        "modality": Modality.REMOTE,
        "skills": ["Python", "FastAPI", "Go"],
    }
    data.update(overrides)
    return JobPosting(**data)


def skills(taxonomy, *names):
    return [taxonomy.lookup(name) for name in names]


# -- umbrella skills -----------------------------------------------------------


def test_platform_category_is_an_umbrella_for_exact_tags(taxonomy):
    for term in ("Low-code", "low code", "Power Platform", "Microsoft Power Platform"):
        skill = taxonomy.lookup(term)
        assert skill is not None and skill.umbrella
        assert skill.name == "Low-code"
    assert taxonomy.lookup("AWS") is None  # the fictitious CV has no AWS category


def test_umbrella_category_name_may_have_a_qualifier():
    text = FIXTURE.read_text(encoding="utf-8")
    text = text.replace("**Low-code:**", "**Low-code (Power Platform):**")
    taxonomy = SkillTaxonomy.from_cv(parse_cv_master(text))
    skill = taxonomy.lookup("Power Platform")
    assert skill is not None and skill.umbrella
    assert skill.name == "Low-code (Power Platform)"
    assert taxonomy.lookup("low-code") is skill


def test_umbrella_is_never_found_inside_text(taxonomy):
    assert taxonomy.find_in_text("We build on Power Platform and other low-code tools") == []


def test_umbrellas_do_not_count_as_inventory_items(cv, taxonomy):
    assert len(taxonomy.skills) == sum(len(category.items_en) for category in cv.skills)
    assert [umbrella.name for umbrella in taxonomy.umbrellas] == ["Low-code"]


def test_umbrellas_can_be_replaced_and_items_win_over_them(cv):
    taxonomy = SkillTaxonomy.from_cv(cv, umbrellas={"Nube": ("Cloud One",), "Datos": ("pandas",)})
    assert taxonomy.lookup("Cloud One").name == "Cloud"  # English name of "Nube"
    assert taxonomy.lookup("nube").umbrella
    assert taxonomy.lookup("Power Platform") is None  # defaults replaced
    pandas = taxonomy.lookup("pandas")
    assert pandas.name == "pandas" and not pandas.umbrella


def test_umbrella_tag_raises_stack_share_but_longer_tags_stay_missing(taxonomy):
    posting = make_posting(skills=["Python", "Power Platform", "Low-code Glue"], title="Dev")
    result = evaluate(posting, taxonomy, FilterConfig())
    assert result.matched_skills == ("Python", "Low-code")
    assert result.missing_skills == ("Low-code Glue",)
    assert result.stack_match == 66.7


# -- variants --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        (
            "Backend, Cloud, Python, AWS, Azure, Serverless",
            ("Backend", "Cloud", "Python", "AWS", "Azure", "Serverless"),
        ),
        (
            "Automation Engineer, RPA, integraciones, ETL o datos junior",
            ("Automation Engineer", "RPA", "integraciones", "ETL", "datos"),
        ),
        (
            "AI Engineer, ML Engineer junior, Computer Vision, IA generativa",
            ("AI Engineer", "ML Engineer", "Computer Vision", "IA generativa"),
        ),
        ("Full Stack, TypeScript (primero) / Node.js", ("Full Stack", "TypeScript", "Node.js")),
    ],
)
def test_use_for_terms(cell, expected):
    assert use_for_terms(cell) == expected


@pytest.mark.parametrize(
    ("variant", "title", "expected"),
    [
        ("E", "Fullstack Developer", ("Full Stack",)),
        ("E", "Full-Stack Engineer (TypeScript)", ("Full Stack", "TypeScript")),
        ("A", "Back-end Engineer", ("Backend",)),
        ("A", "Senior Pythonista", ()),  # whole words only
        ("D", "Consultor Power Platform", ("Power Platform",)),
    ],
)
def test_title_terms_ignore_spacing_and_hyphens(profiles, variant, title, expected):
    assert profiles[variant].title_terms(title) == expected


def test_variant_profile_shows_its_categories_and_text(profiles):
    assert {"FastAPI", "Functions (container images)", "Vue"} <= profiles["A"].shown
    assert "BotKit" not in profiles["A"].shown
    assert "Low-code" in profiles["D"].shown  # umbrella of a category D lists


def test_title_terms_decide_the_variant_before_skills(profiles, taxonomy):
    # B and D show more of these skills, but the title names a term of E.
    wanted = skills(taxonomy, "Python", "BotKit", "Parser")
    choice = choose_variant(list(profiles.values()), "Full Stack Developer", wanted)
    assert choice.id == "E"
    assert choice.title_terms == ("Full Stack",)
    assert choice.reason.endswith("title names Full Stack")


def test_skills_shown_break_ties_then_table_order(profiles, taxonomy):
    wanted = skills(taxonomy, "BotKit", "FlowAutomate")
    choice = choose_variant(list(profiles.values()), "Software Engineer", wanted)
    assert choice.id == "B"  # B and D show both; B is listed first
    assert "B 0/2" in choice.reason and "D 0/2" in choice.reason
    assert choice.not_shown == ()


def test_choice_lists_skills_the_variant_does_not_show(profiles, taxonomy):
    choice = choose_variant(
        list(profiles.values()), "Data Engineer", skills(taxonomy, "pandas", "FastAPI")
    )
    assert choice.id == "C"
    assert choice.not_shown == ("FastAPI",)


def test_without_title_terms_or_skills_the_first_variant_wins(profiles):
    choice = choose_variant(list(profiles.values()), "", [])
    assert choice.id == "A"
    assert "of 0" in choice.reason


def test_choose_variant_needs_variants():
    with pytest.raises(ValueError, match="no variants"):
        choose_variant([], "Developer", [])


# -- score -------------------------------------------------------------------------


def test_score_weights_skills_and_role(scorer):
    # skills 2 of 3 = 66.7; the title names "Python" (variant A) -> role 100
    result = scorer.score(make_posting())
    assert result.skills_pct == 66.7
    assert result.role_pct == 100
    assert result.score == 76.7  # 0.7 * 66.7 + 0.3 * 100
    assert result.suggested
    assert result.variant.id == "A"
    assert result.title_terms == ("Python",)
    assert result.missing == ("Go",)


def test_generic_title_gets_a_neutral_role(scorer):
    result = scorer.score(make_posting(title="Software Engineer"))
    assert result.role_pct == 50
    assert result.score == 61.7  # 0.7 * 66.7 + 0.3 * 50
    assert result.filter_result.keep
    assert not result.suggested  # passes the filters but stays under 65


def test_threshold_is_inclusive(cv, taxonomy):
    permissive = FilterConfig(stack=StackRule(min_match=0))
    posting = make_posting(skills=["Python", "FastAPI", "Go", "Rust"])  # 50%
    at_threshold = Matcher(cv, taxonomy, MatchConfig(threshold=65), permissive).score(posting)
    assert at_threshold.score == 65.0
    assert at_threshold.suggested
    above = Matcher(cv, taxonomy, MatchConfig(threshold=65.1), permissive).score(posting)
    assert not above.suggested


def test_skills_weight_is_configurable(cv, taxonomy):
    result = Matcher(cv, taxonomy, MatchConfig(skills_weight=1)).score(make_posting())
    assert result.score == result.skills_pct == 66.7


def test_discarded_posting_is_scored_but_never_suggested(scorer):
    low_stack = scorer.score(make_posting(skills=["Python", "Go", "Rust", "Java"]))
    assert low_stack.filter_result.reasons == (Reason.STACK,)
    assert low_stack.score == 47.5
    assert not low_stack.suggested

    elsewhere = scorer.score(
        make_posting(skills=["Python", "FastAPI"], modality=Modality.ONSITE, location="Lima, Peru")
    )
    assert elsewhere.score == 100.0
    assert elsewhere.filter_result.reasons == (Reason.LOCATION,)
    assert not elsewhere.suggested


def test_umbrella_tag_can_make_a_posting_suggested(scorer):
    posting = make_posting(
        title="Technical Lead (Python)", skills=["Python", "Power Platform", "K8s"]
    )
    result = scorer.score(posting)
    assert result.skills_pct == 66.7
    assert result.suggested


def test_posting_without_skills_has_no_score(scorer):
    # We Work Remotely stores only title and company
    posting = make_posting(source="weworkremotely", title="Senior Python Engineer", skills=[])
    result = scorer.score(posting)
    assert result.score is None
    assert not result.suggested
    assert result.variant.id == "A"  # still chosen from the title
    assert Flag.STACK_UNKNOWN in result.filter_result.flags


def test_text_only_posting_has_no_score_but_lists_cv_skills(scorer):
    posting = make_posting(skills=["programming"], description="We use Python and FastAPI.")
    result = scorer.score(posting)
    assert result.score is None
    assert result.matched == ("Python", "FastAPI")


def test_details_are_json_ready(scorer):
    details = json.loads(json.dumps(scorer.score(make_posting()).details()))
    assert details["variant"] == "A"
    assert details["suggested"] is True
    assert details["threshold"] == 65
    assert details["skills_weight"] == 0.7
    assert details["missing"] == ["Go"]
    assert details["filter"]["keep"] is True
    assert "salary_unknown" in details["filter"]["flags"]


# -- config ------------------------------------------------------------------------


def test_load_match_config_defaults_when_file_missing(tmp_path):
    assert load_match_config(tmp_path / "missing.yaml") == MatchConfig()


def test_load_match_config_reads_section(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("match:\n  threshold: 70\n  skills_weight: 0.5\n", encoding="utf-8")
    assert load_match_config(path) == MatchConfig(threshold=70, skills_weight=0.5)


@pytest.mark.parametrize(
    ("yaml_text", "message"),
    [
        ("match:\n  threshold: 120\n", "match.threshold"),
        ("match:\n  skills_weight: 1.5\n", "match.skills_weight"),
        ("match:\n  keywords: [python]\n", "unknown keys in match"),
        ("match: 65\n", "'match' must be a mapping"),
    ],
)
def test_load_match_config_rejects_invalid_values(tmp_path, yaml_text, message):
    path = tmp_path / "config.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_match_config(path)


def test_example_config_has_match_section():
    assert load_match_config(EXAMPLE_CONFIG) == MatchConfig(threshold=65, skills_weight=0.7)


# -- command line ------------------------------------------------------------------


@pytest.fixture
def database(tmp_path, monkeypatch):
    db_path = tmp_path / "jobs.db"
    conn = connect(db_path)
    repo = PostingRepository(conn)
    ids = {
        "fit": repo.save(make_posting(url="https://jobs.example.com/fit")).posting_id,
        "generic": repo.save(
            make_posting(url="https://jobs.example.com/generic", title="Software Engineer")
        ).posting_id,
        "wwr": repo.save(
            make_posting(
                source="weworkremotely",
                url="https://weworkremotely.com/remote-jobs/acme-dev",
                title="Python Engineer",
                skills=[],
            )
        ).posting_id,
    }
    conn.close()
    monkeypatch.setenv("DB_PATH", str(db_path))
    monkeypatch.setenv("CV_MASTER_PATH", str(FIXTURE))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.chdir(tmp_path)  # ignore any real .env
    return db_path, ids


def test_cli_dry_run_prints_ranking_and_saves_nothing(database, capsys):
    db_path, _ = database
    assert matcher.main(["--dry-run", "--show", "all"]) == 0
    out = capsys.readouterr().out
    assert "Postings: 3 | scored: 2 | no data: 1 | suggested (>= 65%): 1" in out
    assert "weworkremotely: scored 0, suggested 0, no data 1" in out
    assert out.index("76.7 #") < out.index("61.7 #")  # best first
    assert "Dry run: nothing was saved." in out
    conn = connect(db_path)
    try:
        assert PostingRepository(conn).list_matches() == []
    finally:
        conn.close()


def test_cli_saves_one_match_per_scored_posting(database, capsys):
    db_path, ids = database
    assert matcher.main([]) == 0
    assert "Saved 2 matches; postings without data: 1." in capsys.readouterr().out
    conn = connect(db_path)
    try:
        repo = PostingRepository(conn)
        stored = repo.list_matches()
        assert [match.posting_id for match in stored] == [ids["fit"], ids["generic"]]
        assert stored[0].details["variant"] == "A"
        assert repo.get_match(ids["wwr"]) is None
    finally:
        conn.close()


def test_cli_fails_without_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "none.db"))
    monkeypatch.setenv("CV_MASTER_PATH", str(FIXTURE))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.chdir(tmp_path)
    assert matcher.main([]) == 1
    assert "no database" in capsys.readouterr().err


def test_cli_reports_invalid_config(database, monkeypatch, capsys):
    db_path, _ = database
    config = db_path.parent / "bad.yaml"
    config.write_text("match:\n  threshold: 150\n", encoding="utf-8")
    monkeypatch.setenv("CONFIG_PATH", str(config))
    assert matcher.main([]) == 1
    assert "match.threshold" in capsys.readouterr().err


def test_modality_rule_is_used_from_filter_config(cv, taxonomy):
    strict = FilterConfig(modality=ModalityRule(accept=(Modality.HYBRID,)))
    result = Matcher(cv, taxonomy, filter_config=strict).score(make_posting())
    assert result.filter_result.reasons == (Reason.MODALITY,)
    assert not result.suggested
