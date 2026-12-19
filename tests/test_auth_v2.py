import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.main import app, create_app
from app.models.interview_session import InterviewSession
from app.models.refresh_session import RefreshSession
from grillo_service_auth import service_headers, service_secret
from tests.test_sessions import VALID_SESSION, auth

AUTH = "/api/v2/auth"
COOKIE = "grillo_refresh"
FIXTURES = {
    item["id"]: item["value"]
    for item in json.loads((Path(__file__).parents[1] / "contracts/v2/fixtures.json").read_text())
}
CREDENTIALS = FIXTURES["signUp-credentials"]


def check_error(response, status, code):
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"code", "message", "trace_id"}
    assert body["code"] == code and body["message"] and body["trace_id"]


def test_backend_rejects_shared_signing_key(monkeypatch):
    monkeypatch.setattr("app.main.service_secret", get_settings().jwt_secret.get_secret_value)
    with pytest.raises(RuntimeError, match="must differ"):
        create_app()


def test_v2_credentials_and_cookie(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "app_env", "production")
    response = client.post(f"{AUTH}/sign-up", json=CREDENTIALS)
    assert response.status_code == 201
    body = response.json()
    assert body.keys() == FIXTURES["login-token"].keys()
    assert body["email"] == CREDENTIALS["email"] and body["token_type"] == "Bearer"
    assert datetime.fromisoformat(body["expires_at"]) > datetime.now(UTC)
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"]
    for flag in ("HttpOnly", "Secure", "SameSite=strict", f"Path={AUTH}"):
        assert flag in cookie
    with SessionLocal() as db:
        digest = db.scalar(select(RefreshSession.token_hash))
        assert digest == hashlib.sha256(response.cookies[COOKIE].encode()).hexdigest()

    check_error(client.post(f"{AUTH}/sign-up", json=CREDENTIALS), 409, "conflict")
    for path in ("sign-up", "sign-in"):
        invalid = client.post(f"{AUTH}/{path}", json={**CREDENTIALS, "admin": True})
        check_error(invalid, 422, "invalid_request")
    wrong = client.post(f"{AUTH}/sign-in", json={**CREDENTIALS, "password": "wrong"})
    check_error(wrong, 401, "unauthenticated")
    assert COOKIE not in wrong.cookies


def test_sign_in_limit_resets_after_one_minute(client, monkeypatch):
    credentials = {**CREDENTIALS, "email": "limit@example.com"}
    monkeypatch.setattr("app.api.routes.auth_v2.time", lambda: 60)
    for _ in range(10):
        assert client.post(f"{AUTH}/sign-in", json=credentials).status_code == 401
    credentials["email"] = credentials["email"].upper()
    check_error(client.post(f"{AUTH}/sign-in", json=credentials), 429, "rate_limited")
    monkeypatch.setattr("app.api.routes.auth_v2.time", lambda: 120)
    check_error(client.post(f"{AUTH}/sign-in", json=credentials), 401, "unauthenticated")


def test_rotation_and_sign_out_are_scoped_to_one_login(client):
    first = client.post(f"{AUTH}/sign-up", json=CREDENTIALS)
    other = auth(first.json()["access_token"])
    login = client.post(f"{AUTH}/sign-in", json=FIXTURES["signIn-credentials"])
    assert login.status_code == 200 and login.json()["user_id"] == first.json()["user_id"]
    refreshed = client.post(f"{AUTH}/refresh")
    assert refreshed.status_code == 200
    assert "HttpOnly" in refreshed.headers["set-cookie"]
    assert login.cookies[COOKIE] != refreshed.cookies[COOKIE]
    assert login.json()["access_token"] != refreshed.json()["access_token"]
    stale = {"Cookie": f"{COOKIE}={login.cookies[COOKIE]}"}
    for path in ("refresh", "sign-out"):
        check_error(client.post(f"{AUTH}/{path}", headers=stale), 401, "unauthenticated")

    url = f"/api/v2/sessions/{uuid.uuid4()}"
    access = auth(refreshed.json()["access_token"])
    check_error(client.get(url, headers=access), 404, "not_found")
    response = client.post(f"{AUTH}/sign-out")
    assert response.status_code == 204 and not response.content
    assert COOKIE not in client.cookies
    check_error(client.get(url, headers=access), 401, "unauthenticated")
    check_error(client.get(url, headers=other), 404, "not_found")
    for path in ("refresh", "sign-out"):
        check_error(client.post(f"{AUTH}/{path}"), 401, "unauthenticated")
    revoked = {"Cookie": f"{COOKIE}={refreshed.cookies[COOKIE]}"}
    check_error(client.post(f"{AUTH}/refresh", headers=revoked), 401, "unauthenticated")


def test_refresh_is_single_use_even_concurrently(client):
    cookie = client.post(f"{AUTH}/sign-up", json=CREDENTIALS).cookies[COOKIE]
    barrier = Barrier(2)

    def refresh():
        with TestClient(app) as browser:
            barrier.wait(timeout=5)
            return browser.post(f"{AUTH}/refresh", headers={"Cookie": f"{COOKIE}={cookie}"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(refresh) for _ in range(2)]
        results = sorted((request.result() for request in requests), key=lambda r: r.status_code)
    assert results[0].status_code == 200 and COOKIE in results[0].cookies
    check_error(results[1], 401, "unauthenticated")
    assert "set-cookie" not in results[1].headers


def test_expired_refresh_cannot_renew_or_authorize_access(client):
    token = client.post(f"{AUTH}/sign-up", json=CREDENTIALS).json()["access_token"]
    with SessionLocal.begin() as db:
        db.execute(
            update(RefreshSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    check_error(client.post(f"{AUTH}/refresh"), 401, "unauthenticated")
    check_error(
        client.get(f"/api/v2/sessions/{uuid.uuid4()}", headers=auth(token)), 401, "unauthenticated"
    )


def test_get_session_checks_owner_version_and_token_audience(client):
    owner = client.post(f"{AUTH}/sign-up", json=CREDENTIALS).json()
    headers = auth(owner["access_token"])
    v1 = client.post("/api/v1/auth/sign-in", json=CREDENTIALS).json()
    outsider = client.post(
        f"{AUTH}/sign-up", json={**CREDENTIALS, "email": "other@example.com"}
    ).json()
    with SessionLocal.begin() as db:
        user_id = uuid.UUID(owner["user_id"])
        legacy = InterviewSession(user_id=user_id, **VALID_SESSION)
        session = InterviewSession(
            user_id=user_id,
            api_version=2,
            mode="targeted_drill",
            answer_limit_seconds=90,
            **VALID_SESSION,
        )
        db.add_all([legacy, session])

    url = f"/api/v2/sessions/{session.id}"
    response = client.get(url, headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body.keys() == FIXTURES["context-recovery"].keys()
    assert body["session_id"] == str(session.id) and body["level"] == "junior"
    assert body["mode"] == "targeted_drill" and body["answer_limit_seconds"] == 90
    foreign = client.get(url, headers=auth(outsider["access_token"]))
    missing = client.get(f"/api/v2/sessions/{uuid.uuid4()}", headers=headers)
    for result in (foreign, missing, client.get(f"/api/v2/sessions/{legacy.id}", headers=headers)):
        check_error(result, 404, "not_found")
        assert result.json()["message"] == missing.json()["message"]
    key = get_settings().jwt_secret.get_secret_value()
    claims = jwt.decode(owner["access_token"], key, algorithms=["HS256"], audience="grillo-api-v2")
    expired = jwt.encode({**claims, "exp": 1}, key, algorithm="HS256")
    forged = jwt.encode(claims, service_secret(), algorithm="HS256")
    for invalid in (
        {},
        auth("broken"),
        auth(v1["access_token"]),
        service_headers("context"),
        auth(expired),
        auth(forged),
    ):
        check_error(client.get(url, headers=invalid), 401, "unauthenticated")
    assert client.get("/api/v1/sessions", headers=headers).status_code == 401
