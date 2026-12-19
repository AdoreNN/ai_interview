import uuid
from hashlib import sha256

from fastapi import HTTPException, status
from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.models.session_creation import SessionCreation
from app.models.session_revision import SessionRevision
from app.models.user import User
from app.schemas.interview_session import (
    SessionCreate,
    V2SessionCreate,
    V2SessionResponse,
    V2SessionsResponse,
)
from app.schemas.interview_v2 import JobPointer


def create_interview_session(
    db: Session, current_user: User, payload: SessionCreate
) -> InterviewSession:
    interview = InterviewSession(user_id=current_user.id, **payload.model_dump())
    db.add(interview)
    db.commit()
    db.refresh(interview)
    return interview


def _owned_sessions(current_user: User, api_version: int):
    return select(InterviewSession).where(
        InterviewSession.user_id == current_user.id,
        InterviewSession.api_version == api_version,
    )


def list_interview_sessions(db: Session, current_user: User) -> list[InterviewSession]:
    statement = _owned_sessions(current_user, 1).order_by(
        InterviewSession.updated_at.desc(), InterviewSession.created_at.desc()
    )
    return list(db.scalars(statement).all())


def get_interview_session(
    db: Session,
    current_user: User,
    session_id: uuid.UUID,
    *,
    api_version: int = 1,
    lock: bool = False,
) -> InterviewSession:
    statement = _owned_sessions(current_user, api_version).where(InterviewSession.id == session_id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    interview = db.scalar(statement)
    if interview is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return interview


def selected_context_jobs(db: Session, session: InterviewSession) -> dict[str, Job | None]:
    context = session.resume_context or {}
    jobs = {}
    for kind, job_type in (("resume", "parse_resume"), ("portfolio", "analyze_portfolio")):
        selected = context.get(f"{kind}_job_id")
        if selected is None:
            continue
        try:
            job_id = uuid.UUID(selected)
        except (TypeError, ValueError, AttributeError):
            jobs[kind] = None
            continue
        jobs[kind] = db.scalar(
            select(Job).where(
                Job.id == job_id, Job.session_id == session.id, Job.job_type == job_type
            )
        )
    return jobs


def read_session(db: Session, session: InterviewSession) -> V2SessionResponse:
    data = V2SessionResponse.model_validate(session).model_dump()
    context = session.resume_context or {}
    selected = selected_context_jobs(db, session)
    for kind in ("resume", "portfolio"):
        job = selected.get(kind)
        if job is not None:
            data[f"{kind}_job"] = JobPointer.model_validate(job)
        if kind not in selected or (job is not None and job.status == "succeeded"):
            data[kind] = context.get(kind)
    if data["resume"] is not None:
        data["resume_version_id"] = context.get("resume_version_id")
    return V2SessionResponse.model_validate(data)


def create_v2_session(
    db: Session, user: User, payload: V2SessionCreate, key: str
) -> V2SessionResponse:
    request_hash = sha256(payload.model_dump_json().encode()).hexdigest()
    try:
        # A conflicting insert rolls back both the new session and its first revision.
        with db.begin_nested():
            session = InterviewSession(
                user_id=user.id,
                api_version=2,
                experience_level=payload.level,
                **payload.model_dump(exclude={"level"}),
            )
            db.add(session)
            db.flush()
            result = V2SessionResponse.model_validate(session)
            db.add(
                SessionRevision(
                    session_id=session.id,
                    revision=0,
                    state={"status": result.status},
                )
            )
            db.add(
                SessionCreation(
                    user_id=user.id,
                    idempotency_key=key,
                    request_hash=request_hash,
                    response=result.model_dump(mode="json"),
                )
            )
    except IntegrityError:
        saved = db.get(SessionCreation, (user.id, key))
        if saved is None:
            raise
        if saved.request_hash != request_hash:
            raise HTTPException(409, "Idempotency key already used with a different request")
        return V2SessionResponse.model_validate(saved.response)
    return result


def list_v2_sessions(
    db: Session, user: User, limit: int, cursor: uuid.UUID | None
) -> V2SessionsResponse:
    owned = _owned_sessions(user, 2)
    order = (InterviewSession.created_at, InterviewSession.id)
    page = owned.order_by(*(column.desc() for column in order))
    if cursor is not None:
        anchor = db.execute(
            owned.with_only_columns(*order).where(InterviewSession.id == cursor)
        ).one_or_none()
        if anchor is None:
            raise HTTPException(422, "Invalid cursor")
        page = page.where(tuple_(*order) < tuple(anchor))

    rows = db.scalars(page.limit(limit + 1)).all()
    items = [V2SessionResponse.model_validate(row) for row in rows[:limit]]
    return V2SessionsResponse(
        items=items,
        next_cursor=items[-1].session_id if len(rows) > limit else None,
    )
