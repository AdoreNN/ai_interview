import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import DateTime, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import DeadlinePassed, Error
from app.models.interview_mutation import InterviewMutation
from app.models.interview_session import InterviewSession, SessionStatus
from app.models.job import Job
from app.schemas.interview_v2 import (
    Interview,
    InterviewTurn,
    JobPointer,
    JobResponse,
    Question,
    Stage,
    UserTurn,
)
from app.services.attempts import release_attempt, reserve_attempt, spend_attempt
from app.services.interview_state import current_interview, save_interview
from app.services.jobs import enqueue_job
from app.services.sessions import selected_context_jobs


def mutate_interview[ResponseT: BaseModel](
    db: Session,
    session: InterviewSession,
    operation: Literal["start", "turn", "cancel"],
    key: str,
    model: type[ResponseT],
    apply: Callable[[], ResponseT],
    payload: BaseModel | None = None,
) -> ResponseT:
    body = payload.model_dump_json() if payload is not None else ""
    fingerprint = sha256(f"{session.id}:{body}".encode()).hexdigest()
    identity = (session.user_id, operation, key)

    def replay(saved: InterviewMutation) -> ResponseT:
        if saved.request_hash != fingerprint:
            raise HTTPException(409, "Idempotency key already used with a different request")
        return model.model_validate(saved.response)

    saved = db.get(InterviewMutation, identity)
    if saved is not None:
        return replay(saved)

    try:
        # Own the key before applying side effects, including requests for different sessions.
        with db.begin_nested():
            record = InterviewMutation(
                user_id=session.user_id,
                operation=operation,
                idempotency_key=key,
                request_hash=fingerprint,
                response={},
            )
            db.add(record)
            db.flush()
            result = apply()
            record.response = result.model_dump(mode="json")
    except IntegrityError:
        saved = db.get(InterviewMutation, identity)
        if saved is None:
            raise
        return replay(saved)
    return result


def _now(db: Session) -> datetime:
    return db.execute(select(func.clock_timestamp(type_=DateTime(timezone=True)))).scalar_one()


def _start_context(db: Session, session: InterviewSession) -> dict:
    stored = session.resume_context or {}
    context = {}
    selected = selected_context_jobs(db, session)
    for kind in ("resume", "portfolio"):
        if kind in selected:
            job = selected[kind]
            if job is None or job.status in ("queued", "running"):
                raise HTTPException(409, "Selected interview context is still being prepared")
            if job.status == "failed":
                continue
        if stored.get(kind) is not None:
            context[kind] = stored[kind]

    if session.mode == "portfolio_defense" and not any(
        item.get("status") == "ready" and item.get("evidence_ids")
        for item in context.get("portfolio", {}).get("sources", [])
    ):
        raise HTTPException(409, "Portfolio defense requires a ready portfolio source")
    return context


def start_interview(db: Session, session: InterviewSession) -> JobResponse:
    if session.status != SessionStatus.CREATED:
        raise HTTPException(409, "Interview already started or closed")
    context = _start_context(db, session)
    reserve_attempt(db, session.id)
    previous = current_interview(db, session)
    state = previous.model_copy(update={"revision": previous.revision + 1, "status": "in_progress"})
    job = enqueue_job(
        db,
        session_id=session.id,
        job_type="start_interview",
        dedupe_key="start",
        revision=state.revision,
        payload={
            "target_position": session.target_position,
            "level": session.experience_level.value,
            "mode": session.mode,
            "context": context,
        },
    )
    save_interview(db, session, state.model_copy(update={"turn_job": JobPointer.model_validate(job)}))
    return JobResponse.model_validate(job)


def _record_turn(
    db: Session,
    session: InterviewSession,
    state: Interview,
    turn: InterviewTurn,
) -> JobResponse:
    updated = state.model_copy(
        update={
            "revision": state.revision + 1,
            "question": None,
            "transcription_job": None,
            "turns": [*state.turns, turn],
        }
    )
    job = enqueue_job(
        db,
        session_id=session.id,
        job_type="advance_interview",
        dedupe_key=str(turn.question.question_id),
        revision=updated.revision,
        payload={"input_kind": turn.response_kind, "turn": turn.model_dump(mode="json")},
    )
    save_interview(db, session, updated.model_copy(update={"turn_job": JobPointer.model_validate(job)}))
    return JobResponse.model_validate(job)


def answer_interview(db: Session, session: InterviewSession, payload: UserTurn) -> JobResponse:
    state = current_interview(db, session)
    if state.status != "in_progress":
        raise HTTPException(409, "Interview is not active")
    now = _now(db)
    question = state.question
    if question is None or payload.question_id != question.question_id:
        if any(
            turn.question.question_id == payload.question_id and now >= turn.question.deadline_at
            for turn in state.turns
        ):
            raise DeadlinePassed()
        raise HTTPException(409, "Question is no longer open")
    if now >= question.deadline_at:
        raise DeadlinePassed()

    message_id = uuid.uuid4()
    spend_attempt(db, session.id, kind="answer", event_id=message_id)
    turn = InterviewTurn(
        question=question,
        response_kind="answer",
        answer=payload.answer,
        answer_message_id=message_id,
    )
    return _record_turn(db, session, state, turn)


def cancel_interview(db: Session, session: InterviewSession) -> Interview:
    if session.status not in (SessionStatus.CREATED, SessionStatus.IN_PROGRESS):
        raise HTTPException(409, "Interview is already closed")
    previous = current_interview(db, session)
    release_attempt(db, session.id)
    db.execute(
        update(Job)
        .where(
            Job.session_id == session.id,
            Job.job_type.in_(("start_interview", "advance_interview", "timeout_question")),
            Job.status.in_(("queued", "running")),
        )
        .values(
            status="failed",
            lease_token=None,
            lease_expires_at=None,
            error=Error(
                code="conflict", message="Interview cancelled", trace_id=str(uuid.uuid4())
            ).model_dump(),
        )
    )
    state = previous.model_copy(
        update={
            "revision": previous.revision + 1,
            "status": "cancelled",
            "question": None,
            "turn_job": None,
            "transcription_job": None,
        }
    )
    save_interview(db, session, state)
    return state


def _lock_session(db: Session, session_id: uuid.UUID) -> InterviewSession:
    return db.execute(
        select(InterviewSession)
        .where(InterviewSession.id == session_id, InterviewSession.api_version == 2)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def open_question(
    db: Session,
    session_id: uuid.UUID,
    *,
    stage: Stage,
    topic: str,
    prompt: str,
    source_ids: list[uuid.UUID],
    interview: Interview | None = None,
) -> Question:
    session = _lock_session(db, session_id)
    previous = current_interview(db, session)
    if previous.status != "in_progress" or previous.question is not None:
        raise HTTPException(409, "Cannot open a question in the current state")
    opened_at = _now(db)
    question = Question(
        question_id=uuid.uuid4(),
        stage=stage,
        topic=topic,
        prompt=prompt,
        source_ids=source_ids,
        opened_at=opened_at,
        deadline_at=opened_at + timedelta(seconds=session.answer_limit_seconds),
    )
    state = (interview or previous).model_copy(
        update={
            "revision": previous.revision + 1,
            "question": question,
        }
    )
    save_interview(db, session, state)
    enqueue_job(
        db,
        session_id=session_id,
        job_type="timeout_question",
        dedupe_key=str(question.question_id),
        revision=state.revision,
        available_at=question.deadline_at,
        payload={"question_id": str(question.question_id)},
    )
    return question


def finish_interview(db: Session, interview: Interview, snapshot: dict) -> None:
    session = _lock_session(db, interview.session_id)
    release_attempt(db, session.id)
    revision = interview.revision + 1
    messages = []
    evaluations = []
    for turn in interview.turns:
        messages.append({"role": "assistant", "content": turn.question.prompt})
        if turn.answer is not None:
            messages.append({"role": "user", "content": turn.answer})
        if turn.score is not None:
            evaluations.append({
                "skill": f"{turn.question.stage}.{turn.question.topic}",
                "score": turn.score,
                "reason": turn.reason or "",
            })
    report = enqueue_job(
        db,
        session_id=session.id,
        job_type="finalize_report",
        dedupe_key=str(revision),
        revision=revision,
        payload={"interview": {
            "session_id": str(session.id),
            "revision": revision,
            "finished": True,
            "target_position": snapshot["target_position"],
            "experience_level": snapshot["level"],
            "turns": [turn.model_dump(mode="json") for turn in interview.turns],
            "messages": messages,
            "evaluation_log": evaluations,
        }},
    )
    save_interview(db, session, interview.model_copy(update={
        "revision": revision, "report_job_id": report.id, "report_status": "pending",
    }))


def timeout_question(db: Session, session_id: uuid.UUID, question_id: uuid.UUID) -> None:
    session = _lock_session(db, session_id)
    state = current_interview(db, session)
    question = state.question
    if (
        state.status != "in_progress"
        or question is None
        or question.question_id != question_id
        or _now(db) < question.deadline_at
    ):
        raise HTTPException(409, "Question is not due for timeout")
    _record_turn(db, session, state, InterviewTurn(question=question, response_kind="timeout"))
