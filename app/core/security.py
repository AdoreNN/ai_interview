from datetime import UTC, datetime, timedelta
import uuid

import jwt
from jwt import InvalidTokenError
from pwdlib import PasswordHash

from app.core.config import get_settings


password_hash = PasswordHash.recommended()


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    return password_hash.verify(password, hashed_password)


def create_access_token(subject: uuid.UUID, expires_delta: timedelta | None = None) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    expires_at = now + (
        expires_delta or timedelta(minutes=settings.access_token_expire_minutes)
    )
    return jwt.encode(
        {"sub": str(subject), "iat": now, "exp": expires_at, "type": "access"},
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def decode_access_token(token: str) -> uuid.UUID:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
        )
        if payload.get("type") != "access":
            raise InvalidTokenError("unexpected token type")
        subject = payload.get("sub")
        if not isinstance(subject, str):
            raise InvalidTokenError("missing subject")
        return uuid.UUID(subject)
    except (InvalidTokenError, ValueError, TypeError) as exc:
        raise ValueError("invalid access token") from exc


V2_AUDIENCE = "grillo-api-v2"


def issue_v2_access(user_id: uuid.UUID, session_id: uuid.UUID) -> tuple[str, datetime]:
    settings = get_settings()
    now = datetime.now(UTC).replace(microsecond=0)
    expires = now + timedelta(minutes=settings.access_token_expire_minutes)
    token = jwt.encode(
        {
            "sub": str(user_id), "sid": str(session_id), "type": "access",
            "aud": V2_AUDIENCE, "iat": now, "exp": expires, "jti": str(uuid.uuid4()),
        },
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return token, expires


def decode_v2_access(token: str) -> tuple[uuid.UUID, uuid.UUID]:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token, settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm], audience=V2_AUDIENCE,
            options={"require": ["sub", "sid", "exp", "iat", "jti"], "strict_aud": True},
        )
        if payload.get("type") != "access" or not isinstance(payload["sid"], str):
            raise InvalidTokenError("unexpected token")
        return uuid.UUID(payload["sub"]), uuid.UUID(payload["sid"])
    except (InvalidTokenError, ValueError, TypeError, OverflowError) as exc:
        raise ValueError("invalid v2 access token") from exc
