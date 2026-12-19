from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.schemas.interview_v2 import Interview, JobResponse
from app.services.interview_state import (
    current_interview,
    report_status,
    save_interview,
)
from app.services.jobs import enqueue_job


def report_job(db: Session, state: Interview) -> Job:
    if state.status == "completed" and state.report_job_id is not None:
        job = db.scalar(
            select(Job).where(
                Job.id == state.report_job_id,
                Job.session_id == state.session_id,
                Job.job_type == "finalize_report",
            )
        )
        if job is not None:
            return job
    raise HTTPException(409, "The session has no report job")


def ready_report_job(db: Session, session: InterviewSession) -> Job:
    job = report_job(db, current_interview(db, session))
    if report_status(job) != "ready":
        raise HTTPException(409, "The report is not ready")
    return job


def enqueue_report(
    db: Session, session: InterviewSession, state: Interview, payload: dict,
) -> JobResponse:
    revision = state.revision + 1
    job = enqueue_job(
        db, session_id=session.id, job_type="finalize_report", dedupe_key=str(revision),
        revision=revision, payload=payload,
    )
    save_interview(db, session, state.model_copy(update={
        "revision": revision, "report_job_id": job.id, "report_status": "pending",
    }))
    return JobResponse.model_validate(job)


def retry_report(db: Session, session: InterviewSession) -> JobResponse:
    state = current_interview(db, session)
    previous = report_job(db, state)
    if report_status(previous) != "failed":
        raise HTTPException(409, "The report is already pending or ready")
    return enqueue_report(db, session, state, previous.payload)
