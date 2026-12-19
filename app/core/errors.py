from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from grillo_contracts import errors

Error = errors.Error
error_responses = errors.error_responses
v2_error = errors.v2_error

STATUS_CODES = {
    401: "authentication_failed",
    404: "not_found",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    503: "service_unavailable",
}


def error_payload(code: str, message: str, details: list[dict[str, Any]] | None = None) -> dict:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"error": error}


class DeadlinePassed(HTTPException):
    def __init__(self) -> None:
        super().__init__(409, "The question deadline has passed")


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    message = exc.detail if isinstance(exc.detail, str) else "Request failed"
    headers = exc.headers or {}
    if request.url.path.startswith(("/api/v2/", "/internal/v2/")):
        if isinstance(exc, DeadlinePassed):
            return v2_error(409, "deadline_passed", message, headers)
        return errors.v2_http_error(exc)
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(STATUS_CODES.get(exc.status_code, "http_error"), message),
        headers=headers,
    )


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    if request.url.path.startswith(("/api/v2/", "/internal/v2/")):
        return v2_error(422, "invalid_request", "Request validation failed")
    details = [
        {"location": list(error["loc"]), "message": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content=error_payload("validation_error", "Request validation failed", details),
    )


def install_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
