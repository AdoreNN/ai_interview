import uuid
from contextlib import ExitStack
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.api.dependencies import (
    DbSession,
    EmptyBody,
    LockedSession,
    MutationKey,
    V2User,
)
from app.core.config import get_settings
from app.core.errors import DeadlinePassed, error_responses
from app.models.job import Job
from app.schemas.interview_v2 import Interview, JobResponse, Transcript, UserTurn
from app.services.blobs import BlobUpload, get_blob_store, read_upload
from app.services.interview_state import current_interview, latest_transcription, read_interview
from app.services.interviews_v2 import (
    _now,
    answer_interview,
    cancel_interview,
    mutate_interview,
    start_interview,
)
from app.services.jobs import enqueue_job
from app.services.sessions import get_interview_session
from app.services.speech import stream_speech, synthesize

router = APIRouter(prefix="/api/v2/sessions/{session_id}/interview", tags=["interviews"])


@router.get("", operation_id="getInterview", responses=error_responses(401, 404))
def get_interview(session_id: uuid.UUID, db: DbSession, user: V2User, response: Response) -> Interview:
    session = get_interview_session(db, user, session_id, api_version=2)
    response.headers["X-TTS-Enabled"] = str(bool(get_settings().tts_url)).lower()
    response.headers["X-STT-Enabled"] = str(bool(get_settings().stt_url)).lower()
    return read_interview(db, session)


@router.post(
    "/start",
    status_code=202,
    operation_id="startInterview",
    responses=error_responses(401, 402, 404, 409, 422),
)
def start(_: EmptyBody, db: DbSession, session: LockedSession, key: MutationKey) -> JobResponse:
    result = mutate_interview(
        db,
        session,
        "start",
        key,
        JobResponse,
        lambda: start_interview(db, session),
    )
    db.commit()
    return result


@router.post(
    "/turns",
    status_code=202,
    operation_id="submitInterviewTurn",
    responses=error_responses(401, 404, 409, 422),
)
def submit_turn(
    db: DbSession,
    session: LockedSession,
    payload: UserTurn,
    key: MutationKey,
) -> JobResponse:
    result = mutate_interview(
        db,
        session,
        "turn",
        key,
        JobResponse,
        lambda: answer_interview(db, session, payload),
        payload,
    )
    db.commit()
    return result


@router.post(
    "/cancel", operation_id="cancelInterview", responses=error_responses(401, 404, 409, 422)
)
def cancel(_: EmptyBody, db: DbSession, session: LockedSession, key: MutationKey) -> Interview:
    result = mutate_interview(
        db,
        session,
        "cancel",
        key,
        Interview,
        lambda: cancel_interview(db, session),
    )
    db.commit()
    return result


class AudioUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: UploadFile
    question_id: uuid.UUID


class AudioFingerprint(BaseModel):
    question_id: uuid.UUID
    mime: str
    sha256: str


async def read_audio_upload(body: Annotated[AudioUpload, Form(media_type="multipart/form-data")]) -> tuple[BlobUpload, uuid.UUID]:
    return await read_upload(body.file, "transcribe"), body.question_id


@router.post(
    "/transcriptions", status_code=202, operation_id="requestTranscription",
    responses=error_responses(401, 404, 409, 413, 422),
)
def request_transcription(
    db: DbSession, session: LockedSession, key: MutationKey,
    upload: Annotated[tuple[BlobUpload, uuid.UUID], Depends(read_audio_upload)],
) -> JobResponse:
    file, question_id = upload
    fingerprint = AudioFingerprint(question_id=question_id, mime=file.mime, sha256=file.sha256)
    with ExitStack() as staged:
        def enqueue() -> JobResponse:
            state = current_interview(db, session)
            if state.status != "in_progress" or state.question is None or state.question.question_id != question_id:
                raise HTTPException(409, "Вопрос больше не открыт")
            if _now(db) >= state.question.deadline_at:
                raise DeadlinePassed()
            if not get_settings().stt_url:
                raise HTTPException(409, "Распознавание речи не подключено")
            previous = latest_transcription(db, session.id, question_id)
            if previous and previous.status in ("queued", "running"):
                raise HTTPException(409, "Расшифровка уже выполняется")
            job = enqueue_job(
                db, session_id=session.id, job_type="transcribe", dedupe_key=key,
                revision=state.revision, payload={"question_id": str(question_id)},
            )
            staged.enter_context(get_blob_store().stage(job, file))
            return JobResponse.model_validate(job)

        result = mutate_interview(db, session, "transcribe", key, JobResponse, enqueue, fingerprint)
        db.commit()
    return result


@router.get("/transcriptions/{transcription_id}", operation_id="getTranscription", responses=error_responses(401, 404, 409))
def get_transcription(session_id: uuid.UUID, transcription_id: uuid.UUID, db: DbSession, user: V2User) -> Transcript:
    get_interview_session(db, user, session_id, api_version=2)
    job = db.scalar(select(Job).where(Job.id == transcription_id, Job.session_id == session_id, Job.job_type == "transcribe"))
    if job is None:
        raise HTTPException(404, "Расшифровка не найдена")
    if job.status != "succeeded" or not job.result:
        raise HTTPException(409, "Расшифровка не готова")
    return Transcript.model_validate(job.result["transcript"])


@router.get(
    "/questions/{question_id}/{part}/audio", operation_id="getInterviewAudio", response_class=Response,
    responses={**error_responses(401, 404, 503), 200: {"content": {"audio/wav": {}, "application/octet-stream": {}}}},
)
def question_audio(
    session_id: uuid.UUID, question_id: uuid.UUID, part: Literal["question", "reaction"],
    db: DbSession, user: V2User, stream: bool = False,
) -> Response:
    session = get_interview_session(db, user, session_id, api_version=2)
    state = current_interview(db, session)
    turn = next((item for item in state.turns if item.question.question_id == question_id), None)
    question = turn.question if turn else state.question
    text = None
    if question and question.question_id == question_id:
        text = question.prompt if part == "question" else (turn.reaction if turn else None)
    if not text:
        raise HTTPException(404, "Реплика интервьюера не найдена")
    if stream:
        streaming = stream_speech(text)
        if streaming is not None:
            return streaming
    return Response(synthesize(text), media_type="audio/wav", headers={"Cache-Control": "no-store"})
