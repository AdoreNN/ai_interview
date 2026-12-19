import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text, update

from app.core.errors import Error
from app.db.session import SessionLocal, engine
from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.models.session_revision import SessionRevision
from app.services.jobs import claim_job, complete_job, enqueue_job, fail_job
from tests.test_sessions_v2 import create, sign_up

LEASE_FOR = timedelta(seconds=60)
EARLIER = datetime(2000, 1, 1, tzinfo=UTC)
LATER = datetime(2100, 1, 1, tzinfo=UTC)
ERROR = Error(code="dependency_unavailable", message="Retry later", trace_id="fixture")
RESULT = {"resource_type": "interview", "resource_id": "fixture", "href": "/fixture"}


@pytest.fixture
def session_id(client):
    user = sign_up(client, "jobs@example.com")
    response = create(client, user, "jobs-session")
    assert response.status_code == 201
    return uuid.UUID(response.json()["session_id"])


def enqueue(db, session_id, key="start", **options):
    return enqueue_job(
        db,
        session_id=session_id,
        job_type="start_interview",
        dedupe_key=key,
        payload=options.pop("payload", {"question": "first"}),
        **{"revision": 0, **options},
    )


def test_enqueue_deduplicates_and_can_rollback_with_session(session_id):
    with SessionLocal.begin() as db:
        initial = enqueue(db, session_id)
        replay = enqueue(db, session_id, payload={"question": "different"})
        assert initial.id == replay.id
        assert replay.payload == {"question": "first"}
        assert db.scalar(select(func.count()).select_from(Job)) == 1

    with SessionLocal() as db:
        original_title = db.get_one(InterviewSession, session_id).title
        db.get_one(InterviewSession, session_id).title = "To be rolled back"
        enqueue(db, session_id, "rolled-back")
        db.rollback()
    with SessionLocal() as db:
        assert db.get_one(InterviewSession, session_id).title == original_title
        assert db.scalar(select(func.count()).select_from(Job)) == 1


def test_claim_respects_schedule_and_reassigns_expired_lease(session_id):
    with SessionLocal.begin() as db:
        due = enqueue(db, session_id, "due", available_at=EARLIER).id
        enqueue(db, session_id, "future", available_at=LATER)
        first = claim_job(db, LEASE_FOR)
        assert first is not None and first.job_id == due
        assert first.revision == 0 and first.payload == {"question": "first"}

    with SessionLocal.begin() as db:
        assert claim_job(db, LEASE_FOR) is None
        db.execute(update(Job).where(Job.id == due).values(lease_expires_at=EARLIER))
        assert not complete_job(db, first, RESULT)
        assert not fail_job(db, first, ERROR, retry_at=EARLIER)
        second = claim_job(db, LEASE_FOR)
        assert second is not None and second.job_id == due and second.token != first.token

    with SessionLocal.begin() as db:
        assert not complete_job(db, first, RESULT)
        assert not fail_job(db, first, ERROR)
        assert complete_job(db, second, RESULT)
        assert not complete_job(db, second, RESULT)
        job = db.get_one(Job, due)
        assert job.status == "succeeded" and job.result == RESULT and job.attempts == 2
        assert job.lease_token is None and job.lease_expires_at is None


def test_retry_delay_and_terminal_attempt_budget(session_id):
    with SessionLocal.begin() as db:
        jid = enqueue(db, session_id, max_attempts=2).id
        first = claim_job(db, LEASE_FOR)
        assert first is not None
        assert fail_job(db, first, ERROR, retry_at=LATER)
        assert claim_job(db, LEASE_FOR) is None
        assert db.get_one(Job, jid).error is None

    with SessionLocal.begin() as db:
        db.execute(update(Job).where(Job.id == jid).values(available_at=EARLIER))
        second = claim_job(db, LEASE_FOR)
        assert second is not None and second.job_id == jid
        assert fail_job(db, second, ERROR, retry_at=EARLIER)
        assert claim_job(db, LEASE_FOR) is None
        failed = db.get_one(Job, jid)
        assert failed.status == "failed" and failed.attempts == 2
        assert failed.error == ERROR.model_dump() and failed.result is None


def test_expired_last_attempt_is_failed_and_next_job_is_claimed(session_id):
    with SessionLocal.begin() as db:
        expired = enqueue(db, session_id, "expires", available_at=EARLIER, max_attempts=1).id
        lease = claim_job(db, LEASE_FOR)
        assert lease is not None and lease.job_id == expired
        db.execute(update(Job).where(Job.id == expired).values(lease_expires_at=EARLIER))
        next_id = enqueue(db, session_id, "next").id

    with SessionLocal.begin() as db:
        next_lease = claim_job(db, LEASE_FOR)
        assert next_lease is not None and next_lease.job_id == next_id
        exhausted = db.get_one(Job, expired)
        assert exhausted.status == "failed" and exhausted.attempts == 1
        assert exhausted.error["code"] == "dependency_unavailable"
        assert not complete_job(db, lease, RESULT)


def test_current_lease_cannot_publish_obsolete_revision(session_id):
    with SessionLocal.begin() as db:
        jid = enqueue(db, session_id).id
        lease = claim_job(db, LEASE_FOR)
        assert lease is not None
        db.add(SessionRevision(session_id=session_id, revision=1, state={"status": "in_progress"}))

    with SessionLocal.begin() as db:
        assert not complete_job(db, lease, RESULT)
        job = db.get_one(Job, jid)
        assert job.status == "failed" and job.error["code"] == "conflict" and job.result is None


def test_job_without_revision_uses_its_resource_version(session_id):
    with SessionLocal.begin() as db:
        interview = db.get_one(InterviewSession, session_id)
        interview.resume_context = {"upload_version": 2}
        job = enqueue_job(
            db,
            session_id=session_id,
            job_type="parse_resume",
            dedupe_key="upload-1",
            payload={"upload_version": 1},
        )
        jid = job.id
        lease = claim_job(db, LEASE_FOR)
        assert lease is not None

    with SessionLocal.begin() as db:
        with pytest.raises(ValueError, match="resource version"):
            complete_job(db, lease, RESULT)

        def upload_is_current(job):
            session = db.get_one(InterviewSession, job.session_id)
            return job.payload["upload_version"] == session.resume_context["upload_version"]

        assert not complete_job(db, lease, RESULT, is_current=upload_is_current)
        job = db.get_one(Job, jid)
        assert job.status == "failed" and job.error["code"] == "conflict" and job.result is None


def test_workers_skip_uncommitted_claim_on_postgresql(session_id):
    if engine.dialect.name != "postgresql":
        pytest.skip("SKIP LOCKED requires PostgreSQL")
    with SessionLocal.begin() as db:
        first_id = enqueue(db, session_id, "first", available_at=EARLIER).id
        second_id = enqueue(db, session_id, "second").id

    with SessionLocal() as first, SessionLocal.begin() as second:
        lease = claim_job(first, LEASE_FOR)
        assert lease is not None and lease.job_id == first_id
        second.execute(text("SET LOCAL lock_timeout = '2s'"))
        another = claim_job(second, LEASE_FOR)
        assert another is not None and another.job_id == second_id
        first.rollback()
        # The first transaction never published its claim.
        recovered = claim_job(second, LEASE_FOR)
        assert recovered is not None and recovered.job_id == first_id
        assert second.get_one(Job, first_id).attempts == 1
