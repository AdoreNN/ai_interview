import uuid

from fastapi import APIRouter, File, HTTPException, Response, UploadFile, status

from app.api.dependencies import CurrentUser, DbSession
from app.core.config import get_settings
from app.schemas.interview import (
    AnalystChatRequest,
    AnalystChatResponse,
    InterviewAnswer,
    InterviewResponse,
    InterviewTranscription,
)
from app.models.interview_session import SessionStatus
from app.services.interviews import (
    answer_interview,
    ask_analyst,
    interview_progress,
    start_interview,
)
from app.services.sessions import get_interview_session
from app.services.speech import stream_speech, synthesize
from app.services.transcription import MAX_AUDIO_BYTES, transcribe


router = APIRouter(prefix="/sessions", tags=["interview-dialogue"])


def _response(interview) -> InterviewResponse:
    state = interview.interview_state or {}
    return InterviewResponse(
        status=interview.status,
        tts_enabled=bool(get_settings().tts_url),
        stt_enabled=bool(get_settings().stt_url),
        current_question=state.get("current_question"),
        final_feedback=state.get("final_feedback"),
        evaluation_log=state.get("evaluation_log", []),
        messages=state.get("messages", []),
        progress=interview_progress(state, interview.status == SessionStatus.COMPLETED),
    )


@router.get("/{session_id}/interview", response_model=InterviewResponse)
def retrieve(
    session_id: uuid.UUID, db: DbSession, current_user: CurrentUser
) -> InterviewResponse:
    interview = get_interview_session(db, current_user, session_id)
    if interview.interview_state is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview not started",
        )
    return _response(interview)


@router.post("/{session_id}/interview/start", response_model=InterviewResponse)
def start(
    session_id: uuid.UUID, db: DbSession, current_user: CurrentUser
) -> InterviewResponse:
    interview = get_interview_session(db, current_user, session_id)
    return _response(start_interview(db, interview))


@router.post("/{session_id}/interview/answer", response_model=InterviewResponse)
def answer(
    session_id: uuid.UUID,
    payload: InterviewAnswer,
    db: DbSession,
    current_user: CurrentUser,
) -> InterviewResponse:
    interview = get_interview_session(db, current_user, session_id)
    return _response(answer_interview(db, interview, payload.answer))


@router.post("/{session_id}/interview/transcribe", response_model=InterviewTranscription)
def transcribe_answer(
    session_id: uuid.UUID, db: DbSession, current_user: CurrentUser,
    file: UploadFile = File(...),
) -> InterviewTranscription:
    interview = get_interview_session(db, current_user, session_id)
    if interview.status != SessionStatus.IN_PROGRESS:
        raise HTTPException(status_code=409, detail="Интервью не активно")
    if not (file.content_type or "").startswith("audio/") and file.content_type != "video/webm":
        raise HTTPException(status_code=422, detail="Ожидается аудиозапись")
    content = file.file.read(MAX_AUDIO_BYTES + 1)
    if len(content) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Слишком большая аудиозапись")
    return InterviewTranscription(text=transcribe(content))


@router.get(
    "/{session_id}/interview/messages/{message_index}/audio",
    responses={200: {"content": {"audio/wav": {}}}},
    response_class=Response,
)
def message_audio(
    session_id: uuid.UUID, message_index: int, db: DbSession, current_user: CurrentUser,
    stream: bool = False,
) -> Response:
    interview = get_interview_session(db, current_user, session_id)
    messages = (interview.interview_state or {}).get("messages", [])
    if not 0 <= message_index < len(messages) or messages[message_index]["role"] != "assistant":
        raise HTTPException(status_code=404, detail="Реплика интервьюера не найдена")
    text = messages[message_index]["content"]
    if stream:
        streaming_response = stream_speech(text)
        if streaming_response is not None:
            return streaming_response
    return Response(
        synthesize(text),
        media_type="audio/wav",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/{session_id}/feedback/chat", response_model=AnalystChatResponse)
def chat_with_analyst(
    session_id: uuid.UUID,
    payload: AnalystChatRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> AnalystChatResponse:
    interview = get_interview_session(db, current_user, session_id)
    history = [m.model_dump() for m in payload.history]
    return AnalystChatResponse(answer=ask_analyst(interview, payload.question, history))
