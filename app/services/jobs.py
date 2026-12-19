import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import DateTime, and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import Error
from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.models.session_revision import SessionRevision
from app.services.interview_state import TURN_JOB_TYPES, fail_current_turn


@dataclass(frozen=True)
class JobLease:
    job_id: uuid.UUID
    session_id: uuid.UUID
    job_type: str
    payload: dict
    revision: int | None
    token: uuid.UUID
    expires_at: datetime


def enqueue_job(
    db: Session,
    *,
    session_id: uuid.UUID,
    job_type: str,
    dedupe_key: str,
    payload: dict,
    revision: int | None = None,
    available_at: datetime | None = None,
    max_attempts: int = 3,
) -> Job:
    if available_at is not None and available_at.utcoffset() is None:
        raise ValueError("available_at must include a timezone")
    if not job_type.strip() or not dedupe_key.strip():
        raise ValueError("Job type and deduplication key are required")

    try:
        # Keep the caller's transaction usable when concurrent producers use the same key.
        with db.begin_nested():
            job = Job(
                session_id=session_id,
                job_type=job_type,
                dedupe_key=dedupe_key,
                payload=payload,
                revision=revision,
                available_at=available_at,
                max_attempts=max_attempts,
            )
            db.add(job)
            db.flush()
    except IntegrityError:
        job = db.scalar(
            select(Job).where(
                Job.session_id == session_id,
                Job.job_type == job_type,
                Job.dedupe_key == dedupe_key,
            )
        )
        if job is None:
            raise
    return job


def _terminal_error(code: str, message: str) -> dict:
    return Error(code=code, message=message, trace_id=str(uuid.uuid4())).model_dump()


def _release(job: Job, status: str) -> None:
    job.status = status
    job.lease_token = None
    job.lease_expires_at = None


def _lock_session(
    db: Session, session_id: uuid.UUID, *, skip_locked: bool = False
) -> InterviewSession | None:
    return db.scalar(
        select(InterviewSession)
        .where(InterviewSession.id == session_id)
        .with_for_update(skip_locked=skip_locked)
        .execution_options(populate_existing=True)
    )


def _fail_terminal(db: Session, job: Job, error: dict, session: InterviewSession | None) -> None:
    _release(job, "failed")
    job.error = error
    if session is not None:
        fail_current_turn(db, session, job)
    db.flush()


def claim_job(
    db: Session,
    lease_for: timedelta,
    *,
    job_types: Collection[str] | None = None,
    exhausted_blob_jobs: list[Job] | None = None,
) -> JobLease | None:
    if lease_for <= timedelta(0):
        raise ValueError("Lease duration must be positive")

    now = func.statement_timestamp()
    eligible = (
        select(Job)
        .where(
            or_(
                and_(Job.status == "queued", Job.available_at <= now),
                and_(Job.status == "running", Job.lease_expires_at <= now),
            )
        )
        .order_by(Job.available_at, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if job_types is not None:
        eligible = eligible.where(Job.job_type.in_(job_types))
    while (job := db.scalar(eligible)) is not None:
        if job.attempts == job.max_attempts:
            session = None
            if job.job_type in TURN_JOB_TYPES:
                # This claim already holds the Job lock. Never wait for the session here.
                session = _lock_session(db, job.session_id, skip_locked=True)
                if session is None:
                    eligible = eligible.where(Job.id != job.id)
                    continue
            _fail_terminal(
                db,
                job,
                _terminal_error("dependency_unavailable", "Job attempt budget exhausted"),
                session,
            )
            if exhausted_blob_jobs is not None and "blob" in job.payload:
                exhausted_blob_jobs.append(job)
            continue

        token = uuid.uuid4()
        expires_at = (
            db.scalar(select(func.clock_timestamp(type_=DateTime(timezone=True)))) + lease_for
        )
        job.status = "running"
        job.lease_token = token
        job.lease_expires_at = expires_at
        job.attempts += 1
        db.flush()
        return JobLease(
            job.id, job.session_id, job.job_type, job.payload, job.revision, token, expires_at
        )
    return None


def _lock_lease(db: Session, lease: JobLease) -> Job | None:
    return db.scalar(
        select(Job)
        .where(
            Job.id == lease.job_id,
            Job.session_id == lease.session_id,
            Job.status == "running",
            Job.lease_token == lease.token,
            Job.lease_expires_at > func.clock_timestamp(),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _lease_is_live(db: Session, job: Job) -> bool:
    # Lock waits and version checks can run past expiry.
    return db.execute(
        select(Job.lease_expires_at > func.clock_timestamp()).where(Job.id == job.id)
    ).scalar_one()


def complete_job(
    db: Session,
    lease: JobLease,
    result: dict,
    *,
    is_current: Callable[[Job], bool] | None = None,
) -> bool:
    db.flush()
    # Serialize publication with writers of the session and its revisions.
    db.scalar(
        select(InterviewSession.id).where(InterviewSession.id == lease.session_id).with_for_update()
    )
    job = _lock_lease(db, lease)
    if job is None:
        return False

    if job.revision is None and is_current is None:
        raise ValueError("A resource version check is required for jobs without a session revision")

    obsolete = False
    if job.revision is not None:
        current = db.scalar(
            select(func.max(SessionRevision.revision)).where(
                SessionRevision.session_id == job.session_id,
            )
        )
        obsolete = current != job.revision
    obsolete = obsolete or (is_current is not None and not is_current(job))
    if not _lease_is_live(db, job):
        return False
    if obsolete:
        _release(job, "failed")
        job.error = _terminal_error("conflict", "Job targets an obsolete resource version")
        db.flush()
        return False

    _release(job, "succeeded")
    job.result = result
    db.flush()
    return True


def fail_job(
    db: Session, lease: JobLease, error: Error, *, retry_at: datetime | None = None
) -> bool:
    if retry_at is not None and retry_at.utcoffset() is None:
        raise ValueError("retry_at must include a timezone")

    session = _lock_session(db, lease.session_id) if lease.job_type in TURN_JOB_TYPES else None
    job = _lock_lease(db, lease)
    if job is None or not _lease_is_live(db, job):
        return False

    if retry_at is not None and job.attempts < job.max_attempts:
        _release(job, "queued")
        job.available_at = retry_at
    else:
        _fail_terminal(db, job, error.model_dump(), session)
    db.flush()
    return True
