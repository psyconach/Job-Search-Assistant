"""Repository tests. All data here is fictitious."""

import re
import sqlite3
from datetime import UTC, datetime, timedelta, timezone

import pytest

from jobsearch.core.models import JobPosting, Modality, PostingStatus, SalaryPeriod
from jobsearch.db import PostingRepository, connect
from jobsearch.db.schema import SCHEMA, SCHEMA_VERSION

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "nested" / "test.db")
    yield PostingRepository(conn)
    conn.close()


def make_posting(**overrides) -> JobPosting:
    data = {
        "source": "getonboard",
        "external_id": "abc-123",
        "url": "https://jobs.example.com/abc-123?utm_source=feed",
        "title": "Desarrollador Backend Python",
        "company": "Acme SpA",
        "description": "Build APIs with FastAPI.",
        "location": "Santiago, Chile",
        "modality": Modality.REMOTE,
        "salary_min": 1_800_000,
        "salary_max": 2_200_000,
        "currency": "clp",
        "salary_period": SalaryPeriod.MONTH,
        "skills": ["python", "fastapi", "postgresql"],
        "language": "es",
        "published_at": T0 - timedelta(days=1),
        "fetched_at": T0,
    }
    data.update(overrides)
    return JobPosting(**data)


# CA-01 ---------------------------------------------------------------------


def test_save_and_get_round_trip(repo):
    posting = make_posting()
    result = repo.save(posting)
    assert result.created

    stored = repo.get(result.posting_id)
    assert stored is not None
    assert stored.model_dump(include=set(JobPosting.model_fields)) == posting.model_dump()
    assert stored.currency == "CLP"
    assert stored.status is PostingStatus.NEW
    assert stored.first_seen_at == T0
    assert stored.possible_duplicate_of is None


def test_round_trip_with_only_required_fields(repo):
    posting = JobPosting(
        source="remoteok", url="https://remote.example.com/1", title="Dev", company="X"
    )
    stored = repo.get(repo.save(posting).posting_id)
    assert stored.model_dump(include=set(JobPosting.model_fields)) == posting.model_dump()


def test_get_missing_returns_none(repo):
    assert repo.get(999) is None


def test_database_file_is_created_with_parent_folders(tmp_path):
    path = tmp_path / "a" / "b" / "jobs.db"
    connect(path).close()
    assert path.exists()


# CA-02 ---------------------------------------------------------------------


def test_same_source_and_external_id_is_not_duplicated(repo):
    first = repo.save(make_posting())
    later = T0 + timedelta(hours=6)
    second = repo.save(make_posting(fetched_at=later, url="https://jobs.example.com/moved"))

    assert not second.created
    assert second.posting_id == first.posting_id
    stored = repo.get(first.posting_id)
    assert stored.fetched_at == later
    assert stored.first_seen_at == T0
    assert repo.conn.execute("SELECT COUNT(*) FROM postings").fetchone()[0] == 1


def test_same_source_and_canonical_url_is_not_duplicated(repo):
    first = repo.save(make_posting(external_id=None))
    second = repo.save(
        make_posting(
            external_id=None,
            url="https://JOBS.example.com/abc-123/?utm_campaign=mail#top",
            fetched_at=T0 + timedelta(days=1),
        )
    )
    assert not second.created
    assert second.posting_id == first.posting_id
    assert repo.get(first.posting_id).fetched_at == T0 + timedelta(days=1)


def test_different_external_id_same_source_is_a_new_posting(repo):
    repo.save(make_posting())
    other = repo.save(make_posting(external_id="xyz-999", url="https://jobs.example.com/xyz"))
    assert other.created


# CA-03 ---------------------------------------------------------------------


def test_cross_source_same_company_and_title_is_flagged(repo):
    original = repo.save(make_posting())
    copy = repo.save(
        make_posting(
            source="linkedin-alert",
            external_id="li-1",
            url="https://www.linkedin.example/jobs/1",
            title="DESARROLLADOR  BACKEND – Python",
            company="ACME S.p.A.",
        )
    )
    assert copy.created
    assert copy.possible_duplicate_of == original.posting_id
    assert repo.get(copy.posting_id).possible_duplicate_of == original.posting_id
    assert [p.id for p in repo.possible_duplicates(original.posting_id)] == [copy.posting_id]


def test_cross_source_different_title_is_not_flagged(repo):
    repo.save(make_posting())
    other = repo.save(
        make_posting(
            source="remoteok",
            external_id="r-1",
            url="https://remote.example.com/r-1",
            title="Desarrollador Frontend React",
        )
    )
    assert other.possible_duplicate_of is None


# CA-04 ---------------------------------------------------------------------


def test_status_change_creates_dated_event_and_history(repo):
    posting_id = repo.save(make_posting()).posting_id
    applied_at = T0 + timedelta(days=2)
    interview_at = T0 + timedelta(days=9)

    event = repo.set_status(posting_id, PostingStatus.APPLIED, at=applied_at, note="CV variant B")
    repo.set_status(posting_id, PostingStatus.INTERVIEW, at=interview_at)

    assert event.occurred_at == applied_at
    assert repo.get(posting_id).status is PostingStatus.INTERVIEW
    history = repo.history(posting_id)
    assert [(e.status, e.occurred_at) for e in history] == [
        (PostingStatus.NEW, T0),
        (PostingStatus.APPLIED, applied_at),
        (PostingStatus.INTERVIEW, interview_at),
    ]
    assert history[1].note == "CV variant B"


def test_status_change_defaults_to_now(repo):
    posting_id = repo.save(make_posting()).posting_id
    before = datetime.now(UTC)
    event = repo.set_status(posting_id, PostingStatus.DISCARDED)
    assert event.occurred_at >= before
    assert repo.history(posting_id)[-1].occurred_at == event.occurred_at


def test_history_is_ordered_by_instant_across_time_zones(repo):
    posting_id = repo.save(make_posting()).posting_id
    chile = timezone(timedelta(hours=-3))
    # 10:00 in Chile is 13:00 UTC, so it happens after the 12:30 UTC event.
    repo.set_status(
        posting_id, PostingStatus.RESPONSE, at=datetime(2026, 12, 2, 10, 0, tzinfo=chile)
    )
    repo.set_status(posting_id, PostingStatus.APPLIED, at=datetime(2026, 12, 2, 12, 30, tzinfo=UTC))
    statuses = [e.status for e in repo.history(posting_id)]
    assert statuses == [PostingStatus.NEW, PostingStatus.APPLIED, PostingStatus.RESPONSE]


def test_status_change_on_missing_posting_raises(repo):
    with pytest.raises(LookupError):
        repo.set_status(42, PostingStatus.APPLIED)


# Reposts in the same source (D-06) -------------------------------------------


def repost(n: int, **overrides) -> JobPosting:
    data = {
        "external_id": f"abc-repost-{n}",
        "url": f"https://jobs.example.com/abc-repost-{n}",
        "fetched_at": T0 + timedelta(days=30 * n),
    }
    data.update(overrides)
    return make_posting(**data)


def test_identical_repost_is_linked_to_original(repo):
    original = repo.save(make_posting())
    # Same content; only case, accents, spacing and legal suffix differ.
    again = repo.save(
        repost(
            1,
            title="DESARROLLADOR  backend python",
            company="ACME S.p.A.",
            description="build APIs with FastAPI",
        )
    )
    assert again.created
    assert again.posting_id != original.posting_id
    assert again.reposted_from == original.posting_id
    assert repo.get(again.posting_id).reposted_from == original.posting_id
    assert [p.id for p in repo.reposts(original.posting_id)] == [again.posting_id]
    assert repo.history(again.posting_id)[0].note == (
        f"identical repost of posting {original.posting_id}"
    )


def test_identical_repost_of_handled_posting_is_flagged_as_handled(repo):
    original = repo.save(make_posting())
    repo.set_status(original.posting_id, PostingStatus.APPLIED, at=T0 + timedelta(days=1))
    again = repo.save(repost(1))

    assert repo.original_status(again.posting_id) is PostingStatus.APPLIED
    assert repo.is_already_handled(again.posting_id)
    assert not repo.is_already_handled(original.posting_id)


def test_identical_repost_of_untouched_posting_is_not_handled(repo):
    original = repo.save(make_posting())
    again = repo.save(repost(1))
    assert repo.original_status(again.posting_id) is PostingStatus.NEW
    assert not repo.is_already_handled(again.posting_id)
    assert original.posting_id != again.posting_id


def test_repost_chain_points_to_first_posting(repo):
    original = repo.save(make_posting())
    repo.save(repost(1))
    third = repo.save(repost(2))
    assert third.reposted_from == original.posting_id


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Desarrollador Backend Python Senior"},
        {"description": "Build APIs with FastAPI and lead a team of two."},
    ],
)
def test_repost_with_changed_role_or_description_is_a_new_posting(repo, change):
    original = repo.save(make_posting())
    repo.set_status(original.posting_id, PostingStatus.APPLIED, at=T0 + timedelta(days=1))
    again = repo.save(repost(1, **change))

    assert again.created
    assert again.reposted_from is None
    assert not repo.is_already_handled(again.posting_id)


def test_identical_content_in_another_source_is_not_a_repost(repo):
    repo.save(make_posting())
    other = repo.save(
        make_posting(source="remoteok", external_id="r-1", url="https://remote.example.com/r-1")
    )
    assert other.reposted_from is None
    assert other.possible_duplicate_of is not None


# Repost tracking and auto-reject suspicion (D-06) ----------------------------


def test_refetch_counts_times_seen_and_last_seen(repo):
    first = repo.save(make_posting())
    repo.save(make_posting(fetched_at=T0 + timedelta(hours=6)))
    repo.save(make_posting(fetched_at=T0 + timedelta(hours=12)))
    stored = repo.get(first.posting_id)
    assert stored.times_seen == 3
    assert stored.first_seen_at == T0
    assert stored.fetched_at == T0 + timedelta(hours=12)


def test_repost_stats_summarize_the_chain(repo):
    original = repo.save(make_posting())
    repo.save(make_posting(fetched_at=T0 + timedelta(hours=1)))  # same posting seen again
    repo.save(repost(1))
    last = repo.save(repost(2))

    stats = repo.repost_stats(last.posting_id)  # any id in the chain works
    assert stats.original_id == original.posting_id
    assert stats.first_seen_at == T0
    assert stats.last_seen_at == T0 + timedelta(days=60)
    assert stats.repost_count == 2
    assert stats.times_seen == 4
    assert not stats.suspected_auto_reject
    assert repo.repost_stats(original.posting_id) == stats


def test_repost_stats_unknown_posting_returns_none(repo):
    assert repo.repost_stats(404) is None


def _repost_at(n: int, at: datetime) -> JobPosting:
    return make_posting(
        external_id=f"burst-{n}", url=f"https://jobs.example.com/burst-{n}", fetched_at=at
    )


def test_more_than_five_reposts_in_a_week_is_suspected_auto_reject(repo):
    original = repo.save(make_posting())
    for n in range(6):
        repo.save(_repost_at(n, T0 + timedelta(days=1 + n)))  # 6 reposts in 6 days

    stats = repo.repost_stats(original.posting_id)
    assert stats.repost_count == 6
    assert stats.suspected_auto_reject
    assert [s.original_id for s in repo.suspected_auto_reject()] == [original.posting_id]


def test_five_reposts_in_a_week_is_not_suspected(repo):
    original = repo.save(make_posting())
    for n in range(5):
        repo.save(_repost_at(n, T0 + timedelta(days=1 + n)))
    assert not repo.repost_stats(original.posting_id).suspected_auto_reject
    assert repo.suspected_auto_reject() == []


def test_six_reposts_spread_over_more_than_a_week_is_not_suspected(repo):
    original = repo.save(make_posting())
    for n in range(6):
        repo.save(_repost_at(n, T0 + timedelta(days=2 * n)))  # spans 10 days
    assert not repo.repost_stats(original.posting_id).suspected_auto_reject


# Matches (JOB-008) -----------------------------------------------------------


def test_save_matches_keeps_one_row_per_posting(repo):
    posting_id = repo.save(make_posting()).posting_id
    assert repo.save_matches([(posting_id, 70.0, {"variant": "A"})], at=T0) == 1
    stored = repo.get_match(posting_id)
    assert stored is not None
    assert (stored.score, stored.details, stored.computed_at) == (70.0, {"variant": "A"}, T0)

    repo.save_matches([(posting_id, 82.5, {"variant": "E", "reason": "título"})])
    rows = repo.conn.execute("SELECT COUNT(*) FROM matches WHERE posting_id = ?", (posting_id,))
    assert rows.fetchone()[0] == 1
    assert repo.get_match(posting_id).details == {"variant": "E", "reason": "título"}


def test_save_matches_without_score_clears_the_old_one(repo):
    posting_id = repo.save(make_posting()).posting_id
    repo.save_matches([(posting_id, 70.0, {})])
    assert repo.save_matches([(posting_id, None, {})]) == 0
    assert repo.get_match(posting_id) is None


def test_list_matches_best_first(repo):
    low = repo.save(make_posting()).posting_id
    high = repo.save(
        make_posting(external_id="xyz-9", url="https://jobs.example.com/xyz-9", title="Data")
    ).posting_id
    repo.save_matches([(low, 61.0, {}), (high, 90.0, {})])
    assert [match.posting_id for match in repo.list_matches()] == [high, low]


def test_matches_are_deleted_with_their_posting(repo):
    posting_id = repo.save(make_posting()).posting_id
    repo.save_matches([(posting_id, 70.0, {})])
    with repo.conn:
        repo.conn.execute("DELETE FROM postings WHERE id = ?", (posting_id,))
    assert repo.list_matches() == []


# Schema migration ------------------------------------------------------------


def test_version_1_database_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(re.sub(r"^\s*(times_seen|expires_at) .*\n", "", SCHEMA, flags=re.MULTILINE))
    old.execute("PRAGMA user_version = 1")
    old.commit()
    assert "times_seen" not in {r[1] for r in old.execute("PRAGMA table_info(postings)")}
    old.close()

    conn = connect(path)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(postings)")}
    assert {"times_seen", "expires_at"} <= columns
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    conn.close()
