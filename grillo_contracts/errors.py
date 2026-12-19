from uuid import uuid4

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class Error(BaseModel):
    code: str
    message: str
    trace_id: str


def error_responses(*statuses: int) -> dict:
    return {status: {"model": Error} for status in statuses}


def v2_error(status: int, code: str, message: str, headers=None) -> JSONResponse:
    return JSONResponse(
        status_code=status, headers=headers,
        content=Error(code=code, message=message, trace_id=str(uuid4())).model_dump(),
    )


def v2_http_error(exc: HTTPException) -> JSONResponse:
    message = exc.detail if isinstance(exc.detail, str) else "Request failed"
    codes = {
        401: "unauthenticated",
        402: "entitlement_required",
        404: "not_found",
        409: "conflict",
        429: "rate_limited",
        503: "dependency_unavailable",
    }
    return v2_error(exc.status_code, codes.get(exc.status_code, "invalid_request"), message, exc.headers)
