import uuid
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.security import decode_access_token, decode_v2_access
from app.db.session import get_db
from app.models.interview_session import InterviewSession
from app.models.user import User
from app.services.refresh import active_user
from app.services.sessions import get_interview_session


bearer_scheme = HTTPBearer(auto_error=False)
DbSession = Annotated[Session, Depends(get_db)]


def authentication_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> User:
    if credentials is None:
        raise authentication_error()
    try:
        user_id = decode_access_token(credentials.credentials)
    except ValueError as exc:
        raise authentication_error() from exc

    user = db.get(User, user_id)
    if user is None:
        raise authentication_error()
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


v2_bearer = HTTPBearer(scheme_name="UserBearer", bearerFormat="JWT", auto_error=False)


def get_v2_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(v2_bearer)],
) -> User:
    if credentials is None:
        raise authentication_error()
    try:
        user_id, session_id = decode_v2_access(credentials.credentials)
    except ValueError as exc:
        raise authentication_error() from exc
    user = active_user(db, user_id, session_id)
    if user is None:
        raise authentication_error()
    return user


V2User = Annotated[User, Depends(get_v2_user)]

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
