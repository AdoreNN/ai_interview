import uuid
from contextlib import ExitStack
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict, field_validator

from app.api.dependencies import DbSession, MutationKey, V2User
from app.core.errors import error_responses
from app.models.interview_session import SessionStatus
from app.schemas.context import PortfolioRequest
from app.schemas.interview_session import (
    V2SessionCreate,
    V2SessionResponse,
    V2SessionsResponse,
)
from app.schemas.interview_v2 import JobResponse
from app.services.blobs import BlobUpload, get_blob_store, read_upload
from app.services.interviews_v2 import mutate_interview
from app.services.jobs import enqueue_job
from app.services.sessions import (
    create_v2_session,
    get_interview_session,
    list_v2_sessions,
    read_session,
)

router = APIRouter(prefix="/api/v2/sessions", tags=["sessions"])


@router.post(
    "", status_code=201, operation_id="createSession", responses=error_responses(401, 409, 422)
)
def create_session(
    payload: V2SessionCreate,
    db: DbSession,
    user: V2User,
    key: MutationKey,
) -> V2SessionResponse:
    result = create_v2_session(db, user, payload, key)
    db.commit()
    return result


@router.get("", operation_id="listSessions", responses=error_responses(401, 422))
def list_sessions(
    db: DbSession,
    user: V2User,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: uuid.UUID | None = None,
) -> V2SessionsResponse:
    return list_v2_sessions(db, user, limit, cursor)


@router.get("/{session_id}", operation_id="getSession", responses=error_responses(401, 404))
def get_session(session_id: uuid.UUID, db: DbSession, user: V2User) -> V2SessionResponse:
    session = get_interview_session(db, user, session_id, api_version=2)
    return read_session(db, session)


class CandidateResumeUpload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    file: UploadFile
    retain_text: bool = False

    @field_validator("retain_text", mode="before")
    @classmethod
    def parse_form_boolean(cls, value: object) -> object:
        return value == "true" if value in ("true", "false") else value


class ResumeUploadFingerprint(BaseModel):
    mime: str
    sha256: str
    retain_text: bool


async def read_resume_upload(
    body: Annotated[CandidateResumeUpload, Form(media_type="multipart/form-data")],
) -> tuple[BlobUpload, bool]:
    return await read_upload(body.file, "parse_resume"), body.retain_text


@router.post(
    "/{session_id}/resume", status_code=202, operation_id="uploadResume",
    responses=error_responses(401, 404, 409, 413, 422),
)
def upload_resume(
    session_id: uuid.UUID,
    db: DbSession,
    user: V2User,
    key: MutationKey,
    upload: Annotated[tuple[BlobUpload, bool], Depends(read_resume_upload)],
) -> JobResponse:
    file, retain_text = upload
    session = get_interview_session(db, user, session_id, api_version=2, lock=True)
    fingerprint = ResumeUploadFingerprint(mime=file.mime, sha256=file.sha256, retain_text=retain_text)
    with ExitStack() as staged:
        def enqueue() -> JobResponse:
            if session.status != SessionStatus.CREATED:
                raise HTTPException(409, "Interview already started or closed")
            context = dict(session.resume_context or {})
            version = context.get("resume_upload_version", 0) + 1
            job = enqueue_job(
                db, session_id=session.id, job_type="parse_resume", dedupe_key=str(version),
                payload={"upload_version": version, "retain_text": retain_text},
            )
            staged.enter_context(get_blob_store().stage(job, file))
            context.pop("resume", None)
            context.pop("resume_version_id", None)
            session.resume_context = {
                **context, "resume_upload_version": version, "resume_job_id": str(job.id),
            }
            return JobResponse.model_validate(job)

        result = mutate_interview(db, session, "resume", key, JobResponse, enqueue, fingerprint)
        db.commit()
    return result


@router.post(
    "/{session_id}/portfolio", status_code=202, operation_id="analyzePortfolio",
    responses=error_responses(401, 404, 409, 422),
)
def analyze_portfolio(
    session_id: uuid.UUID, payload: PortfolioRequest, db: DbSession, user: V2User, key: MutationKey,
) -> JobResponse:
    session = get_interview_session(db, user, session_id, api_version=2, lock=True)

    def enqueue() -> JobResponse:
        if session.status != SessionStatus.CREATED:
            raise HTTPException(409, "Interview already started or closed")
        job = enqueue_job(
            db, session_id=session.id, job_type="analyze_portfolio", dedupe_key=key,
            payload=payload.model_dump(mode="json"),
        )
        context = dict(session.resume_context or {})
        context.pop("portfolio", None)
        session.resume_context = {**context, "portfolio_job_id": str(job.id)}
        return JobResponse.model_validate(job)

    result = mutate_interview(db, session, "portfolio", key, JobResponse, enqueue, payload)
    db.commit()
    return result
