"""Repository tests. All data here is fictitious."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from jobsearch.core.models import JobPosting, Modality, PostingStatus, SalaryPeriod
from jobsearch.db import PostingRepository, connect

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
