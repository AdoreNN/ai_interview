import uuid
from threading import Event

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app import worker
from app.db.session import SessionLocal, engine
from app.models.interview_session import InterviewSession, SessionStatus
from app.models.job import Job
from app.models.session_revision import SessionRevision
from app.services.jobs import enqueue_job
from app.worker import JobOutput, process_one
from tests.test_jobs import EARLIER
from tests.test_jobs import session_id as session_id

REPORT = {
    "stats": {"answered_questions": 1},
    "feedback": {
        "summary": "Уверенный ответ",
        "strengths": ["SQL"],
        "weaknesses": [],
        "recommendations": [],
    },
}


@pytest.fixture
def report_job(session_id):
    snapshot = {
        "session_id": str(session_id),
        "finished": True,
        "messages": [{"role": "user", "content": "Индекс ускорил запрос"}],
        "final_feedback": {"skill_averages": {"tech.sql": 8}},
    }
    with SessionLocal.begin() as db:
        session = db.get_one(InterviewSession, session_id)
        session.status = SessionStatus.COMPLETED
        session.interview_state = snapshot
        db.add(SessionRevision(session_id=session_id, revision=1, state=snapshot))
        return enqueue_job(
            db,
            session_id=session_id,
            job_type="finalize_report",
            dedupe_key="report-1",
            payload={"interview": snapshot},
            revision=1,
            max_attempts=2,
        ).id


def test_worker_retries_503_then_publishes_once(report_job, session_id, monkeypatch):
    codes = iter([503, 200])
    inputs = []

    def post(url, *, json, headers, timeout):
        assert engine.pool.checkedout() == 0
        with SessionLocal() as db:
            assert db.get_one(Job, report_job).status == "running"
        assert url.endswith("/v1/feedback") and timeout > 0
        assert headers["Authorization"].startswith("Bearer ")
        inputs.append(json)
        return httpx.Response(next(codes), json=REPORT, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.services.analyst.httpx.post", post)
    assert process_one()
    assert not process_one()
    with SessionLocal.begin() as db:
        job = db.get_one(Job, report_job)
        assert job.status == "queued" and job.attempts == 1
        assert job.result is None and job.lease_token is None
        job.available_at = EARLIER

    assert process_one()
    assert not process_one()
    assert inputs[0] == inputs[1]
    with SessionLocal() as db:
        job = db.get_one(Job, report_job)
        assert job.status == "succeeded" and job.attempts == 2 and job.error is None
        assert job.result == {
            "resource_type": "report",
            "resource_id": str(session_id),
            "href": f"/api/v2/sessions/{session_id}/report",
        }
        assert db.get_one(InterviewSession, session_id).interview_state["final_feedback"] == {
            "skill_averages": {"tech.sql": 8},
            "analyst": REPORT,
        }


@pytest.mark.parametrize(
    ("status", "attempts", "error_code"),
    [
        (422, 1, "invalid_request"),
        (503, 2, "dependency_unavailable"),
    ],
)
def test_failure_respects_retry_budget(
    report_job, session_id, monkeypatch, status, attempts, error_code
):
    def post(url, **_):
        return httpx.Response(
            status, json={"private": "do not persist"}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr("app.services.analyst.httpx.post", post)
    assert process_one()
    for _ in range(attempts - 1):
        with SessionLocal.begin() as db:
            job = db.get_one(Job, report_job)
            assert job.status == "queued"
            job.available_at = EARLIER
        assert process_one()
    assert not process_one()
    with SessionLocal() as db:
        job = db.get_one(Job, report_job)
        assert job.status == "failed" and job.attempts == attempts and job.result is None
        assert job.error["code"] == error_code and "do not persist" not in job.error["message"]
        assert (
            "analyst"
            not in db.get_one(InterviewSession, session_id).interview_state["final_feedback"]
        )


def test_invalid_snapshot_is_terminal_and_other_job_types_are_left_queued(
    report_job,
    session_id,
    monkeypatch,
):
    def post(*args, **kwargs):
        pytest.fail("An invalid snapshot must not be sent to the analyst")

    monkeypatch.setattr("app.services.analyst.httpx.post", post)
    with SessionLocal.begin() as db:
        db.get_one(Job, report_job).payload = {}
        other = enqueue_job(
            db,
            session_id=session_id,
            job_type="start_interview",
            dedupe_key="unhandled",
            payload={},
            available_at=EARLIER,
            revision=1,
        ).id
    assert process_one()
    assert not process_one()
    with SessionLocal() as db:
        assert db.get_one(Job, report_job).error["code"] == "invalid_request"
        assert db.get_one(Job, other).status == "queued" and db.get_one(Job, other).attempts == 0


@pytest.mark.parametrize("lease_expires", [False, True])
def test_worker_discards_result_after_revision_change_or_expiry(
    report_job,
    session_id,
    monkeypatch,
    lease_expires,
):
    def post(url, **_):
        with SessionLocal.begin() as db:
            if lease_expires:
                db.get_one(Job, report_job).lease_expires_at = EARLIER
            else:
                db.add(SessionRevision(session_id=session_id, revision=2, state={"updated": True}))
        return httpx.Response(200, json=REPORT, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.services.analyst.httpx.post", post)
    assert process_one()
    with SessionLocal() as db:
        job = db.get_one(Job, report_job)
        assert job.result is None
        if lease_expires:
            assert job.status == "running"
        else:
            assert job.status == "failed" and job.error["code"] == "conflict"
        assert (
            "analyst"
            not in db.get_one(InterviewSession, session_id).interview_state["final_feedback"]
        )


def test_new_upload_is_not_replaced_by_old_result(session_id):
    with SessionLocal.begin() as db:
        db.get_one(InterviewSession, session_id).resume_context = {"upload_version": 1}
        job_id = enqueue_job(
            db,
            session_id=session_id,
            job_type="parse_resume",
            dedupe_key="upload-1",
            payload={"upload_version": 1},
        ).id

    def parse(lease):
        with SessionLocal.begin() as db:
            db.get_one(InterviewSession, session_id).resume_context = {"upload_version": 2}

        def upload_is_current(db, job):
            session = db.get_one(InterviewSession, job.session_id)
            return session.resume_context["upload_version"] == lease.payload["upload_version"]

        def publish(_db):
            pytest.fail("Old data must not be published")

        return JobOutput(
            {
                "resource_type": "session",
                "resource_id": str(session_id),
                "href": f"/api/v2/sessions/{session_id}",
            },
            publish,
            upload_is_current,
        )

    assert process_one({"parse_resume": parse})
    with SessionLocal() as db:
        assert db.get_one(InterviewSession, session_id).resume_context == {"upload_version": 2}
        job = db.get_one(Job, job_id)
        assert job.status == "failed" and job.result is None
        assert job.payload == {"upload_version": 1}


def test_publication_rolls_back_job_and_resource_together(report_job, session_id):
    def handler(_lease):
        def publish(db):
            db.get_one(InterviewSession, session_id).interview_state = {"partially_written": True}
            db.flush()
            raise RuntimeError("Publication failed")

        return JobOutput({"id": str(uuid.uuid4())}, publish)

    with pytest.raises(RuntimeError, match="Publication failed"):
        process_one({"finalize_report": handler})
    with SessionLocal() as db:
        job = db.get_one(Job, report_job)
        assert job.status == "running" and job.result is None
        assert db.get_one(InterviewSession, session_id).interview_state["finished"]


def test_worker_loop_recovers_from_database_error(monkeypatch):
    stop = Event()
    calls = []
    warnings = []

    def step():
        calls.append(True)
        if len(calls) == 1:
            raise OperationalError("private query", {}, RuntimeError("offline"))
        stop.set()
        return True

    monkeypatch.setattr(stop, "wait", lambda _seconds: None)
    monkeypatch.setattr(worker, "Event", lambda: stop)
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr(worker, "process_one", step)
    monkeypatch.setattr(worker.logger, "warning", lambda fmt, *args: warnings.append(fmt % args))
    worker.main()

    assert len(calls) == 2
    assert warnings == ["database_error=OperationalError"]
