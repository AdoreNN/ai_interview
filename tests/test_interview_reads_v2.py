import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.errors import Error
from app.db.session import SessionLocal, engine
from app.main import app
from app.models.attempt import AttemptReservation
from app.models.interview_session import InterviewSession, SessionStatus
from app.models.job import Job
from app.models.session_revision import SessionRevision
from app.services.interview_state import current_interview, save_interview
from app.services.jobs import claim_job, complete_job, enqueue_job, fail_job
from tests.test_auth_v2 import AUTH, CREDENTIALS, FIXTURES, check_error
from tests.test_interviews_v2 import START_KEY, TURN_KEY, open_started_question, post
from tests.test_interviews_v2 import owner as owner
from tests.test_interviews_v2 import session_id as session_id
from tests.test_sessions import auth
from tests.test_sessions_v2 import sign_up

LEASE = timedelta(seconds=60)
EARLIER = datetime(2000, 1, 1, tzinfo=UTC)
ERROR = Error.model_validate(FIXTURES["job-failure"]["error"])


def interview_url(sid):
    return f"/api/v2/sessions/{sid}/interview"


def test_read_job_uses_current_status_and_fences_internal_and_foreign_jobs(
    client, owner, session_id
):
    start = post(client, owner, session_id, "start", START_KEY).json()
    job_url = f"/api/v2/jobs/{start['job_id']}"
    other = sign_up(client, "outside@example.com")
    assert client.get(job_url, headers=owner).json() == start
    for url in (job_url, interview_url(session_id)):
        check_error(client.get(url), 401, "unauthenticated")
        check_error(client.get(url, headers=other), 404, "not_found")
    check_error(client.get(f"/api/v2/jobs/{uuid.uuid4()}", headers=owner), 404, "not_found")

    with SessionLocal.begin() as db:
        internal_id = enqueue_job(
            db,
            session_id=session_id,
            job_type="timeout_question",
            dedupe_key="internal-only",
            payload={},
            revision=1,
        ).id
        lease = claim_job(db, LEASE, job_types=["start_interview"])
    assert lease is not None
    check_error(client.get(f"/api/v2/jobs/{internal_id}", headers=owner), 404, "not_found")

    active = client.get(job_url, headers=owner).json()
    assert active == {**start, "status": "running"}
    result = {
        **FIXTURES["finished-job-resource"]["result"],
        "resource_id": str(session_id),
        "href": interview_url(session_id),
    }
    with SessionLocal.begin() as db:
        assert complete_job(db, lease, result)
    assert client.get(job_url, headers=owner).json() == {
        **active,
        "status": "succeeded",
        "result": result,
    }


def test_session_recovers_selected_context_in_a_new_browser(client, owner, session_id):
    resume_version_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        session = db.get_one(InterviewSession, session_id)
        old = enqueue_job(
            db, session_id=session_id, job_type="parse_resume", dedupe_key="old", payload={}
        )
        resume = enqueue_job(
            db, session_id=session_id, job_type="parse_resume", dedupe_key="current", payload={}
        )
        portfolio = enqueue_job(
            db,
            session_id=session_id,
            job_type="analyze_portfolio",
            dedupe_key="portfolio",
            payload={},
        )
        session.resume_context = {
            "resume_job_id": str(resume.id),
            "portfolio_job_id": str(portfolio.id),
            "resume_version_id": str(resume_version_id),
            "resume": {
                "skills": ["SQL"],
                "experience_years": {},
                "suggested_questions": [],
                "private_pdf_text": "internal only",
            },
            "portfolio": FIXTURES["portfolio-source"],
        }
        assert old.id != resume.id
        resume_id, portfolio_id = resume.id, portfolio.id
        resume.status = "running"
        resume.lease_expires_at = datetime.now(UTC) + LEASE
        resume.lease_token = uuid.uuid4()

    url = f"/api/v2/sessions/{session_id}"
    with TestClient(app) as new_browser:
        login = new_browser.post(
            f"{AUTH}/sign-in", json={**CREDENTIALS, "email": "interview-v2@example.com"}
        )
        assert login.status_code == 200
        headers = auth(login.json()["access_token"])
        recovering = new_browser.get(url, headers=headers).json()
        assert recovering.keys() == FIXTURES["context-recovery"].keys()
        assert recovering["resume_job"] == {"job_id": str(resume_id), "status": "running"}
        assert recovering["portfolio_job"] == {"job_id": str(portfolio_id), "status": "queued"}
        assert (
            recovering["resume"]
            is recovering["portfolio"]
            is recovering["resume_version_id"]
            is None
        )

        with SessionLocal.begin() as db:
            resume = db.get_one(Job, resume_id)
            resume.status, resume.lease_expires_at, resume.lease_token = "succeeded", None, None
            resume.result = {
                "resource_type": "session",
                "resource_id": str(session_id),
                "href": url,
            }
            portfolio = db.get_one(Job, portfolio_id)
            portfolio.status, portfolio.error = "failed", ERROR.model_dump()
        ready = new_browser.get(url, headers=headers).json()
        assert ready["resume_job"]["status"] == "succeeded"
        assert ready["resume"] == {
            "skills": ["SQL"],
            "experience_years": {},
            "suggested_questions": [],
        }
        assert ready["resume_version_id"] == str(resume_version_id)
        assert ready["portfolio_job"]["status"] == "failed" and ready["portfolio"] is None
        failure = new_browser.get(f"/api/v2/jobs/{portfolio_id}", headers=headers).json()
        assert failure["error"] == FIXTURES["job-failure"]["error"]


def test_interview_recovers_deadline_steps_and_latest_jobs(client, owner, session_id):
    example = FIXTURES["interview-active"]
    question_id = uuid.UUID(example["question"]["question_id"])
    with SessionLocal.begin() as db:
        session = db.get_one(InterviewSession, session_id)
        session.status = SessionStatus.IN_PROGRESS
        transcript = enqueue_job(
            db,
            session_id=session_id,
            job_type="transcribe",
            dedupe_key="transcript",
            payload={},
        )
        report = enqueue_job(
            db,
            session_id=session_id,
            job_type="finalize_report",
            dedupe_key="report",
            payload={},
        )
        lease = claim_job(db, LEASE, job_types=["transcribe"])
        assert lease is not None
        assert fail_job(db, lease, ERROR)
        transcript_id, report_id = str(transcript.id), str(report.id)
        db.add(
            SessionRevision(
                session_id=session_id,
                revision=example["revision"],
                state={
                    **example,
                    "report_job_id": report_id,
                    "transcription_job": {
                        "job_id": transcript_id,
                        "status": "queued",
                        "question_id": str(question_id),
                    },
                },
            )
        )

    response = client.get(interview_url(session_id), headers=owner)
    assert response.status_code == 200
    assert response.json() == {
        **example,
        "session_id": str(session_id),
        "report_job_id": report_id,
        "report_status": "pending",
        "transcription_job": {
            "job_id": transcript_id,
            "status": "failed",
            "question_id": str(question_id),
        },
    }
    with SessionLocal.begin() as db:
        report = db.get_one(Job, uuid.UUID(report_id))
        report.status, report.error = "failed", ERROR.model_dump()
    updated = client.get(interview_url(session_id), headers=owner).json()
    assert updated["report_status"] == "failed" and updated["report_job_id"] == report_id
    assert updated["status"] == "in_progress" and updated["question"] == example["question"]


def test_terminal_turn_failure_compensates_spent_attempt_and_exposes_reason(
    client,
    owner,
    session_id,
    monkeypatch,
):
    _, answer = open_started_question(client, owner, session_id, monkeypatch)
    response = post(client, owner, session_id, "turns", TURN_KEY, json=answer)
    turn = response.json()
    url = interview_url(session_id)
    with SessionLocal.begin() as db:
        lease = claim_job(db, LEASE, job_types=["advance_interview"])
        assert lease is not None
    before = client.get(url, headers=owner).json()
    assert before["turn_job"] == {"job_id": turn["job_id"], "status": "running"}
    with SessionLocal.begin() as db:
        assert fail_job(db, lease, ERROR)
        assert not fail_job(db, lease, ERROR)
        assert db.get_one(AttemptReservation, session_id).status == "compensated"

    result = client.get(url, headers=owner).json()
    assert result.keys() == FIXTURES["turn-failure-recovery"].keys()
    assert result == {
        **before,
        "revision": before["revision"] + 1,
        "status": "failed",
        "question": None,
        "turn_job": {"job_id": turn["job_id"], "status": "failed"},
    }
    assert (
        client.get(f"/api/v2/jobs/{turn['job_id']}", headers=owner).json()["error"]
        == ERROR.model_dump()
    )
    assert client.get(f"/api/v2/sessions/{session_id}", headers=owner).json()["status"] == "failed"
    assert client.get("/api/v2/billing/entitlements", headers=owner).json()["free_available"]


def test_expired_last_start_lease_releases_reserved_attempt(client, owner, session_id):
    started = post(client, owner, session_id, "start", START_KEY).json()
    with SessionLocal.begin() as db:
        job = db.get_one(Job, uuid.UUID(started["job_id"]))
        job.max_attempts = 1
        db.flush()
        assert claim_job(db, LEASE) is not None
        job.lease_expires_at = EARLIER
    with SessionLocal.begin() as db:
        assert claim_job(db, LEASE) is None
        assert db.get_one(AttemptReservation, session_id).status == "released"
    failed = client.get(interview_url(session_id), headers=owner).json()
    assert failed["status"] == "failed" and failed["question"] is None
    assert failed["turn_job"] == {"job_id": started["job_id"], "status": "failed"}


def test_failure_from_old_revision_does_not_close_current_interview(
    client,
    owner,
    session_id,
    monkeypatch,
):
    question, _ = open_started_question(client, owner, session_id, monkeypatch)
    with SessionLocal.begin() as db:
        outdated = claim_job(db, LEASE, job_types=["start_interview"])
        assert outdated is not None
        assert fail_job(db, outdated, ERROR)
        assert db.get_one(AttemptReservation, session_id).status == "reserved"
    resumed = client.get(interview_url(session_id), headers=owner).json()
    assert resumed["question"] == question.model_dump(mode="json")
    assert resumed["status"] == "in_progress"


def test_report_failure_keeps_completed_interview_and_spent_attempt(
    client,
    owner,
    session_id,
    monkeypatch,
):
    _, answer = open_started_question(client, owner, session_id, monkeypatch)
    assert post(client, owner, session_id, "turns", TURN_KEY, json=answer).status_code == 202
    with SessionLocal.begin() as db:
        session = db.get_one(InterviewSession, session_id)
        state = current_interview(db, session)
        report = enqueue_job(
            db,
            session_id=session_id,
            job_type="finalize_report",
            dedupe_key="report",
            payload={},
            revision=state.revision + 1,
        )
        report_id = str(report.id)
        save_interview(
            db,
            session,
            state.model_copy(
                update={
                    "status": "completed",
                    "revision": state.revision + 1,
                    "report_job_id": report.id,
                }
            ),
        )
        lease = claim_job(db, LEASE, job_types=["finalize_report"])
        assert lease is not None
        assert fail_job(db, lease, ERROR)
        assert db.get_one(AttemptReservation, session_id).status == "spent"

    result = client.get(interview_url(session_id), headers=owner).json()
    assert result["status"] == "completed" and result["report_status"] == "failed"
    assert result["report_job_id"] == report_id
    assert not client.get("/api/v2/billing/entitlements", headers=owner).json()["free_available"]


def test_exhausted_claim_skips_locked_session_on_postgresql(client, owner, session_id):
    if engine.dialect.name != "postgresql":
        pytest.skip("SKIP LOCKED requires PostgreSQL")
    started = post(client, owner, session_id, "start", START_KEY).json()
    with SessionLocal.begin() as db:
        job = db.get_one(Job, uuid.UUID(started["job_id"]))
        job.max_attempts = 1
        job.available_at = EARLIER
        db.flush()
        assert claim_job(db, LEASE) is not None
        job.lease_expires_at = EARLIER
        other = enqueue_job(
            db,
            session_id=session_id,
            job_type="parse_resume",
            dedupe_key="separate",
            payload={},
        ).id

    with SessionLocal.begin() as locked, SessionLocal.begin() as worker:
        locked.scalar(
            select(InterviewSession.id).where(InterviewSession.id == session_id).with_for_update()
        )
        worker.execute(text("SET LOCAL lock_timeout = '2s'"))
        lease = claim_job(worker, LEASE)
        assert lease is not None and lease.job_id == other
        assert worker.get_one(Job, uuid.UUID(started["job_id"])).status == "running"

    with SessionLocal.begin() as db:
        assert claim_job(db, LEASE) is None
    assert client.get(interview_url(session_id), headers=owner).json()["status"] == "failed"
