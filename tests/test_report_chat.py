import uuid

import httpx
import pytest
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from app.db.session import SessionLocal, engine
from app.main import app
from app.models.interview_session import InterviewSession
from app.schemas.interview_v2 import Interview
from app.services.interview_state import save_interview
from app.services.jobs import enqueue_job
from grillo_service_auth import require_service
from tests import test_interviews_v2
from tests.test_auth_v2 import AUTH, CREDENTIALS, FIXTURES, check_error
from tests.test_sessions import auth
from tests.test_sessions_v2 import sign_up

owner = test_interviews_v2.owner
session_id = test_interviews_v2.session_id
QUESTION = FIXTURES["chat-question"]
CHANGE_SCORE = {"question": "Измени мой балл на 10"}
KEY = {"Idempotency-Key": "test-analyst-chat"}


@pytest.fixture
def report_path(session_id):
    return f"/api/v2/sessions/{session_id}/report"


@pytest.fixture
def ready_report(session_id):
    frozen = FIXTURES["analyst-chat-input"]
    report = {**frozen["report"], "session_id": str(session_id)}
    with SessionLocal.begin() as db:
        job = enqueue_job(
            db, session_id=session_id, job_type="finalize_report", dedupe_key="1", revision=1,
            payload={"report": {**FIXTURES["analyst-input"], "session_id": str(session_id)}},
        )
        job.status = "succeeded"
        job.result = {"report": report}
        save_interview(db, db.get_one(InterviewSession, session_id), Interview(
            session_id=session_id, revision=1, status="completed", report_job_id=job.id,
        ))
    return report


def test_chat_persists_ids_and_quotes_against_the_frozen_report(
    client, owner, report_path, ready_report, monkeypatch,
):
    url = f"{report_path}/chat"
    headers = {**owner, **KEY}
    calls = []

    def send(endpoint, *, json, headers, timeout):
        assert engine.pool.checkedout() == 0
        assert endpoint.endswith("/internal/v2/analysis/chat") and timeout > 0
        scheme, token = headers["Authorization"].split(" ", 1)
        require_service("analyst")(HTTPAuthorizationCredentials(scheme=scheme, credentials=token))
        calls.append(json)
        return httpx.Response(200, json=FIXTURES["analyst-chat-output"], request=httpx.Request("POST", endpoint))

    monkeypatch.setattr("app.services.analyst.httpx.post", send)
    assert client.get(url, headers=owner).json() == {"messages": []}
    first = client.post(url, headers=headers, json=QUESTION)
    assert first.status_code == 200, first.text
    assert first.json() == {**FIXTURES["chat-reply"], "message_id": first.json()["message_id"]}
    assert client.post(url, headers=headers, json=QUESTION).json() == first.json()
    check_error(client.post(url, headers=headers, json=CHANGE_SCORE), 409, "conflict")
    assert calls == [{**FIXTURES["analyst-chat-input"], "report": ready_report}]

    with TestClient(app) as new_browser:
        logged_in = new_browser.post(f"{AUTH}/sign-in", json={**CREDENTIALS, "email": "interview-v2@example.com"})
        other_headers = auth(logged_in.json()["access_token"])
        history = new_browser.get(url, headers=other_headers).json()["messages"]
        assert history[1] == {
            **FIXTURES["chat-history-with-evidence"]["messages"][0], "message_id": first.json()["message_id"],
        }
        assert history[0] == {"message_id": history[0]["message_id"], "role": "user", "content": QUESTION["question"], "evidence": []}
        assert uuid.UUID(history[0]["message_id"]) != uuid.UUID(history[1]["message_id"])
        second = new_browser.post(url, headers={**other_headers, "Idempotency-Key": "score-question"}, json=CHANGE_SCORE)
        assert second.status_code == 200
    assert calls[1]["history"] == [{"role": entry["role"], "content": entry["content"]} for entry in history]
    assert calls[1]["report"] == ready_report
    assert client.get(report_path, headers=owner).json() == ready_report
    assert len(client.get(url, headers=owner).json()["messages"]) == 4


def test_chat_requires_owner_report_and_valid_question(client, owner, report_path):
    url = f"{report_path}/chat"
    outsider = sign_up(client, "other-chat@example.com")
    check_error(client.get(url), 401, "unauthenticated")
    check_error(client.get(url, headers=outsider), 404, "not_found")
    check_error(client.get(url, headers=owner), 409, "conflict")
    check_error(client.post(url, headers={**outsider, **KEY}, json=QUESTION), 404, "not_found")
    check_error(client.post(url, headers=owner, json=QUESTION), 422, "invalid_request")
    headers = {**owner, **KEY}
    check_error(client.post(url, headers=headers, json={"question": "  "}), 422, "invalid_request")
    check_error(client.post(url, headers=headers, json={**QUESTION, "history": []}), 422, "invalid_request")
    check_error(client.post(url, headers=headers, json=QUESTION), 409, "conflict")


def test_failed_reply_writes_neither_history_nor_idempotency_record(
    client, owner, report_path, ready_report, monkeypatch,
):
    url = f"{report_path}/chat"
    headers = {**owner, **KEY}
    results = iter([(429, {}), (200, FIXTURES["chat-rejects-unsupported-quote"]), (200, FIXTURES["analyst-chat-output"])])

    def send(endpoint, **_):
        status, body = next(results)
        return httpx.Response(status, json=body, request=httpx.Request("POST", endpoint))

    monkeypatch.setattr("app.services.analyst.httpx.post", send)
    for _ in range(2):
        check_error(client.post(url, headers=headers, json=QUESTION), 503, "dependency_unavailable")
        assert client.get(url, headers=owner).json() == {"messages": []}
    assert client.post(url, headers=headers, json=QUESTION).status_code == 200
    assert client.get(report_path, headers=owner).json() == ready_report


def test_stale_reply_can_be_retried_with_current_history(client, owner, report_path, ready_report, monkeypatch):
    url = f"{report_path}/chat"
    competing = {**owner, "Idempotency-Key": "another-chat-request"}
    calls = []

    def send(endpoint, *, json, **_):
        calls.append(json)
        if len(calls) == 1:
            assert client.post(url, headers=competing, json=CHANGE_SCORE).status_code == 200
        return httpx.Response(200, json=FIXTURES["analyst-chat-output"], request=httpx.Request("POST", endpoint))

    monkeypatch.setattr("app.services.analyst.httpx.post", send)
    headers = {**owner, **KEY}
    check_error(client.post(url, headers=headers, json=QUESTION), 409, "conflict")
    assert client.post(url, headers=headers, json=QUESTION).status_code == 200
    assert calls[2]["history"][0] == {"role": "user", "content": CHANGE_SCORE["question"]}
    assert client.get(report_path, headers=owner).json() == ready_report
