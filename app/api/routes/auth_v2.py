from functools import lru_cache
from itertools import count
from time import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import APIKeyCookie

from app.api.dependencies import DbSession
from app.core.config import get_settings
from app.core.errors import error_responses
from app.core.security import normalize_email
from app.schemas.auth import SignIn, SignUp, Token
from app.services.auth import authenticate_user, register_user
from app.services.refresh import REFRESH_TTL, revoke_session, rotate_session, start_session

PATH = "/api/v2/auth"
COOKIE = "grillo_refresh"
router = APIRouter(prefix=PATH, tags=["auth"])
refresh_cookie = APIKeyCookie(name=COOKIE, scheme_name="RefreshCookie", auto_error=False)


def require_cookie(value: Annotated[str | None, Depends(refresh_cookie)]) -> str:
    if not value:
        raise HTTPException(401, "Invalid refresh session")
    return value


Cookie = Annotated[str, Depends(require_cookie)]


def _set_cookie(response: Response, value: str) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        COOKIE,
        value,
        path=PATH,
        max_age=int(REFRESH_TTL.total_seconds()) if value else 0,
        httponly=True,
        samesite="strict",
        secure=get_settings().app_env == "production",
    )


# shortcut: per-process limit for the single API worker. Share counters before scaling out.
@lru_cache(maxsize=4096)
def _attempts(host: str, email: str, minute: int) -> count:
    return count(1)


def _issue(response: Response, db: DbSession, session: tuple[Token, str]) -> Token:
    token, cookie = session
    db.commit()
    _set_cookie(response, cookie)
    return token


@router.post(
    "/sign-up", status_code=201, operation_id="signUp", responses=error_responses(409, 422)
)
def sign_up(payload: SignUp, db: DbSession, response: Response) -> Token:
    user = register_user(db, payload)
    return _issue(response, db, start_session(db, user))


@router.post("/sign-in", operation_id="signIn", responses=error_responses(401, 422, 429))
def sign_in(payload: SignIn, db: DbSession, request: Request, response: Response) -> Token:
    host = request.client.host if request.client else ""
    if next(_attempts(host, normalize_email(payload.email), int(time()) // 60)) > 10:
        raise HTTPException(429, "Too many sign-in attempts")
    user = authenticate_user(db, payload)
    return _issue(response, db, start_session(db, user))


@router.post("/refresh", operation_id="refreshToken", responses=error_responses(401))
def refresh(cookie: Cookie, db: DbSession, response: Response) -> Token:
    return _issue(response, db, rotate_session(db, cookie))


@router.post("/sign-out", status_code=204, operation_id="signOut", responses=error_responses(401))
def sign_out(cookie: Cookie, db: DbSession, response: Response) -> None:
    revoke_session(db, cookie)
    db.commit()
    _set_cookie(response, "")
