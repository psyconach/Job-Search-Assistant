"""Remote OK connector tests. All data here is fictitious; no request leaves the machine."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from jobsearch.core.models import Modality, SalaryPeriod
from jobsearch.db import PostingRepository, connect
from jobsearch.sources import remoteok
from jobsearch.sources.common import ingest
from jobsearch.sources.remoteok import (
    FeedConfig,
    FetchReport,
    RemoteOKClient,
    is_job,
    load_feed_config,
    parse_job,
)

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "remoteok_feed.json").read_text(encoding="utf-8")
)
T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
ALL = FeedConfig(keywords=())


def job(index: int) -> dict:
    """Job `index` of the fixture (1-based, as in the API: item 0 is the legal notice)."""
    return copy.deepcopy(FIXTURE[index])


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_client(handler, clock: FakeClock | None = None, **kwargs) -> RemoteOKClient:
    clock = clock or FakeClock()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return RemoteOKClient(http, sleep=clock.sleep, clock=clock.time, **kwargs)


def feed_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=FIXTURE)


# CA-01: mapping to JobPosting ----------------------------------------------


def test_parse_job_maps_every_field():
    posting = parse_job(job(1), fetched_at=T0)
    assert posting.source == "remoteok"
    assert posting.external_id == "1100001"
    assert str(posting.url) == (
        "https://remoteok.com/remote-jobs/remote-senior-python-developer-acme-labs-1100001"
    )
    assert posting.title == "Senior Python Developer"
    assert posting.company == "Acme Labs"
    assert posting.description == (
        "We build APIs with Django & PostgreSQL.\n- Design services\n- Write tests"
    )
    assert posting.location == "Worldwide"
    assert posting.modality is Modality.REMOTE
    assert (posting.salary_min, posting.salary_max) == (60000, 90000)
    assert posting.currency == "USD"
    assert posting.salary_period is SalaryPeriod.YEAR
    assert posting.skills == ["python", "django", "postgresql"]
    assert posting.language is None
    assert posting.published_at == datetime.fromtimestamp(1796400000, UTC)
    assert posting.fetched_at == T0


def test_escaped_text_zero_salary_missing_url_and_iso_date():
    posting = parse_job(job(3), fetched_at=T0)
    assert posting.external_id == "1100003"
    assert posting.title == "Data Engineer (Airflow & dbt)"
    assert posting.company == "R&D Studio"
    assert str(posting.url) == "https://remoteok.com/remote-jobs/1100003"
    assert posting.location is None
    assert posting.description == ""
    assert posting.salary_min is None and posting.salary_max is None
    assert posting.currency is None and posting.salary_period is None
    assert posting.published_at == datetime(2026, 12, 3, 18, 0, tzinfo=UTC)


def test_foreign_url_is_replaced_by_the_remote_ok_page():
    item = job(1)
    item["url"] = "https://tracker.example.com/jobs/1100001"
    assert str(parse_job(item, T0).url) == "https://remoteok.com/remote-jobs/1100001"


def test_job_without_company_is_rejected():
    with pytest.raises(ValueError, match="not a valid posting"):
        parse_job(job(4))


def test_legal_notice_and_items_without_id_are_not_jobs():
    assert not is_job(FIXTURE[0])
    assert not is_job({"position": "Ad without id"})
    assert not is_job("text")
    assert is_job(job(1))


# CA-02: polite requests ----------------------------------------------------


def test_one_request_per_run_with_user_agent():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=FIXTURE)

    report = FetchReport()
    with make_client(handler) as client:
        list(client.fetch(ALL, report))
    assert len(seen) == 1
    assert str(seen[0].url) == "https://remoteok.com/api"
    assert seen[0].headers["User-Agent"].startswith("jobsearch/")
    assert report.requests == 1


def test_repeated_fetches_are_spaced_by_min_interval():
    clock = FakeClock()
    with make_client(feed_handler, clock, min_interval=60.0) as client:
        list(client.fetch(ALL))
        list(client.fetch(ALL))
    assert clock.sleeps == [60.0]


def test_rate_limit_waits_retry_after_and_retries():
    clock = FakeClock()
    answers = [httpx.Response(429, headers={"Retry-After": "12"}), httpx.Response(200, json=[])]
    with make_client(lambda request: answers.pop(0), clock, min_interval=0) as client:
        assert list(client.fetch(ALL)) == []
    assert 12.0 in clock.sleeps


def test_persistent_rate_limit_raises():
    with (
        make_client(lambda request: httpx.Response(429), max_retries=1) as client,
        pytest.raises(httpx.HTTPStatusError, match="429"),
    ):
        list(client.fetch(ALL))


def test_server_error_raises():
    with (
        make_client(lambda request: httpx.Response(503)) as client,
        pytest.raises(httpx.HTTPStatusError),
    ):
        list(client.fetch(ALL))


def test_unexpected_body_raises():
    with (
        make_client(lambda request: httpx.Response(200, json={"error": "x"})) as client,
        pytest.raises(ValueError, match="job list"),
    ):
        list(client.fetch(ALL))


# CA-03: keyword filter, repeated and invalid jobs --------------------------


def test_keywords_keep_matching_titles_and_tags_only():
    report = FetchReport()
    config = FeedConfig(keywords=("python", "data engineer"))
    with make_client(feed_handler) as client:
        postings = list(client.fetch(config, report))
    # 1100001 (title and tag), 1100003 (tag); 1100004 matches "python" but has no company.
    assert [p.external_id for p in postings] == ["1100001", "1100003"]
    assert report.jobs_seen == 4
    assert report.filtered_out == 1
    assert len(report.skipped) == 1


@pytest.mark.parametrize(
    ("keywords", "title", "tags", "expected"),
    [
        (("python",), "Senior PYTHON Developer", [], True),
        (("java",), "JavaScript Engineer", [], False),
        (("c#",), "C# Developer", [], True),
        (("go",), "Backend", ["go"], True),
        (("go",), "Google Ads Specialist", ["marketing"], False),
        ((), "Anything", [], True),
    ],
)
def test_keyword_matching_uses_whole_words(keywords, title, tags, expected):
    assert FeedConfig(keywords=keywords).matches(title, tags) is expected


def test_same_job_twice_in_feed_is_yielded_once():
    body = [FIXTURE[0], job(1), job(1)]
    report = FetchReport()
    with make_client(lambda request: httpx.Response(200, json=body)) as client:
        assert len(list(client.fetch(ALL, report))) == 1
    assert report.jobs_seen == 1


# CA-04: storage with JOB-001 deduplication ---------------------------------


def test_second_run_refreshes_instead_of_duplicating(tmp_path):
    conn = connect(tmp_path / "test.db")
    repo = PostingRepository(conn)
    with make_client(feed_handler, min_interval=0) as client:
        first = ingest(client.fetch(ALL), repo.save)
        again = ingest(client.fetch(ALL), repo.save)
    stored = repo.get(1)
    conn.close()
    assert (first.created, first.refreshed) == (3, 0)
    assert (again.created, again.refreshed) == (0, 3)
    assert stored is not None and stored.times_seen == 2


# CA-05: configuration ------------------------------------------------------


def test_feed_config_defaults_without_file(tmp_path):
    assert load_feed_config(tmp_path / "missing.yaml") == FeedConfig()


def test_feed_config_from_yaml(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("sources:\n  remoteok:\n    keywords: [python, django]\n", encoding="utf-8")
    assert load_feed_config(path) == FeedConfig(keywords=("python", "django"))


def test_empty_keyword_list_keeps_everything(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("sources:\n  remoteok:\n    keywords: []\n", encoding="utf-8")
    assert load_feed_config(path) == ALL


@pytest.mark.parametrize(
    "body",
    ["sources:\n  remoteok:\n    typo: 1\n", "sources:\n  remoteok:\n    keywords: ['  ']\n"],
)
def test_invalid_feed_config_is_rejected(tmp_path, body):
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError):
        load_feed_config(path)


def test_example_config_is_valid():
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    assert load_feed_config(example).keywords


# CLI ----------------------------------------------------------------------


@pytest.fixture
def cli_env(monkeypatch, tmp_path):
    from jobsearch.sources import __main__ as cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.setattr(remoteok, "RemoteOKClient", lambda: make_client(feed_handler))
    return cli


def test_cli_stores_matching_postings_and_credits_remote_ok(cli_env, tmp_path, capsys):
    assert cli_env.main(["remoteok", "--query", "python"]) == 0
    out = capsys.readouterr().out
    assert "Source: Remote OK (https://remoteok.com)" in out
    assert "not matching keywords: 2" in out
    assert "New: 1" in out

    conn = connect(tmp_path / "jobs.db")
    assert conn.execute("SELECT COUNT(*) FROM postings").fetchone()[0] == 1
    conn.close()


def test_cli_rejects_max_pages_for_remote_ok(cli_env, capsys):
    assert cli_env.main(["remoteok", "--max-pages", "2"]) == 1
    assert "--max-pages" in capsys.readouterr().err
