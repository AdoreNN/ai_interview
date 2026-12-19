"""Shared authentication for the backend and its private HTTP agents."""

from functools import lru_cache
import time
from typing import Annotated, Callable, Literal

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_TTL_SECONDS = 60
bearer = HTTPBearer(scheme_name="ServiceBearer", bearerFormat="JWT", auto_error=False)


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_jwt_secret: SecretStr = Field(min_length=32)
    app_env: Literal["development", "test", "production"] = "development"


@lru_cache
def service_secret() -> str:
    settings = ServiceSettings()
    key = settings.service_jwt_secret.get_secret_value()
    if settings.app_env == "production" and key.startswith(("replace-", "development-")):
        raise RuntimeError("Configure SERVICE_JWT_SECRET for production")
    return key


def service_headers(audience: str) -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {
            "type": "service",
            "sub": "api",
            "aud": audience,
            "iat": now,
            "exp": now + SERVICE_TTL_SECONDS,
        },
        service_secret(),
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def require_service(audience: str) -> Callable:
    key = service_secret()

    def verify(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        try:
            if credentials is None:
                raise jwt.InvalidTokenError()
            claims = jwt.decode(
                credentials.credentials,
                key,
                algorithms=["HS256"],
                audience=audience,
                subject="api",
                options={"require": ["sub", "exp", "iat"], "strict_aud": True},
            )
            if (
                claims.get("type") != "service"
                or not 0 < claims["exp"] - claims["iat"] <= SERVICE_TTL_SECONDS
            ):
                raise jwt.InvalidTokenError()
        except (jwt.InvalidTokenError, TypeError, ValueError, OverflowError) as exc:
            raise HTTPException(
                401, "Invalid service credentials", headers={"WWW-Authenticate": "Bearer"}
            ) from exc

    return verify
