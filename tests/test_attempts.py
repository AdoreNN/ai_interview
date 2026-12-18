import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.db.session import SessionLocal, engine
from app.models.attempt import AttemptBalance, AttemptReservation
from app.models.interview_session import InterviewSession, SessionStatus
from app.models.job import Job
from app.services.attempts import release_attempt, reserve_attempt, spend_attempt
from app.services.jobs import enqueue_job
from tests.test_auth_v2 import FIXTURES, check_error
from tests.test_sessions_v2 import create, sign_up

URL = "/api/v2/billing/entitlements"


@pytest.fixture
def owner(client):
    return sign_up(client, "attempts@example.com")


def create_sessions(client, headers, count):
    for i in range(count):
        result = create(client, headers, f"attempt-session-{i}")
        assert result.status_code == 201
        yield uuid.UUID(result.json()["session_id"])


def balance(client, headers):
    result = client.get(URL, headers=headers)
    assert result.status_code == 200
    return result.json()


def user_id(db, session_id):
    return db.get_one(InterviewSession, session_id).user_id


def test_entitlements_match_fixture_and_are_private(client, owner):
    assert balance(client, owner) == FIXTURES["free-attempt"]
    check_error(client.get(URL), 401, "unauthenticated")
    (session_id,) = create_sessions(client, owner, 1)
    with SessionLocal.begin() as db:
        reserve_attempt(db, session_id)

    assert balance(client, owner) == {
        **FIXTURES["free-attempt"],
        "free_available": False,
        "pending_reservations": 1,
    }
    outsider = sign_up(client, "outsider@example.com")
    assert balance(client, outsider) == FIXTURES["free-attempt"]


def test_priority_and_insufficient_credit(client, owner):
    unlimited, free, paid, denied = create_sessions(client, owner, 4)
    subscription_id = uuid.uuid4()
    until = datetime.now(UTC) + timedelta(days=1)
    with SessionLocal.begin() as db:
        account = AttemptBalance(
            user_id=user_id(db, unlimited),
            subscription_id=subscription_id,
            unlimited_until=until,
            available_pack_credits=1,
        )
        db.add(account)
        assert reserve_attempt(db, unlimited).source == "unlimited"
    status = balance(client, owner)
    assert status["subscription_id"] == str(subscription_id)
    assert datetime.fromisoformat(status["unlimited_until"]) == until
    assert status["free_available"] and status["available_pack_credits"] == 1

    with SessionLocal.begin() as db:
        db.get_one(AttemptBalance, user_id(db, free)).unlimited_until = until - timedelta(days=2)
        assert reserve_attempt(db, free).source == "free"
        assert reserve_attempt(db, paid).source == "pack"
        assert reserve_attempt(db, paid).source == "pack"

    with pytest.raises(HTTPException) as rejection, SessionLocal.begin() as db:
        reserve_attempt(db, denied)
        enqueue_job(
            db, session_id=denied, job_type="start_interview", dedupe_key="start", payload={}
        )
    assert rejection.value.status_code == 402
    assert balance(client, owner) == {
        **FIXTURES["free-attempt"],
        "free_available": False,
        "pending_reservations": 3,
    }
    with SessionLocal() as db:
        assert db.get(AttemptReservation, denied) is None
        assert db.scalar(select(func.count()).select_from(Job)) == 0


def test_unused_attempt_releases_and_cannot_be_charged_later(client, owner):
    first, next_session = create_sessions(client, owner, 2)
    with SessionLocal.begin() as db:
        assert reserve_attempt(db, first).source == "free"
        release_attempt(db, first)
        release_attempt(db, first, infrastructure_failure=True)
        assert reserve_attempt(db, next_session).source == "free"

    with pytest.raises(HTTPException) as rejection, SessionLocal.begin() as db:
        spend_attempt(db, first, kind="answer", event_id=uuid.uuid4())
    assert rejection.value.status_code == 409
    with SessionLocal() as db:
        released = db.get_one(AttemptReservation, first)
        assert released.status == "released" and released.charge_event_id is None


def test_paid_credit_is_consumed_once_and_compensated_only_on_terminal_failure(client, owner):
    free, paid, next_session = create_sessions(client, owner, 3)
    answer = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(AttemptBalance(user_id=user_id(db, paid), available_pack_credits=1))
        reserve_attempt(db, free)
        spend_attempt(db, free, kind="final_code", event_id=uuid.uuid4())
        assert reserve_attempt(db, paid).source == "pack"
        spend_attempt(db, paid, kind="answer", event_id=answer)
        spent = spend_attempt(db, paid, kind="final_code", event_id=uuid.uuid4())
        assert (spent.status, spent.charge_kind, spent.charge_event_id) == (
            "spent",
            "answer",
            answer,
        )
        release_attempt(db, paid)
        assert spent.status == "spent"

    assert balance(client, owner)["available_pack_credits"] == 0
    with SessionLocal.begin() as db:
        release_attempt(db, paid, infrastructure_failure=True)
        release_attempt(db, paid, infrastructure_failure=True)
        compensated = db.get_one(AttemptReservation, paid)
        assert compensated.status == "compensated" and compensated.charge_event_id == answer

    assert balance(client, owner)["available_pack_credits"] == 1
    with SessionLocal.begin() as db:
        assert reserve_attempt(db, next_session).source == "pack"
        release_attempt(db, next_session)
        release_attempt(db, next_session)
    assert balance(client, owner)["available_pack_credits"] == 1


def test_job_failure_rolls_back_session_and_reservation(client, owner):
    (session_id,) = create_sessions(client, owner, 1)
    with pytest.raises(IntegrityError), SessionLocal.begin() as db:
        reserve_attempt(db, session_id)
        db.get_one(InterviewSession, session_id).status = SessionStatus.IN_PROGRESS
        enqueue_job(
            db,
            session_id=session_id,
            job_type="start_interview",
            dedupe_key="start",
            payload={},
            max_attempts=0,
        )
    with SessionLocal() as db:
        assert db.get_one(InterviewSession, session_id).status == SessionStatus.CREATED
        assert db.get(AttemptReservation, session_id) is None
        assert db.scalar(select(func.count()).select_from(Job)) == 0
    assert balance(client, owner) == FIXTURES["free-attempt"]


def test_two_sessions_cannot_reserve_one_free_attempt(client, owner):
    if engine.dialect.name != "postgresql":
        pytest.skip("Account row locks require PostgreSQL")
    sessions = list(create_sessions(client, owner, 2))
    barrier = Barrier(2)

    def try_reserve(session_id):
        barrier.wait(timeout=5)
        try:
            with SessionLocal.begin() as db:
                return reserve_attempt(db, session_id).source
        except HTTPException as error:
            assert error.status_code == 402
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(try_reserve, sessions)) == ["denied", "free"]
    assert balance(client, owner)["pending_reservations"] == 1


def test_answer_and_final_code_race_records_one_charge(client, owner):
    if engine.dialect.name != "postgresql":
        pytest.skip("Session row locks require PostgreSQL")
    (session_id,) = create_sessions(client, owner, 1)
    with SessionLocal.begin() as db:
        reserve_attempt(db, session_id)
    barrier = Barrier(2)
    inputs = [("answer", uuid.uuid4()), ("final_code", uuid.uuid4())]

    def charge(event):
        kind, event_id = event
        barrier.wait(timeout=5)
        with SessionLocal.begin() as db:
            reservation = spend_attempt(db, session_id, kind=kind, event_id=event_id)
            return reservation.charge_kind, reservation.charge_event_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(charge, inputs)
    assert first == second and first in inputs
    with SessionLocal.begin() as db:
        release_attempt(db, session_id, infrastructure_failure=True)
        release_attempt(db, session_id, infrastructure_failure=True)
        assert db.get_one(AttemptReservation, session_id).status == "compensated"
    assert balance(client, owner) == FIXTURES["free-attempt"]
