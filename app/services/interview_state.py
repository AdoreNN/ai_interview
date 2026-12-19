from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.interview_session import InterviewSession, SessionStatus
from app.models.job import Job
from app.models.session_revision import SessionRevision
from app.schemas.interview_v2 import Interview, JobPointer, TranscriptionJobPointer
from app.services.attempts import release_attempt

TURN_JOB_TYPES = ("start_interview", "advance_interview")


def interview_start_snapshot(db: Session, session_id: UUID) -> dict | None:
    return db.scalar(
        select(Job.payload).where(
            Job.session_id == session_id, Job.job_type == "start_interview", Job.dedupe_key == "start"
        )
    )


def report_status(job: Job) -> Literal["ready", "pending", "failed"]:
    if job.status == "succeeded" and (job.result or {}).get("report") is not None:
        return "ready"
    if job.status in ("queued", "running"):
        return "pending"
    return "failed"


def current_interview(db: Session, session: InterviewSession) -> Interview:
    row = db.scalar(
        select(SessionRevision)
        .where(SessionRevision.session_id == session.id)
        .order_by(SessionRevision.revision.desc())
        .limit(1)
    )
    state = row.state if row else {}
    return Interview.model_validate(
        {
            **state,
            "session_id": session.id,
            "revision": row.revision if row else 0,
            "status": state.get("status", session.status.value),
        }
    )


def save_interview(db: Session, session: InterviewSession, state: Interview) -> None:
    session.status = SessionStatus(state.status)
    db.add(
        SessionRevision(
            session_id=session.id,
            revision=state.revision,
            state=state.model_dump(mode="json", exclude={"session_id", "revision"}),
        )
    )
    db.flush()


def fail_current_turn(db: Session, session: InterviewSession, job: Job) -> None:
    if session.api_version != 2 or session.status != SessionStatus.IN_PROGRESS:
        return
    state = current_interview(db, session)
    if (
        job.revision != state.revision
        or state.turn_job is None
        or state.turn_job.job_id != job.id
        or job.error["code"] == "conflict"
    ):
        return
    release_attempt(
        db,
        session.id,
        infrastructure_failure=job.error["code"] == "dependency_unavailable",
    )
    save_interview(
        db,
        session,
        state.model_copy(
            update={
                "revision": state.revision + 1,
                "status": "failed",
                "question": None,
                "turn_job": JobPointer.model_validate(job),
                "transcription_job": None,
            }
        ),
    )


def read_interview(db: Session, session: InterviewSession) -> Interview:
    state = current_interview(db, session)
    turn_id = state.turn_job.job_id if state.turn_job else None
    transcript_id = state.transcription_job.job_id if state.transcription_job else None
    job_ids = [jid for jid in (turn_id, transcript_id, state.report_job_id) if jid is not None]
    jobs = (
        {
            job.id: job
            for job in db.scalars(
                select(Job).where(Job.session_id == session.id, Job.id.in_(job_ids))
            )
        }
        if job_ids
        else {}
    )
    turn = jobs.get(turn_id)
    transcript = jobs.get(transcript_id)
    if state.question is not None:
        # Audio uploads must not advance the revision: the existing deadline job
        # and answer submission still refer to the open question's revision.
        latest = latest_transcription(db, session.id, state.question.question_id)
        if latest is not None:
            transcript = latest
        elif state.transcription_job is None or state.transcription_job.question_id != state.question.question_id:
            transcript = None
    report = jobs.get(state.report_job_id)
    return state.model_copy(
        update={
            "turn_job": JobPointer.model_validate(turn)
            if turn and turn.job_type in TURN_JOB_TYPES
            else None,
            "transcription_job": TranscriptionJobPointer(
                job_id=transcript.id, status=transcript.status,
                question_id=state.question.question_id,
            )
            if transcript and transcript.job_type == "transcribe" and state.question is not None
            else None,
            "report_job_id": report.id if report and report.job_type == "finalize_report" else None,
            "report_status": report_status(report) if report and report.job_type == "finalize_report"
            else "not_requested",
        }
    )


def latest_transcription(db: Session, session_id: UUID, question_id: UUID) -> Job | None:
    return db.scalar(
        select(Job).where(
            Job.session_id == session_id,
            Job.job_type == "transcribe",
            Job.payload["question_id"].as_string() == str(question_id),
        ).order_by(Job.available_at.desc(), Job.id.desc()).limit(1)
    )
