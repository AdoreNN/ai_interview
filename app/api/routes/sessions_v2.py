import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query

from app.api.dependencies import DbSession, V2User
from app.core.errors import error_responses
from app.schemas.interview_session import (
    V2SessionCreate,
    V2SessionResponse,
    V2SessionsResponse,
)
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
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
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
