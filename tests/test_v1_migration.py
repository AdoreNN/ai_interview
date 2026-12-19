"""API-00: exercise the original client contract across a populated MVP upgrade."""

import uuid

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.models.attempt import AttemptReservation
from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.services.attempts import reserve_attempt
from app.services.jobs import enqueue_job
from tests.test_sessions import VALID_SESSION, auth, register
from tests.test_sessions_v2 import create

MVP = "20261002_0002"
VERSIONED = "20261213_0003"


@pytest.fixture
def reset_database() -> Config:
    # Build the MVP schema from Alembic instead of the current ORM metadata.
    Base.metadata.drop_all(engine)
    config = Config("alembic.ini")
    command.stamp(config, "base", purge=True)
    command.upgrade(config, MVP)
    return config


def test_resume_mvp_after_upgrade(client, reset_database, monkeypatch):
    config = reset_database
    owner = register(client, "mvp@example.com")
    headers = auth(owner["access_token"])
    active, completed = uuid.uuid4(), uuid.uuid4()
    messages = [
        {"role": "assistant", "content": "Как вы проверили результат?"},
        {"role": "user", "content": "Сравнил время ответа."},
        {"role": "assistant", "content": "Что показал план запроса?"},
    ]
    log = [{"skill": "hr.results", "score": 8, "reason": "Есть измерение."}]
    state = {
        "session_id": str(active),
        "messages": messages,
        "evaluation_log": log,
        "current_question": messages[-1]["content"],
        "pending_skill": "tech.sql",
        "hr_count": 1,
        "max_hr": 1,
        "tech_count": 1,
        "max_tech": 1,
        "manager_count": 0,
        "max_manager": 0,
        "skills": {"hr.results": [8]},
    }
    feedback = {
        "skill_averages": {"hr.results": 8},
        "analyst": {"feedback": {"summary": "Хорошо."}},
    }
    finished = {
        "session_id": str(completed),
        "messages": messages[:2],
        "evaluation_log": log,
        "finished": True,
        "final_feedback": feedback,
    }
    resume = {"parsed_resume": {"resume_topics": ["SQL"]}}
    sessions = InterviewSession.__table__
    with engine.begin() as conn:
        for sid, status, snapshot in [
            (active, "in_progress", state),
            (completed, "completed", finished),
        ]:
            conn.execute(
                sessions.insert().values(
                    **VALID_SESSION,
                    id=sid,
                    user_id=uuid.UUID(owner["id"]),
                    status=status,
                    resume_context=resume,
                    interview_state=snapshot,
                )
            )

    command.upgrade(config, "head")
    command.downgrade(config, VERSIONED)
    assert "refresh_sessions" not in sa.inspect(engine).get_table_names()
    command.downgrade(config, MVP)
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    with engine.connect() as conn:
        rows = {row.id: row for row in conn.execute(sa.select(sessions))}
        assert set(rows) == {active, completed}
        assert all(row.api_version == 1 and row.resume_context == resume for row in rows.values())
        assert rows[active].interview_state == state
        assert rows[completed].interview_state == finished

    login = client.post(
        "/api/v1/auth/sign-in", json={"email": owner["email"], "password": "secure-password"}
    )
    assert login.status_code == 200 and login.json()["id"] == owner["id"]
    listing = client.get("/api/v1/sessions", headers=headers).json()
    assert {item["id"] for item in listing} == {str(active), str(completed)}
    assert all(
        item["has_resume"] and item["interview_started"] and "api_version" not in item
        for item in listing
    )

    url = f"/api/v1/sessions/{active}/interview"
    turn = client.get(url, headers=headers).json()
    assert turn["current_question"] == state["current_question"]
    assert turn["messages"] == messages and turn["evaluation_log"] == log
    assert client.post(f"{url}/start", headers=headers).status_code == 409
    monkeypatch.setattr("app.services.analyst.build_feedback", lambda state: None)
    answer = "Используется индекс."
    result = client.post(f"{url}/answer", headers=headers, json={"answer": answer})
    assert result.status_code == 200
    final = result.json()
    assert final["status"] == "completed"
    assert final["messages"][:4] == [*messages, {"role": "user", "content": answer}]
    assert final["evaluation_log"][0] == log[0]
    assert final["evaluation_log"][1]["skill"] == "tech.sql"
    assert client.get(url, headers=headers).json() == final

    report_url = f"/api/v1/sessions/{completed}/interview"
    assert (
        client.post(f"{report_url}/answer", headers=headers, json={"answer": answer}).status_code
        == 409
    )
    report = client.get(report_url, headers=headers).json()
    assert report["final_feedback"] == feedback
    assert report["messages"] == finished["messages"]


def test_v2_sessions_are_inaccessible_to_v1_and_block_downgrade(client, reset_database):
    owner = register(client, "mixed@example.com")
    headers = auth(owner["access_token"])
    config = reset_database
    command.upgrade(config, "head")

    sessions = InterviewSession.__table__
    login = client.post(
        "/api/v2/auth/sign-in", json={"email": owner["email"], "password": "secure-password"}
    )
    assert login.status_code == 200 and login.json()["user_id"] == owner["id"]
    refreshed = client.post("/api/v2/auth/refresh")
    assert refreshed.status_code == 200
    v2_headers = auth(refreshed.json()["access_token"])
    added = create(client, v2_headers, "migrated-session")
    assert added.status_code == 201
    sid = uuid.UUID(added.json()["session_id"])
    view = client.get(f"/api/v2/sessions/{sid}", headers=v2_headers)
    assert view.status_code == 200 and view.json() == added.json()
    with SessionLocal.begin() as db:
        assert reserve_attempt(db, sid).source == "free"
        job_id = enqueue_job(
            db,
            session_id=sid,
            job_type="start_interview",
            dedupe_key="migrated-start",
            payload={},
            revision=0,
        ).id
    with pytest.raises(RuntimeError, match="attempt records exist"):
        command.downgrade(config, "20261218_0006")
    with SessionLocal.begin() as db:
        reservation = db.get_one(AttemptReservation, sid)
        assert reservation.status == "reserved"
        db.delete(reservation)
    with pytest.raises(RuntimeError, match="jobs exist"):
        command.downgrade(config, "20261218_0005")
    with SessionLocal.begin() as db:
        job = db.get_one(Job, job_id)
        assert job.status == "queued" and job.session_id == sid
        db.delete(job)

    created = client.post("/api/v1/sessions", headers=headers, json=VALID_SESSION)
    assert created.status_code == 201
    assert client.get("/api/v1/sessions", headers=headers).json() == [created.json()]
    url = f"/api/v1/sessions/{sid}"
    assert client.get(url, headers=headers).status_code == 404
    assert client.get(f"{url}/interview", headers=headers).status_code == 404
    assert client.post(f"{url}/interview/start", headers=headers).status_code == 404
    assert (
        client.post(f"{url}/interview/answer", headers=headers, json={"answer": "test"}).status_code
        == 404
    )
    assert (
        client.post(f"{url}/feedback/chat", headers=headers, json={"question": "test"}).status_code
        == 404
    )
    assert (
        client.post(
            f"{url}/resume",
            headers=headers,
            files={"file": ("stub.pdf", b"pdf", "application/pdf")},
        ).status_code
        == 404
    )

    with pytest.raises(RuntimeError, match="v2 sessions"):
        command.downgrade(config, MVP)
    with engine.connect() as conn:
        row = conn.execute(sa.select(sessions).where(sessions.c.id == sid)).one()
        assert row.api_version == 2 and row.interview_state is None and row.resume_context is None
