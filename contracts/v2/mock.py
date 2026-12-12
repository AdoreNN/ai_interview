"""Local, stateless HTTP doubles for Grillo v2. Never mount in the production API."""

import re
from collections.abc import Awaitable, Callable

from jsonschema import ValidationError
from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from verify import PAIR_CHECKS, verify

SPEC, FIXTURES, VALIDATOR = verify()
ERRORS = {c["status"]: c["value"] for c in FIXTURES if c.get("schema") == "Error" and c["valid"]}
VALUES = {c["id"]: c["value"] for c in FIXTURES}
PAIRS = {c["id"]: VALUES[c["paired_request"]] for c in FIXTURES if c["valid"] and "paired_request" in c}
COOKIE = SPEC["components"]["securitySchemes"]["RefreshCookie"]["name"]


def error(status: int) -> JSONResponse:
    return JSONResponse(ERRORS[status], status)


async def validate_request(request: Request, op: dict) -> dict | None:
    sources = {"path": request.path_params, "query": request.query_params, "header": request.headers}
    for param in op.get("parameters", []):
        value = sources[param["in"]].get(param["name"])
        if value is None and not param["required"]:
            continue
        if value is not None and param["schema"].get("type") == "integer":
            value = int(value)
        VALIDATOR.evolve(schema=param["schema"]).validate(value)

    if "requestBody" not in op:
        if await request.body():
            raise ValueError("Unexpected body")
        return None
    media = request.headers.get("content-type", "").split(";")[0].strip().lower()
    content = op["requestBody"]["content"].get(media)
    if not content:
        raise ValueError("Unexpected media type")
    if media == "application/json":
        data = await request.json()
    else:
        async with request.form(max_files=1, max_fields=2) as form:
            data = dict(form)
            if len(form.multi_items()) != len(data):
                raise ValueError("Duplicate field")
            allowed = content["encoding"]["file"]["contentType"].split(", ")
            upload = data.get("file")
            if not isinstance(upload, UploadFile) or upload.content_type not in allowed:
                raise ValueError("Unexpected file type")
            max_bytes = 5_000_000 if upload.content_type == "application/pdf" else 10_000_000
            if upload.size is None or upload.size > max_bytes:
                raise HTTPException(413)
            data["file"] = upload.filename
            if data.get("retain_text") in ("true", "false"):
                data["retain_text"] = data["retain_text"] == "true"
    VALIDATOR.evolve(schema=content["schema"]).validate(data)
    return data


def endpoint(op: dict) -> Callable[[Request], Awaitable[Response]]:
    name = op["operationId"]
    responses = op["responses"]
    default = min(code for code in responses if code.startswith("2"))

    async def serve(request: Request) -> Response:
        if op["security"]:
            if "RefreshCookie" in op["security"][0]:
                if not request.cookies.get(COOKIE):
                    return error(401)
            elif not re.fullmatch(r"Bearer \S+", request.headers.get("Authorization", ""), re.I):
                return error(401)
        try:
            body = await validate_request(request, op)
        except (ValueError, ValidationError, HTTPException) as exc:
            return error(413 if isinstance(exc, HTTPException) and exc.status_code == 413 else 422)

        status = request.headers.get("X-Mock-Status", default)
        fixture = request.headers.get("X-Mock-Fixture")
        if status not in responses:
            return error(422)
        desc = responses[status]
        if status == "204":
            if fixture is not None:
                return error(422)
            response = Response(status_code=204)
        else:
            examples = desc["content"]["application/json"].get("examples", {})
            if not examples and fixture is None:
                return error(int(status))
            check = PAIR_CHECKS.get(name) if status.startswith("2") else None
            if check and fixture is None:
                fixture = next((key for key in examples if PAIRS.get(key) == body), None)
            for key, example in examples.items():
                if fixture is not None and key != fixture:
                    continue
                if check and not check(body, example["value"]):
                    continue
                response = JSONResponse(example["value"], int(status))
                break
            else:
                return error(422)
        if "Set-Cookie" in desc.get("headers", {}):
            if name == "signOut":
                response.delete_cookie(COOKIE)
            else:
                response.set_cookie(COOKIE, "fixture-only", httponly=True, samesite="strict")
        return response

    return serve


app = Starlette(
    routes=[
        Route(path, endpoint(op), methods=[method], name=op["operationId"])
        for path, methods in SPEC["paths"].items()
        for method, op in methods.items()
    ]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Idempotency-Key", "X-Mock-Status", "X-Mock-Fixture"],
)
