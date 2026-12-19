import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.session import SessionLocal, engine
from app.main import app
from app.models.attempt import AttemptReservation
from app.models.interview_session import InterviewSession, SessionStatus
from app.models.job import Job
from app.models.session_revision import SessionRevision
from app.schemas.interview_v2 import Interview
from app.services.interviews_v2 import open_question
from app.services.jobs import claim_job, enqueue_job
from app.worker import expire_question, process_one
from tests.test_auth_v2 import FIXTURES, check_error
from tests.test_sessions_v2 import PAYLOAD, create, sign_up

START_KEY = "start-v2-interview"
TURN_KEY = "submit-v2-answer"


@pytest.fixture
def owner(client):
    return sign_up(client, "interview-v2@example.com")


def create_session(client, owner, key, mode="standard"):
    response = create(client, owner, key, {**PAYLOAD, "mode": mode})
    assert response.status_code == 201
    return uuid.UUID(response.json()["session_id"])


@pytest.fixture
def session_id(client, owner):
    return create_session(client, owner, "new-interview-session")


def post(client, owner, sid, operation, key, json=None):
    return client.post(
        f"/api/v2/sessions/{sid}/interview/{operation}",
        headers={**owner, "Idempotency-Key": key},
        json=json,
    )


def current(sid):
    with SessionLocal() as db:
        row = db.scalars(
            select(SessionRevision)
            .where(SessionRevision.session_id == sid)
            .order_by(SessionRevision.revision.desc())
            .limit(1)
        ).one()
        return Interview.model_validate({**row.state, "session_id": sid, "revision": row.revision})


def open_started_question(client, owner, sid, monkeypatch, *, expired=False):
    started = post(client, owner, sid, "start", START_KEY)
    assert started.status_code == 202
    example = FIXTURES["interview-active"]["question"]
    with monkeypatch.context() as clock, SessionLocal.begin() as db:
        if expired:
            clock.setattr(
                "app.services.interviews_v2._now", lambda _: datetime(2000, 1, 1, tzinfo=UTC)
            )
        question = open_question(
            db,
            sid,
            stage=example["stage"],
            topic=example["topic"],
            prompt=example["prompt"],
            source_ids=[uuid.UUID(s) for s in example["source_ids"]],
        )
    payload = {**FIXTURES["interview-answer"], "question_id": str(question.question_id)}
    return question, payload


def test_start_reserves_and_replays_original_job(client, owner, session_id):
    start = post(client, owner, session_id, "start", START_KEY)
    assert start.status_code == 202
    job = start.json()
    assert job == {
        **FIXTURES["startInterview-queued"],
        "job_id": job["job_id"],
        "session_id": str(session_id),
    }
    with SessionLocal.begin() as db:
        reservation = db.get_one(AttemptReservation, session_id)
        stored = db.get_one(Job, uuid.UUID(job["job_id"]))
        assert reservation.status == "reserved" and reservation.source == "free"
        assert stored.revision == 1 and stored.payload["context"] == {}
        assert claim_job(db, timedelta(seconds=120)).job_id == stored.id

    replay = post(client, owner, session_id, "start", START_KEY, json={})
    assert replay.status_code == 202 and replay.json() == job
    check_error(post(client, owner, session_id, "start", "a-different-key"), 409, "conflict")
    other = create_session(client, owner, "second-start-session")
    check_error(post(client, owner, other, "start", START_KEY), 409, "conflict")
    check_error(
        post(client, owner, other, "start", "unfunded-start"),
        402,
        FIXTURES["no-interview-credit"]["code"],
    )
    assert current(other).status == "created"
    with SessionLocal() as db:
        assert db.get(AttemptReservation, other) is None
        assert db.scalar(select(func.count()).select_from(Job)) == 1


@pytest.mark.parametrize(
    ("mode", "kind", "job_type"),
    [
        ("standard", "resume", "parse_resume"),
        ("portfolio_defense", "portfolio", "analyze_portfolio"),
    ],
)
def test_start_checks_only_selected_context(client, owner, mode, kind, job_type):
    sid = create_session(client, owner, "context-session", mode=mode)
    if mode == "portfolio_defense":
        check_error(post(client, owner, sid, "start", START_KEY), 409, "conflict")
    with SessionLocal.begin() as db:
        enqueue_job(db, session_id=sid, job_type=job_type, dedupe_key="older", payload={})
        job = enqueue_job(db, session_id=sid, job_type=job_type, dedupe_key="selected", payload={})
        db.get_one(InterviewSession, sid).resume_context = {f"{kind}_job_id": str(job.id)}
        job_id = job.id
    check_error(post(client, owner, sid, "start", START_KEY), 409, "conflict")
    with SessionLocal.begin() as db:
        assert db.get(AttemptReservation, sid) is None
        selected = db.get_one(Job, job_id)
        session = db.get_one(InterviewSession, sid)
        if mode == "standard":
            selected.status = "failed"
        else:
            selected.status = "succeeded"
            session.resume_context = {
                **session.resume_context,
                "portfolio": FIXTURES["portfolio-source"],
            }
    result = post(client, owner, sid, "start", START_KEY)
    assert result.status_code == 202
    with SessionLocal() as db:
        context = db.get_one(Job, uuid.UUID(result.json()["job_id"])).payload["context"]
        assert context == (
            {} if mode == "standard" else {"portfolio": FIXTURES["portfolio-source"]}
        )


def test_queue_error_rolls_back_start_and_key(client, owner, session_id, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("queue unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("app.services.interviews_v2.enqueue_job", fail)
        with pytest.raises(RuntimeError, match="queue unavailable"):
            post(client, owner, session_id, "start", START_KEY)
    with SessionLocal() as db:
        assert db.get(AttemptReservation, session_id) is None
        assert db.scalar(select(func.count()).select_from(Job)) == 0
    assert current(session_id).status == "created"
    assert post(client, owner, session_id, "start", START_KEY).status_code == 202


def test_answer_records_one_charge_and_fences_old_timeout(client, owner, session_id, monkeypatch):
    question, answer = open_started_question(client, owner, session_id, monkeypatch)
    assert question.deadline_at - question.opened_at == timedelta(
        seconds=PAYLOAD["answer_limit_seconds"]
    )
    response = post(client, owner, session_id, "turns", TURN_KEY, json=answer)
    assert response.status_code == 202
    job = response.json()
    assert job == {**FIXTURES["queued-job"], "job_id": job["job_id"], "session_id": str(session_id)}
    replay = post(client, owner, session_id, "turns", TURN_KEY, json=answer)
    assert replay.status_code == 202 and replay.json() == job
    check_error(
        post(client, owner, session_id, "turns", TURN_KEY, json={**answer, "answer": "Другой"}),
        409,
        "conflict",
    )
    check_error(
        post(client, owner, session_id, "turns", "another-answer", json=answer), 409, "conflict"
    )
    state = current(session_id)
    assert len(state.turns) == 1 and state.question is None
    with SessionLocal.begin() as db:
        reservation = db.get_one(AttemptReservation, session_id)
        assert reservation.status == "spent" and reservation.charge_kind == "answer"
        assert reservation.charge_event_id == state.turns[0].answer_message_id
        timeout = db.scalars(select(Job).where(Job.job_type == "timeout_question")).one()
        assert timeout.available_at == question.deadline_at
        timeout.available_at = datetime(2000, 1, 1, tzinfo=UTC)
    assert process_one()
    assert current(session_id) == state


def test_expired_answer_is_rejected_and_worker_records_timeout(
    client, owner, session_id, monkeypatch
):
    _, answer = open_started_question(client, owner, session_id, monkeypatch, expired=True)
    for worker_ran in (False, True):
        if worker_ran:
            assert process_one({"timeout_question": expire_question})
        check_error(
            post(client, owner, session_id, "turns", TURN_KEY, json=answer),
            409,
            FIXTURES["deadline-conflict"]["code"],
        )
    assert not process_one({"timeout_question": expire_question})
    state = current(session_id)
    assert len(state.turns) == 1 and state.turns[0].response_kind == "timeout"
    assert state.turns[0].answer is None and state.turns[0].score is None
    with SessionLocal() as db:
        reservation = db.get_one(AttemptReservation, session_id)
        assert reservation.status == "reserved" and reservation.charge_event_id is None
        job = db.scalars(select(Job).where(Job.job_type == "advance_interview")).one()
        assert job.payload["input_kind"] == "timeout" and job.revision == state.revision


@pytest.mark.parametrize("charged", [False, True])
def test_cancel_releases_only_unused_reservation(client, owner, session_id, monkeypatch, charged):
    _, answer = open_started_question(client, owner, session_id, monkeypatch)
    if charged:
        assert post(client, owner, session_id, "turns", TURN_KEY, json=answer).status_code == 202
    response = post(client, owner, session_id, "cancel", "cancel-interview")
    assert response.status_code == 200
    view = response.json()
    assert view.keys() == FIXTURES["interview-cancelled"].keys()
    assert view["question"] is None and view["status"] == "cancelled"
    assert post(client, owner, session_id, "cancel", "cancel-interview").json() == view
    check_error(
        post(client, owner, session_id, "turns", "late-cancel-answer", json=answer), 409, "conflict"
    )
    with SessionLocal() as db:
        reservation = db.get_one(AttemptReservation, session_id)
        assert reservation.status == ("spent" if charged else "released")
        assert db.get_one(InterviewSession, session_id).status == SessionStatus.CANCELLED
        assert set(db.scalars(select(Job.status).where(Job.session_id == session_id))) == {"failed"}


def test_mutations_require_owner_and_valid_input(client, owner, session_id):
    outsider = sign_up(client, "outside-interview@example.com")
    for operation in ("start", "turns", "cancel"):
        body = FIXTURES["interview-answer"] if operation == "turns" else None
        check_error(
            post(client, {}, session_id, operation, "outside-key", json=body),
            401,
            "unauthenticated",
        )
        check_error(
            post(client, outsider, session_id, operation, "outside-key", json=body),
            404,
            "not_found",
        )
    check_error(post(client, owner, session_id, "start", "short"), 422, "invalid_request")
    check_error(
        post(client, owner, session_id, "start", START_KEY, json={"bypass": True}),
        422,
        "invalid_request",
    )
    check_error(
        post(
            client,
            owner,
            session_id,
            "turns",
            TURN_KEY,
            json={**FIXTURES["interview-answer"], "answer": " "},
        ),
        422,
        "invalid_request",
    )


def test_answer_and_timeout_race_on_postgresql(client, owner, session_id, monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("Concurrent session row locks require PostgreSQL")
    _, answer = open_started_question(client, owner, session_id, monkeypatch, expired=True)
    barrier = Barrier(2)

    def send():
        with TestClient(app) as browser:
            barrier.wait(timeout=5)
            return post(browser, owner, session_id, "turns", TURN_KEY, json=answer)

    def expire():
        barrier.wait(timeout=5)
        return process_one()

    with ThreadPoolExecutor(max_workers=2) as pool:
        sent, expired = pool.submit(send), pool.submit(expire)
        check_error(sent.result(timeout=10), 409, "deadline_passed")
        assert expired.result(timeout=10)
    assert [turn.response_kind for turn in current(session_id).turns] == ["timeout"]
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(func.count()).select_from(Job).where(Job.job_type == "advance_interview")
            )
            == 1
        )
        assert db.get_one(AttemptReservation, session_id).status == "reserved"
