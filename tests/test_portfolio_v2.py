import uuid

import httpx
import pytest

from app.db.session import SessionLocal
from app.models.job import Job
from app.worker import process_one
from tests.test_auth_v2 import FIXTURES, check_error
from tests.test_interviews_v2 import START_KEY, create_session, post
from tests.test_interviews_v2 import owner as owner  # noqa: PLC0414
from tests.test_sessions_v2 import sign_up


def test_portfolio_worker_publishes_only_the_selected_job_and_unblocks_start(client, owner, monkeypatch):
    sid = create_session(client, owner, "portfolio-session", mode="portfolio_defense")
    session_url = f"/api/v2/sessions/{sid}"
    payload = {
        **FIXTURES["candidate-portfolio"],
        "repository_urls": ["https://github.com/example/candidate-project", "https://github.com/example/missing"],
    }
    real_client = httpx.Client

    def github(request):
        assert request.url.host == "api.github.com" and "authorization" not in request.headers
        if request.url.path.endswith("/missing"):
            return httpx.Response(404)
        if request.url.path.endswith("/readme"):
            assert request.headers["Accept"] == "application/vnd.github.raw+json"
            return httpx.Response(200, content=b"# Candidate project\nUses PostgreSQL and Redis.")
        assert request.url.path == "/repos/example/candidate-project"
        return httpx.Response(200, json={"private": False})

    monkeypatch.setattr("app.services.portfolio.httpx.Client", lambda **kw: real_client(
        **kw, transport=httpx.MockTransport(github),
    ))

    def add(key):
        return client.post(f"{session_url}/portfolio", headers={**owner, "Idempotency-Key": key}, json=payload)

    check_error(post(client, owner, sid, "start", START_KEY), 409, "conflict")
    first = add("older-portfolio")
    assert first.status_code == 202
    queued = add("current-portfolio")
    assert queued.status_code == 202
    job = queued.json()
    assert job == {**FIXTURES["analyzePortfolio-queued"], "job_id": job["job_id"], "session_id": str(sid)}
    assert add("current-portfolio").json() == job
    check_error(post(client, owner, sid, "start", START_KEY), 409, "conflict")
    assert process_one() and process_one()

    obsolete = client.get(f"/api/v2/jobs/{first.json()['job_id']}", headers=owner).json()
    assert obsolete["status"] == "failed" and obsolete["error"]["code"] == "conflict"
    ready = client.get(session_url, headers=owner).json()
    assert ready["portfolio_job"] == {"job_id": job["job_id"], "status": "succeeded"}
    portfolio = ready["portfolio"]
    source, missing = portfolio["sources"]
    assert source["status"] == "ready" and source["evidence_ids"] == [portfolio["evidence"][0]["evidence_id"]]
    assert portfolio["evidence"][0]["excerpt"].endswith("Uses PostgreSQL and Redis.")
    assert missing["status"] == "unavailable" and missing["reason"] == "not_found"
    started = post(client, owner, sid, "start", START_KEY)
    assert started.status_code == 202
    with SessionLocal() as db:
        assert db.get_one(Job, uuid.UUID(started.json()["job_id"])).payload["context"] == {"portfolio": portfolio}
    check_error(add("late-portfolio"), 409, "conflict")


@pytest.mark.parametrize("override", [
    {"consent": False}, {"consent": 1}, {"repository_urls": ["https://github.com/example/.."]},
    {"repository_urls": ["https://github.com.evil.example/example/demo"]},
])
def test_portfolio_rejects_invalid_input_and_other_users(client, owner, override):
    sid = create_session(client, owner, "portfolio-validation", mode="portfolio_defense")
    other = sign_up(client, "portfolio-outsider@example.com")
    url = f"/api/v2/sessions/{sid}/portfolio"
    request = FIXTURES["candidate-portfolio"]
    check_error(client.post(url, headers={**other, "Idempotency-Key": "outsider-key"}, json=request), 404, "not_found")
    check_error(client.post(url, headers={**owner, "Idempotency-Key": "invalid-key"}, json={**request, **override}),
                422, "invalid_request")
    assert client.get(f"/api/v2/sessions/{sid}", headers=owner).json()["portfolio_job"] is None
