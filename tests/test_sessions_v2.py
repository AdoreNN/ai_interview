import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.db.session import SessionLocal
from app.main import app
from app.models.interview_session import InterviewSession
from app.models.session_creation import SessionCreation
from app.models.session_revision import SessionRevision
from tests.test_auth_v2 import AUTH, CREDENTIALS, FIXTURES, check_error
from tests.test_sessions import VALID_SESSION, auth

URL = "/api/v2/sessions"
PAYLOAD = FIXTURES["session-create"]


def sign_up(client, email):
    response = client.post(f"{AUTH}/sign-up", json={**CREDENTIALS, "email": email})
    assert response.status_code == 201
    return auth(response.json()["access_token"])


def create(client, headers, key, payload=PAYLOAD):
    return client.post(URL, headers={**headers, "Idempotency-Key": key}, json=payload)


def test_create_and_restore_session(client):
    owner = sign_up(client, "owner@example.com")
    outsider = sign_up(client, "outsider@example.com")
    assert client.get(URL, headers=owner).json() == {"items": [], "next_cursor": None}

    result = create(client, owner, "new-session")
    assert result.status_code == 201
    session = result.json()
    expected = FIXTURES["session-created"]
    assert session.keys() == expected.keys()
    for field in expected.keys() - {"session_id", "created_at", "updated_at"}:
        assert session[field] == expected[field]

    assert client.get(URL, headers=owner).json() == {"items": [session], "next_cursor": None}
    path = f"{URL}/{session['session_id']}"
    assert client.get(path, headers=owner).json() == session
    check_error(client.get(path, headers=outsider), 404, "not_found")
    check_error(client.get(URL), 401, "unauthenticated")
    check_error(create(client, {}, "new-session"), 401, "unauthenticated")


def test_create_retries_return_original_response_and_key_is_scoped_to_user(client):
    owner = sign_up(client, "owner@example.com")
    outsider = sign_up(client, "outsider@example.com")
    first = create(client, owner, "same-key").json()
    sid = uuid.UUID(first["session_id"])
    with SessionLocal.begin() as db:
        db.execute(
            update(InterviewSession).where(InterviewSession.id == sid).values(title="Changed")
        )
    assert client.get(f"{URL}/{sid}", headers=owner).json()["title"] == "Changed"

    repeat = create(client, owner, "same-key", dict(reversed(list(PAYLOAD.items()))))
    assert repeat.status_code == 201 and repeat.json() == first
    check_error(create(client, owner, "same-key", {**PAYLOAD, "level": "middle"}), 409, "conflict")
    other = create(client, outsider, "same-key")
    assert other.status_code == 201 and other.json()["session_id"] != str(sid)
    assert len(client.get(URL, headers=owner).json()["items"]) == 1
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(SessionRevision)) == 2
        assert db.scalar(select(func.count()).select_from(SessionCreation)) == 2


def test_concurrent_retries_create_one_session_and_revision(client):
    headers = sign_up(client, "concurrent@example.com")
    barrier = Barrier(2)

    def send():
        with TestClient(app) as browser:
            barrier.wait(timeout=5)
            return create(browser, headers, "concurrent")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = [pool.submit(send) for _ in range(2)]
        first, retry = first.result(), retry.result()
    assert first.status_code == retry.status_code == 201
    assert first.json() == retry.json()
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(InterviewSession)) == 1
        revision = db.scalars(select(SessionRevision)).one()
        assert revision.session_id == uuid.UUID(first.json()["session_id"])
        assert revision.revision == 0 and revision.state == {"status": "created"}


def test_revision_key_is_unique_and_failed_transaction_keeps_session_state(client):
    owner = sign_up(client, "owner@example.com")
    created = create(client, owner, "revision-test").json()
    sid = uuid.UUID(created["session_id"])
    with pytest.raises(IntegrityError), SessionLocal.begin() as db:
        db.execute(
            update(InterviewSession).where(InterviewSession.id == sid).values(title="Invalid")
        )
        db.add(SessionRevision(session_id=sid, revision=0, state={"status": "in_progress"}))
    assert client.get(f"{URL}/{sid}", headers=owner).json() == created


def test_pagination_is_stable_and_scoped_to_owner_and_version(client):
    owner = sign_up(client, "owner@example.com")
    outsider = sign_up(client, "outsider@example.com")
    ids = {create(client, owner, f"page-key-{i}").json()["session_id"] for i in range(3)}
    foreign = create(client, outsider, "foreign-session").json()["session_id"]
    legacy = client.post("/api/v1/auth/sign-in", json={**CREDENTIALS, "email": "owner@example.com"})
    v1_headers = auth(legacy.json()["access_token"])
    v1_session = client.post("/api/v1/sessions", headers=v1_headers, json=VALID_SESSION).json()[
        "id"
    ]

    # Exercise ties in creation timestamps.
    with SessionLocal.begin() as db:
        db.execute(update(InterviewSession).values(created_at=datetime(2026, 12, 1, tzinfo=UTC)))
    first = client.get(URL, params={"limit": 1}, headers=owner).json()
    following = client.get(URL, params={"limit": 2, "cursor": first["next_cursor"]}, headers=owner)
    second = following.json()
    assert following.status_code == 200 and second["next_cursor"] is None
    assert first["next_cursor"] and len(first["items"]) == 1 and len(second["items"]) == 2
    assert [item["session_id"] for item in first["items"] + second["items"]] == sorted(
        ids, reverse=True
    )

    for cursor in (foreign, v1_session, str(uuid.uuid4()), "invalid"):
        check_error(
            client.get(URL, params={"cursor": cursor}, headers=owner), 422, "invalid_request"
        )
    for limit in (0, 101):
        check_error(client.get(URL, params={"limit": limit}, headers=owner), 422, "invalid_request")


def test_validation_rejects_bad_keys_and_session_configuration(client):
    owner = sign_up(client, "owner@example.com")
    check_error(client.post(URL, headers=owner, json=PAYLOAD), 422, "invalid_request")
    for key in ("short", "x" * 129):
        check_error(create(client, owner, key), 422, "invalid_request")
    for changes in (
        {"mode": "targeted_drill"},
        {"level": "unknown"},
        {"answer_limit_seconds": 29},
        {"answer_limit_seconds": 601},
        {"answer_limit_seconds": "120"},
        {"title": " "},
        {"target_position": "x" * 161},
        {"user_id": str(uuid.uuid4())},
    ):
        check_error(
            create(client, owner, "validation-key", {**PAYLOAD, **changes}), 422, "invalid_request"
        )
    assert client.get(URL, headers=owner).json() == {"items": [], "next_cursor": None}
