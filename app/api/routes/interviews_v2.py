import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from app.api.dependencies import DbSession, V2User
from app.core.errors import error_responses
from app.models.interview_session import InterviewSession
from app.schemas.interview_v2 import Interview, JobResponse, UserTurn
from app.services.interview_state import read_interview
from app.services.interviews_v2 import (
    answer_interview,
    cancel_interview,
    mutate_interview,
    start_interview,
)
from app.services.sessions import get_interview_session

router = APIRouter(prefix="/api/v2/sessions/{session_id}/interview", tags=["interviews"])
MutationKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)]


def lock_owned_session(session_id: uuid.UUID, db: DbSession, user: V2User) -> InterviewSession:
    return get_interview_session(db, user, session_id, api_version=2, lock=True)


LockedSession = Annotated[InterviewSession, Depends(lock_owned_session)]


async def require_empty_body(request: Request) -> None:
    if not (await request.body()).strip():
        return
    try:
        if await request.json() == {}:
            return
    except ValueError:
        pass
    raise HTTPException(422, "Request body must be empty")


EmptyBody = Annotated[None, Depends(require_empty_body)]


@router.get("", operation_id="getInterview", responses=error_responses(401, 404))
def get_interview(session_id: uuid.UUID, db: DbSession, user: V2User) -> Interview:
    session = get_interview_session(db, user, session_id, api_version=2)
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
