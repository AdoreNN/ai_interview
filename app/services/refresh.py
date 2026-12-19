import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.security import issue_v2_access
from app.models.refresh_session import RefreshSession
from app.models.user import User
from app.schemas.auth import Token

REFRESH_TTL = timedelta(days=30)


def _digest(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()


def _token(user: User, session_id: uuid.UUID) -> Token:
    access, expires = issue_v2_access(user.id, session_id)
    return Token(user_id=user.id, email=user.email, access_token=access, expires_at=expires)


def start_session(db: Session, user: User) -> tuple[Token, str]:
    now = datetime.now(UTC)
    cookie = secrets.token_urlsafe(32)
    session_id = uuid.uuid4()
    db.execute(delete(RefreshSession).where(RefreshSession.expires_at <= now))
    db.add(
        RefreshSession(
            id=session_id,
            user_id=user.id,
            token_hash=_digest(cookie),
            expires_at=now + REFRESH_TTL,
        )
    )
    return _token(user, session_id), cookie


def rotate_session(db: Session, cookie: str) -> tuple[Token, str]:
    now = datetime.now(UTC)
    replacement = secrets.token_urlsafe(32)
    # Only one competing request can replace the same digest.
    row = db.execute(
        update(RefreshSession)
        .where(RefreshSession.token_hash == _digest(cookie), RefreshSession.expires_at > now)
        .values(token_hash=_digest(replacement), expires_at=now + REFRESH_TTL)
        .returning(RefreshSession.id, RefreshSession.user_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(401, "Invalid refresh session")
    return _token(db.get_one(User, row.user_id), row.id), replacement


def revoke_session(db: Session, cookie: str) -> None:
    revoked = db.scalar(
        delete(RefreshSession)
        .where(
            RefreshSession.token_hash == _digest(cookie),
            RefreshSession.expires_at > datetime.now(UTC),
        )
        .returning(RefreshSession.id)
    )
    if revoked is None:
        raise HTTPException(401, "Invalid refresh session")


def active_user(db: Session, user_id: uuid.UUID, session_id: uuid.UUID) -> User | None:
    return db.scalar(
        select(User)
        .join(RefreshSession)
        .where(
            User.id == user_id,
            RefreshSession.id == session_id,
            RefreshSession.expires_at > datetime.now(UTC),
        )
    )
