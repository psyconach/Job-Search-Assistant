"""Panel tests (JOB-009): what is listed, in which order, and what the panel writes.

All data is fictitious. The Streamlit page itself is checked by eye (CA-07).
"""

from datetime import UTC, datetime

import pytest

from jobsearch.core.filters import FilterResult, Reason
from jobsearch.core.models import JobPosting, PostingStatus
from jobsearch.db import PostingRepository, connect
from jobsearch.panel import data as panel
from jobsearch.panel.__main__ import HOST, streamlit_command


def job(n: int, **changes) -> JobPosting:
    fields = {
        "source": "getonboard",
        "external_id": f"job-{n}",
        "url": f"https://example.com/jobs/{n}",
        "title": f"Python Developer {n}",
        "company": f"Acme {n}",
        "description": f"Backend role number {n}",
    }
    return JobPosting(**(fields | changes))


def screen_out(*titles: str):
    """Fake filters: postings with these titles fail on salary, the rest pass."""

    def screen(posting: JobPosting) -> FilterResult:
        if posting.title in titles:
            return FilterResult(keep=False, reasons=(Reason.SALARY,))
        return FilterResult(keep=True)

    return screen


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "jobs.db"
    conn = connect(path)
    repo = PostingRepository(conn)
    names = ["low", "top", "applied", "discarded", "unscored"]
    ids = {name: repo.save(job(n)).posting_id for n, name in enumerate(names)}
    # Same company, title and description as "discarded": an identical repost.
    ids["repost"] = repo.save(job(3, external_id="job-99", url="https://example.com/99")).posting_id
    repo.save_matches(
        (ids[name], score, {"variant": "A"})
        for name, score in [
            ("low", 55.0),
            ("top", 90.0),
            ("applied", 99.0),
            ("discarded", 80.0),
            ("repost", 80.0),
        ]
    )
    repo.set_status(ids["applied"], PostingStatus.APPLIED)
    repo.set_status(ids["discarded"], PostingStatus.DISCARDED)
    ids["closed"] = repo.save(job(5, expires_at=datetime(2026, 1, 1, tzinfo=UTC))).posting_id
    yield path, repo, ids
    conn.close()


def test_open_postings_are_ranked_and_handled_ones_only_counted(db):
    _, repo, ids = db
    data = panel.build_panel(repo, screen_out())
    assert [row.posting.id for row in data.visible()] == [ids["top"], ids["low"]]
    assert data.rows[0].details == {"variant": "A"}
    assert data.hidden == 4  # applied, discarded, the repost of the discarded one, closed
    assert data.unscored == 1
    with_unscored = data.visible(show_unscored=True)
    assert [row.posting.id for row in with_unscored][-1] == ids["unscored"]
    assert with_unscored[-1].score is None


def test_filters_apply_when_showing(db):
    _, repo, ids = db
    data = panel.build_panel(repo, screen_out("Python Developer 1"))  # the "top" posting
    assert [row.posting.id for row in data.visible()] == [ids["low"]]
    shown = data.visible(show_filtered=True)
    assert [row.posting.id for row in shown] == [ids["top"], ids["low"]]
    assert shown[0].screening.reasons == (Reason.SALARY,)
    assert data.filtered_out == 1


def test_a_decision_is_the_only_write(db):
    path, repo, ids = db
    panel.record_decision(path, ids["top"], PostingStatus.APPLIED)
    assert repo.get(ids["top"]).status is PostingStatus.APPLIED
    assert repo.history(ids["top"])[-1].status is PostingStatus.APPLIED
    assert repo.get_match(ids["top"]).score == 90.0
    with pytest.raises(ValueError, match="only records"):
        panel.record_decision(path, ids["low"], PostingStatus.NEW)


def test_missing_database_is_explained(tmp_path):
    with pytest.raises(panel.PanelError, match="No hay base de datos"):
        panel.load_panel(tmp_path / "missing.db", tmp_path / "config.yaml", None)


def test_salary_text():
    posting = job(1, salary_min=1500000, salary_max=2000000, currency="CLP", salary_period="month")
    assert panel.salary_text(posting) == "1.500.000–2.000.000 CLP/mes"
    assert panel.salary_text(job(2)) == ""


def test_panel_opens_only_on_this_computer_without_telemetry():
    command = streamlit_command(8501)
    assert command[command.index("--server.address") + 1] == HOST == "127.0.0.1"
    assert command[command.index("--browser.gatherUsageStats") + 1] == "false"
