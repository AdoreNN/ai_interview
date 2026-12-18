from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agents.api import app as interviewers_app
from app.db.session import SessionLocal, engine
from app.models.attempt import AttemptReservation
from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.worker import process_one
from tests import test_interviews_v2 as interview_tests
from tests.test_auth_v2 import FIXTURES, check_error
from tests.test_interviews_v2 import START_KEY, create_session, current, post
from tests.test_jobs import EARLIER

owner = interview_tests.owner
session_id = interview_tests.session_id


@pytest.fixture
def internal_calls(monkeypatch):
    with TestClient(interviewers_app) as interviewer:
        calls = []

        def send(url, *, json, headers, timeout):
            assert engine.pool.checkedout() == 0
            path = httpx.URL(url).path
            calls.append((path.split("/")[-2], json))
            response = interviewer.post(path, headers=headers, json=json)
            return httpx.Response(response.status_code, json=response.json(), request=httpx.Request("POST", url))

        monkeypatch.setattr("app.agents.worker_graph.httpx.post", send)
        yield calls


def _process_with_due_next_question(monkeypatch):
    with monkeypatch.context() as clock:
        clock.setattr("app.services.interviews_v2._now", lambda _: EARLIER)
        assert process_one()


def _check_report(client, owner, finished, monkeypatch):
    session_url = f"/api/v2/sessions/{finished.session_id}"
    report_url = f"{session_url}/report"
    first_job_url = f"/api/v2/jobs/{finished.report_job_id}"
    retry_headers = {**owner, "Idempotency-Key": "retry-failed-report"}
    balance = client.get("/api/v2/billing/entitlements", headers=owner).json()
    with SessionLocal() as db:
        job = db.scalars(select(Job).where(Job.job_type == "finalize_report")).one()
        assert job.id == finished.report_job_id and job.revision == finished.revision
        data = job.payload["report"]
        assert data["turns"] == [turn.model_dump(mode="json") for turn in finished.turns]
        assert data["evidence"] == FIXTURES["portfolio-source"]["evidence"]
        assert db.get_one(AttemptReservation, finished.session_id).status == "spent"

    expected = {**FIXTURES["report-ready"], "session_id": str(finished.session_id)}
    quote = {
        "answer_message_id": data["turns"][0]["answer_message_id"],
        "quote": data["turns"][0]["answer"],
    }
    expected["axes"] = [{**axis, "evidence": [quote]} for axis in expected["axes"]]
    codes = iter([422, 200])

    def send(url, *, json, headers, timeout):
        assert engine.pool.checkedout() == 0
        assert url.endswith("/internal/v2/analysis/reports") and timeout > 0
        assert headers["Authorization"].startswith("Bearer ")
        assert json == data
        running = client.get(report_url, headers=owner)
        assert running.status_code == 202 and running.json()["status"] == "running"
        return httpx.Response(next(codes), json=expected, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.services.analyst.httpx.post", send)
    pending = client.get(report_url, headers=owner)
    assert pending.status_code == 202
    assert pending.json() == client.get(first_job_url, headers=owner).json()
    assert process_one()
    failed = client.get(report_url, headers=owner)
    check_error(failed, 409, "conflict")
    assert first_job_url in failed.headers["link"]
    assert client.get(first_job_url, headers=owner).json()["status"] == "failed"
    assert client.get(f"{session_url}/interview", headers=owner).json()["report_job_id"] == str(finished.report_job_id)

    retry = client.post(f"{report_url}/retry", headers=retry_headers)
    assert retry.status_code == 202 and retry.json()["job_id"] != str(finished.report_job_id)
    assert client.get(report_url, headers=owner).json() == retry.json()
    check_error(client.post(f"{report_url}/retry", headers={**owner, "Idempotency-Key": "another-retry"}), 409, "conflict")
    assert process_one()
    ready = client.get(report_url, headers=owner)
    assert ready.status_code == 200 and ready.json() == expected
    assert client.post(f"{report_url}/retry", headers=retry_headers).json() == retry.json()
    report_job = client.get(f"/api/v2/jobs/{retry.json()['job_id']}", headers=owner).json()
    assert report_job["result"] == {
        "resource_type": "report", "resource_id": str(finished.session_id), "href": report_url,
    }
    state = client.get(f"{session_url}/interview", headers=owner).json()
    assert state["report_status"] == "ready" and state["report_job_id"] == retry.json()["job_id"]
    assert client.get("/api/v2/billing/entitlements", headers=owner).json() == balance
    with SessionLocal() as db:
        jobs = db.scalars(select(Job).where(Job.job_type == "finalize_report")).all()
        assert len(jobs) == 2 and all(job.payload == {"report": data} for job in jobs)
        assert db.get_one(AttemptReservation, finished.session_id).status == "spent"


def test_worker_progresses_all_stages_and_queues_one_report(
    client, owner, internal_calls, monkeypatch
):
    session_id = create_session(client, owner, "new-portfolio-interview", mode="portfolio_defense")
    resume = FIXTURES["turn-start"]["resume"]
    portfolio = FIXTURES["portfolio-source"]
    with SessionLocal.begin() as db:
        db.get_one(InterviewSession, session_id).resume_context = {
            "resume": {**resume, "private_pdf_text": "private"}, "portfolio": portfolio,
        }
    started = post(client, owner, session_id, "start", START_KEY)
    assert started.status_code == 202
    with SessionLocal.begin() as db:
        db.get_one(InterviewSession, session_id).resume_context = {"resume": {**resume, "skills": ["changed"]}}

    assert process_one()
    first = current(session_id)
    assert first.question.stage == "hr" and first.progress_percent == 0
    assert first.turn_job is None
    with SessionLocal() as db:
        timer = db.scalar(select(Job).where(Job.job_type == "timeout_question"))
        assert timer.available_at == first.question.deadline_at and timer.revision == first.revision
        assert first.question.deadline_at - first.question.opened_at == timedelta(
            seconds=db.get_one(InterviewSession, session_id).answer_limit_seconds
        )

    for index in range(3):
        state = current(session_id)
        assert state.question.topic == first.question.topic
        response = post(client, owner, session_id, "turns", f"answer-{index}", json={
            "question_id": str(state.question.question_id), "answer": "Мой пример.",
        })
        assert response.status_code == 202
        if index < 2:
            assert process_one()
        else:
            _process_with_due_next_question(monkeypatch)
    assert current(session_id).question.topic != first.question.topic
    assert [payload["followups_remaining"] for _, payload in internal_calls[:4]] == [0, 2, 1, 0]

    for _ in range(9):
        assert process_one()
        closed = current(session_id)
        assert closed.question is None and closed.turns[-1].response_kind == "timeout"
        _process_with_due_next_question(monkeypatch)

    finished = current(session_id)
    assert finished.status == "completed" and finished.progress_percent == 100
    assert [(stage.stage, stage.topics_done, stage.status) for stage in finished.stages] == [
        ("hr", 3, "done"), ("tech", 4, "done"), ("manager", 3, "done"),
    ]
    assert [stage for stage, payload in internal_calls if payload["input_kind"] == "start_stage"] == [
        "hr", "tech", "manager",
    ]
    assert all(payload["resume"] == resume for _, payload in internal_calls)
    assert all(payload["evidence"] == portfolio["evidence"] for _, payload in internal_calls)
    technical = next(turn.question for turn in finished.turns if turn.question.stage == "tech")
    assert [str(source_id) for source_id in technical.source_ids] == portfolio["sources"][0]["evidence_ids"]
    assert [turn.score for turn in finished.turns] == [7, 7, 7, *[None] * 9]
    _check_report(client, owner, finished, monkeypatch)


def test_worker_retries_stage_request_with_same_snapshot(client, owner, session_id, monkeypatch):
    start = post(client, owner, session_id, "start", START_KEY).json()
    calls = []

    def send(url, *, json, **_):
        assert engine.pool.checkedout() == 0
        calls.append(json)
        code = 503 if len(calls) == 1 else 200
        return httpx.Response(code, json=FIXTURES["first-topic"], request=httpx.Request("POST", url))

    monkeypatch.setattr("app.agents.worker_graph.httpx.post", send)
    assert process_one()
    assert not process_one()
    with SessionLocal.begin() as db:
        job = db.get_one(Job, UUID(start["job_id"]))
        assert job.status == "queued" and job.attempts == 1
        job.available_at = EARLIER
    assert process_one()
    assert calls[0] == calls[1]
    assert current(session_id).question.topic == FIXTURES["first-topic"]["next_question"]["topic"]
    with SessionLocal() as db:
        assert db.get_one(Job, UUID(start["job_id"])).status == "succeeded"
        assert db.scalars(select(Job).where(Job.job_type == "timeout_question")).one()


def test_worker_rejects_source_outside_frozen_context(client, owner, session_id, monkeypatch):
    start = post(client, owner, session_id, "start", START_KEY).json()
    reply = FIXTURES["first-topic"]
    invalid = {**reply, "next_question": {**reply["next_question"], "source_ids": [str(uuid4())]}}

    def send(url, **_):
        return httpx.Response(200, json=invalid, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.agents.worker_graph.httpx.post", send)
    assert process_one()
    assert not process_one()
    failed = current(session_id)
    assert failed.status == "failed" and failed.question is None
    with SessionLocal() as db:
        assert db.get_one(Job, UUID(start["job_id"])).error["code"] == "dependency_unavailable"
        assert db.get_one(AttemptReservation, session_id).status == "released"


def test_worker_discards_reply_after_cancellation(client, owner, session_id, monkeypatch):
    start = post(client, owner, session_id, "start", START_KEY).json()

    def send(url, **_):
        assert engine.pool.checkedout() == 0
        assert post(client, owner, session_id, "cancel", "cancel-during-turn").status_code == 200
        return httpx.Response(200, json=FIXTURES["first-topic"], request=httpx.Request("POST", url))

    monkeypatch.setattr("app.agents.worker_graph.httpx.post", send)
    assert process_one()
    assert not process_one()
    cancelled = current(session_id)
    assert cancelled.status == "cancelled" and cancelled.question is None
    with SessionLocal() as db:
        assert db.get_one(Job, UUID(start["job_id"])).result is None
        assert db.scalar(select(Job).where(Job.job_type == "timeout_question")) is None
