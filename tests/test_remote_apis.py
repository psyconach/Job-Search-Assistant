"""Remotive, Himalayas and Jobicy connector tests (JOB-028). Fictitious data, no network."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from jobsearch.core.models import Modality, SalaryPeriod
from jobsearch.db import PostingRepository, connect
from jobsearch.sources import remote_apis as ra

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

REMOTIVE_JOB = {
    "id": 900001,
    "url": "https://remotive.com/remote-jobs/software-dev/python-developer-900001",
    "title": "Python Developer",
    "company_name": "Acme Andes",
    "candidate_required_location": "Latin America",
    "publication_date": "2026-12-07T01:10:52",
    "salary": "$60k - $80k",
    "description": "<p>We use <b>Python</b> and Django.</p>",
}
HIMALAYAS_JOB = {
    "guid": "https://himalayas.app/companies/datos-del-sur/jobs/data-engineer",
    "title": "Data Engineer",
    "companyName": "Datos del Sur",
    "locationRestrictions": ["Chile", "Argentina"],
    "minSalary": 48000,
    "maxSalary": 60000,
    "currency": "USD",
    "salaryPeriod": "annual",
    "pubDate": 1796700000,
    "expiryDate": 1799300000,
    "description": "<p>Python and SQL</p>",
}
JOBICY_JOB = {
    "id": 700001,
    "url": "https://jobicy.com/jobs/700001-backend-engineer",
    "jobTitle": "Backend Engineer",
    "companyName": "Pruebas Ltda",
    "jobGeo": "LATAM,  Anywhere",
    "pubDate": "2026-12-08T10:00:00+00:00",
    "expiryDate": "2027-01-07T23:59:59+00:00",
    "salaryMin": 3000,
    "salaryMax": 4000,
    "salaryCurrency": "USD",
    "salaryPeriod": "monthly",
    "jobDescription": "<p>FastAPI and Python</p>",
}


def client(source, tmp_path, handler, now=NOW, sleep=lambda seconds: None):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return ra.RemoteAPIClient(
        source, tmp_path / "cache", http, min_interval=0, sleep=sleep, now=lambda: now
    )


def test_each_api_maps_its_fields():
    remotive = ra.parse_remotive(REMOTIVE_JOB, NOW)
    assert (remotive.source, remotive.external_id, str(remotive.url)) == (
        "remotive",
        "900001",
        REMOTIVE_JOB["url"],
    )
    assert (remotive.title, remotive.company, remotive.location, remotive.modality) == (
        "Python Developer",
        "Acme Andes",
        "Latin America",
        Modality.REMOTE,
    )
    assert remotive.salary_min is None  # free text is not read
    assert remotive.published_at == datetime(2026, 12, 7, 1, 10, 52, tzinfo=UTC)
    assert "Python" in remotive.description

    himalayas = ra.parse_himalayas(HIMALAYAS_JOB, NOW)
    assert str(himalayas.url) == HIMALAYAS_JOB["guid"]
    assert (himalayas.location, himalayas.salary_min, himalayas.salary_max) == (
        "Chile, Argentina",
        48000,
        60000,
    )
    assert (himalayas.currency, himalayas.salary_period) == ("USD", SalaryPeriod.YEAR)
    assert himalayas.expires_at == datetime.fromtimestamp(1799300000, UTC)
    weekly = ra.parse_himalayas(HIMALAYAS_JOB | {"salaryPeriod": "weekly"}, NOW)
    assert weekly.salary_min is None and weekly.currency is None

    jobicy = ra.parse_jobicy(JOBICY_JOB, NOW)
    assert (jobicy.external_id, jobicy.location, jobicy.salary_period) == (
        "700001",
        "LATAM, Anywhere",
        SalaryPeriod.MONTH,
    )
    assert jobicy.expires_at == datetime(2027, 1, 7, 23, 59, 59, tzinfo=UTC)


def test_answers_are_cached_and_closed_or_unrelated_jobs_skipped(tmp_path):
    calls = []
    closed = JOBICY_JOB | {"id": 700002, "expiryDate": "2026-12-01T00:00:00+00:00"}
    unrelated = JOBICY_JOB | {"id": 700003, "jobTitle": "Sales Lead", "jobDescription": "Sales"}

    def handler(request):
        calls.append(dict(request.url.params))
        return httpx.Response(200, json={"jobs": [JOBICY_JOB, closed, unrelated, JOBICY_JOB]})

    config = ra.JobicyConfig(geos=("latam",))
    report = ra.FetchReport()
    with client("jobicy", tmp_path, handler) as api:
        assert [p.external_id for p in api.fetch(config, report)] == ["700001"]
    assert (report.requests, report.jobs_seen, report.expired, report.filtered_out) == (1, 3, 1, 1)
    assert calls == [{"count": "100", "geo": "latam", "industry": "engineering"}]

    again = ra.FetchReport()
    with client("jobicy", tmp_path, handler, now=NOW + timedelta(minutes=30)) as api:
        assert len(list(api.fetch(config, again))) == 1
    assert (again.requests, again.cached, len(calls)) == (0, 1, 1)  # within the hour: cache

    with client("jobicy", tmp_path, handler, now=NOW + timedelta(hours=2)) as api:
        list(api.fetch(config))
    assert len(calls) == 2


def test_rate_limit_is_honored_and_bad_answers_are_reported(tmp_path):
    answers = iter(
        [
            httpx.Response(429, headers={"Retry-After": "5"}),
            httpx.Response(200, json={"jobs": [REMOTIVE_JOB]}),
        ]
    )
    waits: list[float] = []
    with client("remotive", tmp_path, lambda request: next(answers), sleep=waits.append) as api:
        assert len(list(api.fetch(ra.RemotiveConfig()))) == 1
    assert waits == [5.0]

    def broken(request):
        return httpx.Response(200, text="<html>maintenance</html>")

    with (
        client("himalayas", tmp_path, broken) as api,
        pytest.raises(ValueError, match="Himalayas answered with invalid JSON"),
    ):
        list(api.fetch(ra.HimalayasConfig()))


def test_closing_date_is_stored_and_refreshed(tmp_path):
    conn = connect(tmp_path / "jobs.db")
    repo = PostingRepository(conn)
    posting = ra.parse_jobicy(JOBICY_JOB, NOW)
    first = repo.save(posting)
    repo.save(posting.model_copy(update={"expires_at": datetime(2027, 2, 1, tzinfo=UTC)}))
    stored = repo.get(first.posting_id)
    conn.close()
    assert stored is not None and stored.times_seen == 2
    assert stored.expires_at == datetime(2027, 2, 1, tzinfo=UTC)


def test_config_defaults_example_and_invalid(tmp_path):
    assert ra.load_config("himalayas", tmp_path / "missing.yaml") == ra.HimalayasConfig()
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    assert all(ra.load_config(source, example) for source in ra.NAMES)
    path = tmp_path / "config.yaml"
    path.write_text("sources:\n  jobicy:\n    nope: 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown keys in sources.jobicy"):
        ra.load_config("jobicy", path)
    with pytest.raises(ValueError, match="max_pages"):
        ra.HimalayasConfig(max_pages=9)
