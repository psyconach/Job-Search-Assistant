"""Get on Board connector tests. All data here is fictitious; no request leaves the machine."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from jobsearch.core.models import Modality, SalaryPeriod
from jobsearch.db import PostingRepository, connect
from jobsearch.sources import getonboard
from jobsearch.sources.getonboard import (
    FetchReport,
    GetOnBoardClient,
    SearchConfig,
    html_to_text,
    ingest,
    load_search_config,
    parse_job,
)

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "getonboard_search.json").read_text(encoding="utf-8")
)
T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def job(index: int = 0) -> dict:
    return copy.deepcopy(FIXTURE["data"][index])


def page(items: list[dict], number: int = 1, total: int = 1) -> dict:
    return {"data": items, "meta": {"page": number, "per_page": 50, "total_pages": total}}


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_client(handler, clock: FakeClock | None = None, **kwargs) -> GetOnBoardClient:
    clock = clock or FakeClock()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return GetOnBoardClient(http, sleep=clock.sleep, clock=clock.time, **kwargs)


# CA-01: mapping to JobPosting ----------------------------------------------


def test_parse_job_maps_every_field():
    posting = parse_job(job(0), fetched_at=T0)
    assert posting.source == "getonboard"
    assert posting.external_id == "backend-developer-python-acme-remote"
    assert str(posting.url) == "https://www.getonbrd.com/jobs/backend-developer-python-acme-remote"
    assert posting.title == "Backend Developer (Python)"
    assert posting.company == "Acme SpA"
    assert posting.modality is Modality.REMOTE
    assert (posting.salary_min, posting.salary_max) == (2500, 3200)
    assert posting.currency == "USD"
    assert posting.salary_period is SalaryPeriod.MONTH
    assert posting.skills == ["Python", "FastAPI", "PostgreSQL"]
    assert posting.language == "en"
    assert posting.location == "Remote"
    assert posting.published_at == datetime.fromtimestamp(1796332913, UTC)
    assert posting.fetched_at == T0


def test_description_is_plain_text_with_sections():
    description = parse_job(job(0), fetched_at=T0).description
    assert description == (
        "About the role\nBuild APIs with FastAPI & PostgreSQL.\n\n"
        "Responsibilities\n- Design REST endpoints\n- Write tests\n\n"
        "Experience with Docker."
    )
    assert "<" not in description


def test_posting_without_salary_has_no_currency():
    posting = parse_job(job(1), fetched_at=T0)
    assert posting.salary_min is None and posting.salary_max is None
    assert posting.currency is None and posting.salary_period is None
    assert posting.modality is Modality.HYBRID
    assert posting.skills == []


@pytest.mark.parametrize(
    ("remote_modality", "remote", "expected"),
    [
        ("fully_remote", True, Modality.REMOTE),
        ("remote_local", True, Modality.REMOTE),
        ("hybrid", False, Modality.HYBRID),
        ("no_remote", False, Modality.ONSITE),
        ("something_new", True, Modality.REMOTE),
        (None, False, None),
    ],
)
def test_modality_mapping(remote_modality, remote, expected):
    item = job(0)
    item["attributes"]["remote_modality"] = remote_modality
    item["attributes"]["remote"] = remote
    assert parse_job(item, fetched_at=T0).modality is expected


def test_job_without_expanded_company_is_rejected():
    item = job(0)
    item["attributes"]["company"] = {"data": {"id": "acme-spa", "type": "company"}}
    with pytest.raises(ValueError, match="company"):
        parse_job(item)


def test_job_without_public_url_is_rejected():
    item = job(0)
    item["links"] = {}
    with pytest.raises(ValueError, match="not a valid posting"):
        parse_job(item)


def test_html_to_text_handles_empty_and_entities():
    assert html_to_text(None) == ""
    assert html_to_text("<p>R&amp;D&nbsp;team</p><br><p></p>") == "R&D team"


# CA-02: polite requests ----------------------------------------------------


def test_request_sends_user_agent_expand_and_filters():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=page([job(0)]))

    config = SearchConfig(queries=("python",), country_code="CL", remote=True, per_page=20)
    with make_client(handler) as client:
        list(client.fetch(config))

    request = seen[0]
    assert request.url.path == "/api/v0/search/jobs"
    assert request.url.params["query"] == "python"
    assert request.url.params["per_page"] == "20"
    assert request.url.params["expand"] == '["company","tags"]'
    assert request.url.params["country_code"] == "CL"
    assert request.url.params["remote"] == "true"
    assert request.headers["User-Agent"].startswith("jobsearch/")


def test_requests_are_spaced_by_min_interval():
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        number = int(request.url.params["page"])
        return httpx.Response(200, json=page([], number=number, total=3))

    with make_client(handler, clock, min_interval=1.0) as client:
        list(client.fetch(SearchConfig(queries=("python",), max_pages=3)))
    assert clock.sleeps == [1.0, 1.0]


def test_rate_limit_waits_retry_after_and_retries():
    clock = FakeClock()
    answers = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json=page([])),
    ]

    with make_client(lambda request: answers.pop(0), clock, min_interval=0) as client:
        assert list(client.fetch(SearchConfig())) == []
    assert 7.0 in clock.sleeps


def test_persistent_rate_limit_raises():
    with (
        make_client(lambda request: httpx.Response(429), max_retries=2) as client,
        pytest.raises(httpx.HTTPStatusError, match="429"),
    ):
        list(client.fetch(SearchConfig()))


def test_server_error_raises():
    with (
        make_client(lambda request: httpx.Response(500)) as client,
        pytest.raises(httpx.HTTPStatusError),
    ):
        list(client.fetch(SearchConfig()))


# CA-03: paging and repeated jobs -------------------------------------------


def test_fetch_follows_pages_up_to_total_and_max_pages():
    calls: list[tuple[str, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        number = int(request.url.params["page"])
        calls.append((request.url.params["query"], number))
        item = job(0)
        item["id"] = f"{request.url.params['query']}-{number}"
        return httpx.Response(200, json=page([item], number=number, total=5))

    config = SearchConfig(queries=("python", "django"), max_pages=2)
    with make_client(handler) as client:
        postings = list(client.fetch(config))
    assert calls == [("python", 1), ("python", 2), ("django", 1), ("django", 2)]
    assert [p.external_id for p in postings] == ["python-1", "python-2", "django-1", "django-2"]


def test_same_job_in_two_queries_is_yielded_once_and_bad_jobs_are_reported():
    broken = job(1)
    broken["links"] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=page([job(0), broken]))

    report = FetchReport()
    with make_client(handler) as client:
        postings = list(client.fetch(SearchConfig(queries=("python", "fastapi")), report))
    assert len(postings) == 1
    assert report.requests == 2
    assert report.jobs_seen == 2
    assert len(report.skipped) == 1


# CA-04: storage with JOB-001 deduplication ---------------------------------


def test_ingest_stores_new_postings_and_refreshes_known_ones(tmp_path):
    conn = connect(tmp_path / "test.db")
    repo = PostingRepository(conn)
    first = ingest([parse_job(job(0), T0), parse_job(job(1), T0)], repo.save)
    again = ingest([parse_job(job(0), T0)], repo.save)
    stored = repo.get(1)
    conn.close()

    assert (first.created, first.refreshed) == (2, 0)
    assert (again.created, again.refreshed) == (0, 1)
    assert stored is not None and stored.times_seen == 2


def test_ingest_counts_identical_reposts(tmp_path):
    conn = connect(tmp_path / "test.db")
    repo = PostingRepository(conn)
    repost = job(0)
    repost["id"] = "backend-developer-python-acme-remote-2"
    repost["links"]["public_url"] = "https://www.getonbrd.com/jobs/backend-developer-python-acme-2"
    summary = ingest([parse_job(job(0), T0), parse_job(repost, T0)], repo.save)
    conn.close()
    assert (summary.created, summary.reposts) == (2, 1)


# CA-05: configuration ------------------------------------------------------


def test_search_config_defaults_without_file(tmp_path):
    assert load_search_config(tmp_path / "missing.yaml") == SearchConfig()


def test_search_config_from_yaml(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "sources:\n  getonboard:\n    queries: [python, django]\n"
        "    country_code: CL\n    remote: true\n    per_page: 30\n    max_pages: 2\n",
        encoding="utf-8",
    )
    assert load_search_config(path) == SearchConfig(
        queries=("python", "django"), country_code="CL", remote=True, per_page=30, max_pages=2
    )


@pytest.mark.parametrize(
    "body",
    [
        "sources:\n  getonboard:\n    queries: []\n",
        "sources:\n  getonboard:\n    per_page: 500\n",
        "sources:\n  getonboard:\n    max_pages: 0\n",
        "sources:\n  getonboard:\n    typo: 1\n",
    ],
)
def test_invalid_search_config_is_rejected(tmp_path, body):
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError):
        load_search_config(path)


def test_example_config_is_valid():
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    config = load_search_config(example)
    assert config.queries


# CLI ----------------------------------------------------------------------


def test_cli_stores_postings(monkeypatch, tmp_path, capsys):
    from jobsearch.sources import __main__ as cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))

    def fake_client() -> GetOnBoardClient:
        handler = lambda request: httpx.Response(200, json=FIXTURE)  # noqa: E731
        return make_client(handler)

    monkeypatch.setattr(getonboard, "GetOnBoardClient", fake_client)
    assert cli.main(["getonboard", "--query", "python"]) == 0
    out = capsys.readouterr().out
    assert "Get on Board" in out
    assert "New: 2" in out

    conn = connect(tmp_path / "jobs.db")
    assert conn.execute("SELECT COUNT(*) FROM postings").fetchone()[0] == 2
    conn.close()
