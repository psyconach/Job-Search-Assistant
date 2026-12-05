"""We Work Remotely connector tests. All data here is fictitious; no request leaves the machine."""

import copy
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from jobsearch.core.models import Modality
from jobsearch.db import PostingRepository, connect
from jobsearch.sources import weworkremotely
from jobsearch.sources.common import ingest
from jobsearch.sources.weworkremotely import (
    FeedConfig,
    FetchReport,
    WeWorkRemotelyClient,
    feed_url,
    load_feed_config,
    parse_item,
    split_title,
)

FIXTURE = (Path(__file__).parent / "fixtures" / "weworkremotely_feed.xml").read_bytes()
ITEMS = ET.fromstring(FIXTURE).find("channel").findall("item")  # noqa: S314 - local fixture
T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
ONE = ("remote-programming-jobs",)
ALL = FeedConfig(categories=ONE, keywords=())


def item(index: int) -> ET.Element:
    """Item `index` of the fixture (0-based)."""
    return copy.deepcopy(ITEMS[index])


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_client(handler, clock: FakeClock | None = None, **kwargs) -> WeWorkRemotelyClient:
    clock = clock or FakeClock()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return WeWorkRemotelyClient(http, sleep=clock.sleep, clock=clock.time, **kwargs)


def feed_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=FIXTURE, headers={"Content-Type": "application/rss+xml"})


# CA-01: mapping to JobPosting ----------------------------------------------


def test_parse_item_maps_every_field():
    posting = parse_item(item(0), fetched_at=T0)
    assert posting.source == "weworkremotely"
    assert posting.external_id == "acme-labs-senior-python-developer"
    assert str(posting.url) == (
        "https://weworkremotely.com/remote-jobs/acme-labs-senior-python-developer"
    )
    assert posting.title == "Senior Python Developer"
    assert posting.company == "Acme Labs"
    assert posting.modality is Modality.REMOTE
    assert posting.salary_min is None and posting.currency is None
    assert posting.language is None
    assert posting.published_at == datetime(2026, 12, 4, 18, 34, 1, tzinfo=UTC)
    assert posting.fetched_at == T0


def test_description_location_and_skills_are_not_stored():
    """WWR API terms forbid storing their data: keep only what lists and deduplicates a job."""
    posting = parse_item(item(0), fetched_at=T0)
    assert posting.description == ""
    assert posting.location is None
    assert posting.skills == []


def test_escaped_title_link_without_guid_and_offset_date():
    posting = parse_item(item(1), fetched_at=T0)
    assert posting.company == "R&D Studio"
    assert posting.title == "Data Engineer (Airflow & dbt)"
    assert str(posting.url) == (
        "https://weworkremotely.com/remote-jobs/r-d-studio-data-engineer-airflow-dbt"
    )
    assert posting.external_id == "r-d-studio-data-engineer-airflow-dbt"
    assert posting.published_at == datetime(
        2026, 12, 3, 15, 0, tzinfo=timezone(timedelta(hours=-3))
    )


def test_item_without_company_is_rejected():
    with pytest.raises(ValueError, match="not a valid posting"):
        parse_item(item(3))


def test_item_linking_outside_we_work_remotely_is_rejected():
    foreign = item(0)
    for tag in ("guid", "link"):
        foreign.find(tag).text = "https://tracker.example.com/remote-jobs/acme"
    with pytest.raises(ValueError, match="not a valid posting"):
        parse_item(foreign)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Acme: Python Developer", ("Acme", "Python Developer")),
        ("Acme Inc.: Lead: Platform", ("Acme Inc.", "Lead: Platform")),
        ("No company here", ("", "No company here")),
    ],
)
def test_split_title(title, expected):
    assert split_title(title) == expected


def test_feed_urls():
    assert feed_url("remote-jobs") == "https://weworkremotely.com/remote-jobs.rss"
    assert feed_url("remote-programming-jobs") == (
        "https://weworkremotely.com/categories/remote-programming-jobs.rss"
    )


# CA-02: polite requests and safe parsing -----------------------------------


def test_one_request_per_category_with_user_agent():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return feed_handler(request)

    report = FetchReport()
    config = FeedConfig(categories=("remote-programming-jobs", "remote-jobs"), keywords=())
    with make_client(handler) as client:
        list(client.fetch(config, report))
    assert [str(r.url) for r in seen] == [
        "https://weworkremotely.com/categories/remote-programming-jobs.rss",
        "https://weworkremotely.com/remote-jobs.rss",
    ]
    assert seen[0].headers["User-Agent"].startswith("jobsearch/")
    assert report.requests == 2


def test_requests_are_spaced_by_min_interval():
    clock = FakeClock()
    config = FeedConfig(categories=("remote-programming-jobs", "remote-jobs"), keywords=())
    with make_client(feed_handler, clock, min_interval=5.0) as client:
        list(client.fetch(config))
    assert clock.sleeps == [5.0]


def test_rate_limit_waits_retry_after_and_retries():
    clock = FakeClock()
    answers = [httpx.Response(429, headers={"Retry-After": "12"}), feed_handler(None)]
    with make_client(lambda request: answers.pop(0), clock, min_interval=0) as client:
        assert len(list(client.fetch(ALL))) == 3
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


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"<html><body>Not a feed</body></html>", "other than RSS"),
        (b"<rss><channel><item>", "not valid XML"),
        (
            b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "aaaa">]>'
            b"<rss><channel><title>&a;</title></channel></rss>",
            "DTD",
        ),
    ],
)
def test_unexpected_or_unsafe_body_raises(body, message):
    with (
        make_client(lambda request: httpx.Response(200, content=body)) as client,
        pytest.raises(ValueError, match=message),
    ):
        list(client.fetch(ALL))


# CA-03: keyword filter, repeated and invalid jobs --------------------------


def test_keywords_keep_matching_titles_and_skills_only():
    report = FetchReport()
    config = FeedConfig(categories=ONE, keywords=("python", "data engineer"))
    with make_client(feed_handler) as client:
        postings = list(client.fetch(config, report))
    # Acme (title and skill), R&D Studio (title); "Python Wizard Wanted" has no company.
    assert [p.company for p in postings] == ["Acme Labs", "R&D Studio"]
    assert report.jobs_seen == 4
    assert report.filtered_out == 1
    assert len(report.skipped) == 1


@pytest.mark.parametrize(
    ("keywords", "title", "skills", "expected"),
    [
        (("python",), "Senior PYTHON Developer", [], True),
        (("java",), "JavaScript Engineer", [], False),
        (("django",), "Backend Developer", ["Django"], True),
        (("go",), "Google Ads Specialist", ["Marketing"], False),
        ((), "Anything", [], True),
    ],
)
def test_keyword_matching_uses_whole_words(keywords, title, skills, expected):
    assert FeedConfig(categories=ONE, keywords=keywords).matches(title, skills) is expected


def test_job_in_several_category_feeds_is_yielded_once():
    report = FetchReport()
    config = FeedConfig(categories=("remote-programming-jobs", "remote-jobs"), keywords=())
    with make_client(feed_handler, min_interval=0) as client:
        assert len(list(client.fetch(config, report))) == 3
    assert report.requests == 2
    assert report.jobs_seen == 4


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
    path.write_text(
        "sources:\n  weworkremotely:\n"
        "    categories: [remote-back-end-programming-jobs]\n"
        "    keywords: [python, django]\n",
        encoding="utf-8",
    )
    assert load_feed_config(path) == FeedConfig(
        categories=("remote-back-end-programming-jobs",), keywords=("python", "django")
    )


def test_empty_keyword_list_keeps_everything(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("sources:\n  weworkremotely:\n    keywords: []\n", encoding="utf-8")
    assert load_feed_config(path).keywords == ()


@pytest.mark.parametrize(
    "body",
    [
        "sources:\n  weworkremotely:\n    typo: 1\n",
        "sources:\n  weworkremotely:\n    keywords: ['  ']\n",
        "sources:\n  weworkremotely:\n    categories: []\n",
        "sources:\n  weworkremotely:\n    categories: [../../evil]\n",
    ],
)
def test_invalid_feed_config_is_rejected(tmp_path, body):
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError):
        load_feed_config(path)


def test_example_config_is_valid():
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    config = load_feed_config(example)
    assert config.categories and config.keywords


# CLI ----------------------------------------------------------------------


@pytest.fixture
def cli_env(monkeypatch, tmp_path):
    from jobsearch.sources import __main__ as cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.setattr(
        weworkremotely, "WeWorkRemotelyClient", lambda: make_client(feed_handler, min_interval=0)
    )
    return cli


def test_cli_stores_matching_postings_and_credits_we_work_remotely(cli_env, tmp_path, capsys):
    argv = ["weworkremotely", "--query", "python", "--category", "remote-programming-jobs"]
    assert cli_env.main(argv) == 0
    out = capsys.readouterr().out
    assert "Source: We Work Remotely (https://weworkremotely.com)" in out
    assert "Requests: 1" in out
    assert "not matching keywords: 2" in out
    assert "New: 1" in out

    conn = connect(tmp_path / "jobs.db")
    assert conn.execute("SELECT COUNT(*) FROM postings").fetchone()[0] == 1
    conn.close()


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["weworkremotely", "--max-pages", "2"], "--max-pages"),
        (["weworkremotely", "--category", "nope"], "unknown We Work Remotely categories"),
        (["remoteok", "--category", "remote-jobs"], "--category"),
    ],
)
def test_cli_rejects_invalid_options(cli_env, capsys, argv, message):
    assert cli_env.main(argv) == 1
    assert message in capsys.readouterr().err
