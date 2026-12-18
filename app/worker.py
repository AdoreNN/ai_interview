import logging
import signal
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from threading import Event
from time import monotonic, time

import httpx
from sqlalchemy import DateTime, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.worker_graph import (
    INTERVIEWER_TIMEOUT_SECONDS,
    prepare_turn,
    worker_graph,
)
from app.core.config import get_settings
from app.core.errors import Error
from app.db.session import SessionLocal
from app.models.interview_session import InterviewSession, SessionStatus
from app.models.job import Job
from app.schemas.interview_v2 import InterviewTurn
from app.services.analyst import request_feedback
from app.services.blobs import ORPHAN_TTL_SECONDS, get_blob_store
from app.services.interview_state import current_interview
from app.services.interviews_v2 import finish_interview, open_question, timeout_question
from app.services.jobs import JobLease, claim_job, complete_job, fail_job
from grillo_service_auth import service_secret

logger = logging.getLogger(__name__)
RETRY_DELAY = timedelta(seconds=5)


class InvalidJobInput(ValueError):
    pass


@dataclass(frozen=True)
class JobOutput:
    result: dict[str, str]
    publish: Callable[[Session], None]
    is_current: Callable[[Session, Job], bool] | None = None


def finalize_report(lease: JobLease) -> JobOutput:
    snapshot = lease.payload.get("interview")
    if (
        lease.revision is None
        or not isinstance(snapshot, dict)
        or snapshot.get("session_id") != str(lease.session_id)
        or snapshot.get("finished") is not True
    ):
        raise InvalidJobInput("A finished interview snapshot is required")

    report = request_feedback(snapshot)

    def is_current(db: Session, job: Job) -> bool:
        session = db.get_one(InterviewSession, job.session_id)
        return session.api_version == 2 and session.status == SessionStatus.COMPLETED

    def publish(db: Session) -> None:
        session = db.get_one(InterviewSession, lease.session_id)
        state = session.interview_state or snapshot
        feedback = state.get("final_feedback") or {}
        session.interview_state = {**state, "final_feedback": {**feedback, "analyst": report}}

    return JobOutput(
        result={
            "resource_type": "report",
            "resource_id": str(lease.session_id),
            "href": f"/api/v2/sessions/{lease.session_id}/report",
        },
        publish=publish,
        is_current=is_current,
    )


def interview_result(session_id: uuid.UUID) -> dict[str, str]:
    return {
        "resource_type": "interview",
        "resource_id": str(session_id),
        "href": f"/api/v2/sessions/{session_id}/interview",
    }


def interview_turn(lease: JobLease) -> JobOutput:
    result = interview_result(lease.session_id)
    with SessionLocal() as db:
        session = db.get_one(InterviewSession, lease.session_id)
        interview = current_interview(db, session)
        if (
            session.api_version != 2 or interview.status != "in_progress" or interview.question is not None
            or interview.revision != lease.revision or interview.turn_job is None
            or interview.turn_job.job_id != lease.job_id
        ):
            return JobOutput(result, lambda db: None, is_current=lambda db, job: False)
        snapshot = lease.payload if lease.job_type == "start_interview" else db.scalar(
            select(Job.payload).where(
                Job.session_id == lease.session_id, Job.job_type == "start_interview", Job.dedupe_key == "start"
            )
        )

    if snapshot is None:
        raise InvalidJobInput("Interview context snapshot is missing")
    try:
        pending = None
        if lease.job_type == "advance_interview":
            pending = InterviewTurn.model_validate(lease.payload["turn"])
            if pending != interview.turns[-1] or pending.response_kind != lease.payload["input_kind"]:
                raise ValueError("The accepted turn is missing")
        seed = prepare_turn(interview, lease.job_id, snapshot, pending)
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise InvalidJobInput("Invalid interview snapshot") from exc

    turn = worker_graph.invoke(seed)

    def publish(db: Session) -> None:
        updated = turn["interview"]
        proposal = turn["next_question"]
        if proposal is None:
            finish_interview(db, updated, snapshot)
            return
        open_question(
            db, lease.session_id, stage=updated.stages[turn["stage_index"]].stage,
            topic=proposal.topic, prompt=proposal.prompt, source_ids=proposal.source_ids,
            interview=updated,
        )

    return JobOutput(result, publish)


def expire_question(lease: JobLease) -> JobOutput:
    try:
        question_id = uuid.UUID(lease.payload["question_id"])
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise InvalidJobInput("A question identifier is required") from exc
    if lease.revision is None:
        raise InvalidJobInput("A question revision is required")

    return JobOutput(
        result=interview_result(lease.session_id),
        publish=lambda db: timeout_question(db, lease.session_id, question_id),
    )


HANDLERS = {
    "start_interview": interview_turn,
    "advance_interview": interview_turn,
    "timeout_question": expire_question,
    "finalize_report": finalize_report,
}


def _failure(exc: Exception) -> tuple[Error, bool]:
    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
    invalid = isinstance(exc, InvalidJobInput) or status in (400, 404, 409, 413, 415, 422)
    temporary = status in (408, 429, 500, 502, 503, 504) or isinstance(
        exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
    )
    return Error(
        code="invalid_request" if invalid else "dependency_unavailable",
        message="Invalid job input" if invalid else "Job execution failed",
        trace_id=str(uuid.uuid4()),
    ), temporary


def _terminal_blob(db: Session, lease: JobLease) -> bool:
    return "blob" in lease.payload and db.scalar(
        select(Job.status).where(Job.id == lease.job_id)
    ) in ("succeeded", "failed")


def _delete_blob(job_id: uuid.UUID, payload: dict) -> None:
    metadata = payload.get("blob")
    if not isinstance(metadata, dict) or not isinstance(metadata.get("object_key"), str):
        return
    try:
        get_blob_store().delete(job_id, metadata["object_key"])
    except (OSError, ValueError) as exc:
        logger.warning("job_id=%s blob_cleanup_error=%s", job_id, type(exc).__name__)


def _record_failure(lease: JobLease, exc: Exception) -> None:
    error, temporary = _failure(exc)
    with SessionLocal.begin() as db:
        retry_at = None
        if temporary:
            now = db.execute(select(func.clock_timestamp(type_=DateTime(timezone=True)))).scalar_one()
            retry_at = now + RETRY_DELAY
        accepted = fail_job(db, lease, error, retry_at=retry_at)
        delete_blob = _terminal_blob(db, lease)
    if delete_blob:
        _delete_blob(lease.job_id, lease.payload)
    logger.warning(
        "job_id=%s trace_id=%s failure=%s recorded=%s",
        lease.job_id,
        error.trace_id,
        type(exc).__name__,
        accepted,
    )


def process_one(handlers: Mapping[str, Callable[[JobLease], JobOutput]] = HANDLERS) -> bool:
    lease_for = timedelta(seconds=max(2 * INTERVIEWER_TIMEOUT_SECONDS, get_settings().analyst_timeout) + 30)
    exhausted_blob_jobs: list[Job] = []
    with SessionLocal.begin() as db:
        lease = claim_job(
            db, lease_for, job_types=handlers.keys(), exhausted_blob_jobs=exhausted_blob_jobs,
        )
    for job in exhausted_blob_jobs:
        _delete_blob(job.id, job.payload)
    if lease is None:
        return False

    started = monotonic()
    try:
        # The lease is committed before the handler receives its snapshot.
        output = handlers[lease.job_type](lease)
    except Exception as exc:
        _record_failure(lease, exc)
        return True

    with SessionLocal.begin() as db:
        check = output.is_current
        accepted = complete_job(
            db,
            lease,
            output.result,
            is_current=(lambda job: check(db, job)) if check else None,
        )
        if accepted:
            output.publish(db)
        delete_blob = _terminal_blob(db, lease)
    if delete_blob:
        _delete_blob(lease.job_id, lease.payload)
    logger.info(
        "job_id=%s job_type=%s published=%s duration_seconds=%.3f",
        lease.job_id,
        lease.job_type,
        accepted,
        monotonic() - started,
    )
    return True


def main() -> None:
    service_secret()
    logging.basicConfig(level=logging.INFO)
    stop = Event()

    def request_stop(_signal, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    next_cleanup = 0.0
    while not stop.is_set():
        if monotonic() >= next_cleanup:
            next_cleanup = monotonic() + 60
            try:
                with SessionLocal() as db:
                    get_blob_store().prune(db, cutoff=time() - ORPHAN_TTL_SECONDS)
            except (OSError, SQLAlchemyError) as exc:
                logger.warning("blob_cleanup_error=%s", type(exc).__name__)
        try:
            if process_one():
                continue
        except SQLAlchemyError as exc:
            logger.warning("database_error=%s", type(exc).__name__)
        stop.wait(1)


if __name__ == "__main__":
    main()
