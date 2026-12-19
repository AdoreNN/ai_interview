import httpx

from app.db.session import SessionLocal
from app.models.interview_session import InterviewSession
from app.schemas.interview_v2 import Interview
from app.services.interview_state import save_interview
from app.services.jobs import enqueue_job
from app.worker import process_one
from tests import test_auth_v2, test_interviews_v2, test_sessions_v2

owner = test_interviews_v2.owner
session_id = test_interviews_v2.session_id
FIXTURES = test_auth_v2.FIXTURES
check_error = test_auth_v2.check_error


def test_report_routes_require_ownership_and_a_finished_report(client, owner, session_id):
    path = f"/api/v2/sessions/{session_id}/report"
    outsider = test_sessions_v2.sign_up(client, "other-report@example.com")
    check_error(client.get(path), 401, "unauthenticated")
    check_error(client.get(path, headers=outsider), 404, "not_found")
    check_error(client.get(path, headers=owner), 409, "conflict")
    check_error(client.post(f"{path}/retry", headers=owner), 422, "invalid_request")
    key = {"Idempotency-Key": "failed-report"}
    check_error(client.post(f"{path}/retry", headers={**outsider, **key}), 404, "not_found")
    check_error(client.post(f"{path}/retry", headers={**owner, **key}, json={"force": True}), 422, "invalid_request")
    check_error(client.post(f"{path}/retry", headers={**owner, **key}), 409, "conflict")


def test_legacy_report_can_be_rebuilt_from_its_frozen_input(client, owner, session_id, monkeypatch):
    source = {**FIXTURES["analyst-input"], "session_id": str(session_id)}
    legacy_input = {
        "interview": {
            "session_id": str(session_id),
            "revision": 1,
            "finished": True,
            "target_position": source["target_position"],
            "experience_level": source["level"],
            "turns": source["turns"],
        },
    }
    with SessionLocal.begin() as db:
        start = enqueue_job(
            db, session_id=session_id, job_type="start_interview", dedupe_key="start",
            payload={"mode": source["mode"], "context": {"portfolio": {"evidence": source["evidence"]}}},
        )
        start.status = "succeeded"
        previous = enqueue_job(
            db, session_id=session_id, job_type="finalize_report", dedupe_key="1",
            revision=1, payload=legacy_input,
        )
        previous.status = "succeeded"
        previous.result = {
            "resource_type": "report", "resource_id": str(session_id),
            "href": f"/api/v2/sessions/{session_id}/report",
        }
        session = db.get_one(InterviewSession, session_id)
        session.interview_state = {"final_feedback": {"analyst": {"legacy": True}}}
        save_interview(db, session, Interview(
            session_id=session_id, revision=1, status="completed", report_job_id=previous.id,
        ))

    path = f"/api/v2/sessions/{session_id}/report"
    check_error(client.get(path, headers=owner), 409, "conflict")
    headers = {**owner, "Idempotency-Key": "rebuild-legacy"}
    assert client.post(f"{path}/retry", headers=headers).status_code == 202
    expected = {**FIXTURES["report-ready"], "session_id": str(session_id)}

    def send(url, *, json, **_):
        assert json == source
        return httpx.Response(200, json=expected, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.services.analyst.httpx.post", send)
    assert process_one()
    assert client.get(path, headers=owner).json() == expected
    with SessionLocal() as db:
        session = db.get_one(InterviewSession, session_id)
        assert session.interview_state == {"final_feedback": {"analyst": {"legacy": True}}}
