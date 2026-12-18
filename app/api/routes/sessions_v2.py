import uuid

from fastapi import APIRouter

from app.api.dependencies import DbSession, V2User
from app.core.errors import error_responses
from app.schemas.interview_session import V2SessionResponse
from app.services.sessions import get_interview_session

router = APIRouter(prefix="/api/v2/sessions", tags=["sessions"])


@router.get("/{session_id}", operation_id="getSession", responses=error_responses(401, 404))
def get_session(session_id: uuid.UUID, db: DbSession, user: V2User) -> V2SessionResponse:
    session = get_interview_session(db, user, session_id, api_version=2)
    return V2SessionResponse.model_validate(session)
