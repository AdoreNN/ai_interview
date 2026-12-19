"""Exercise the actual ASGI routes without a database or provider credentials."""

from copy import deepcopy

import httpx
import pytest

import verify
from generate import bind_examples
from mock import COOKIE, FIXTURES, SPEC, VALIDATOR, app

pytestmark = pytest.mark.anyio

OPERATIONS = {
    op["operationId"]: (method, path, op)
    for path, methods in SPEC["paths"].items()
    for method, op in methods.items()
}
CASES = {case["id"]: case for case in FIXTURES}
SESSION = CASES["context-recovery"]["value"]["session_id"]


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Authorization": "Bearer fixture-only", "Idempotency-Key": "test-key"},
    ) as http:
        http.cookies.set(COOKIE, "fixture-only", domain="testserver.local")
        yield http


async def call(client, name, *, case=None, headers=None):
    method, path, op = OPERATIONS[name]
    for param in op.get("parameters", []):
        if param["in"] == "path":
            value = {"stage": "tech", "provider": "yookassa"}.get(param["name"], SESSION)
            path = path.replace("{" + param["name"] + "}", value)
    kwargs = {}
    if "requestBody" in op:
        if case is None:
            case = next(
                c
                for c in FIXTURES
                if c.get("operation") == name and c["direction"] == "request" and c["valid"]
            )
        if case.get("media") == "multipart/form-data":
            data = case["value"].copy()
            mime = "application/pdf" if "PDF" in data.pop("file") else "audio/ogg"
            kwargs = {"files": {"file": ("sample", b"fixture", mime)}, "data": data}
        else:
            kwargs = {"json": case["value"]}
    return await client.request(method, path, headers=headers, **kwargs)


@pytest.mark.parametrize("name", OPERATIONS)
async def test_all_statuses(client, name):
    op = OPERATIONS[name][2]
    first = await call(client, name)
    assert first.status_code == min(int(s) for s in op["responses"] if s.startswith("2"))
    for status, response in op["responses"].items():
        if status == "204":
            assert first.content == b""
            continue
        result = await call(client, name, headers={"X-Mock-Status": status})
        assert result.status_code == int(status), result.text
        schema = response["content"]["application/json"]["schema"]
        VALIDATOR.evolve(schema=schema).validate(result.json())


@pytest.mark.parametrize(
    "case", [c for c in FIXTURES if c.get("direction") == "request"], ids=lambda c: c["id"]
)
async def test_requests(client, case):
    result = await call(client, case["operation"], case=case)
    if case["valid"]:
        assert result.is_success, result.text
        for response in FIXTURES:
            if response.get("paired_request") == case["id"] and response["valid"]:
                assert result.json() == response["value"]
    else:
        assert result.status_code == 422 and result.json()["code"] == "invalid_request"


@pytest.mark.parametrize(
    "case", [c for c in FIXTURES if c.get("direction") == "response"], ids=lambda c: c["id"]
)
async def test_response_selection(client, case):
    result = await call(
        client,
        case["operation"],
        case=CASES.get(case.get("paired_request")),
        headers={"X-Mock-Status": str(case["status"]), "X-Mock-Fixture": case["id"]},
    )
    if case["valid"]:
        assert result.status_code == case["status"]
        assert result.json() == case["value"]
    else:
        assert result.status_code == 422


async def test_boundaries(client):
    assert (await call(client, "getJob", headers={"X-Mock-Fixture": "job-failure"})).json()[
        "status"
    ] == "failed"
    assert (await call(client, "getJob", headers={"X-Mock-Fixture": "login-token"})).status_code == 422
    assert (await call(client, "getJob", headers={"X-Mock-Status": "500"})).status_code == 422
    assert (await client.get("/api/v2/jobs/invalid")).status_code == 422
    assert (await client.get("/api/v2/sessions?limit=101")).status_code == 422
    assert (
        await client.post("/api/v2/auth/sign-in", content="{", headers={"Content-Type": "application/json"})
    ).status_code == 422
    assert (
        await client.post("/internal/v2/resumes/parse", files={"file": ("bad", b"x", "text/plain")})
    ).status_code == 422
    assert (
        await client.post(
            "/internal/v2/resumes/parse", files={"file": ("big", b"x" * 5_000_001, "application/pdf")}
        )
    ).status_code == 413
    del client.headers["Idempotency-Key"]
    assert (await call(client, "createSession")).status_code == 422
    del client.headers["Authorization"]
    assert (await call(client, "buildReport")).status_code == 401
    assert (await call(client, "getSession")).status_code == 401


async def test_sign_in_refresh_and_sign_out(client):
    client.cookies.clear()
    assert (await call(client, "refreshToken")).status_code == 401
    assert "HttpOnly" in (await call(client, "signIn")).headers["set-cookie"]
    assert (await call(client, "refreshToken")).is_success
    assert (await call(client, "signOut")).status_code == 204
    assert (await call(client, "refreshToken")).status_code == 401


def test_stale_example_is_rejected():
    operation = deepcopy(OPERATIONS["getPracticePlan"][2])
    operation["responses"]["409"]["content"]["application/json"]["examples"] = {
        "deadline-conflict": {"value": CASES["deadline-conflict"]["value"]}
    }
    with pytest.raises(AssertionError, match="Stale OpenAPI examples"):
        bind_examples({"getPracticePlan": operation}, FIXTURES, generate=False)


def test_contract_freeze(monkeypatch):
    changed = deepcopy(SPEC)
    op = changed["paths"]["/api/v2/auth/sign-in"]["post"]
    del op["responses"]["200"]["content"]["application/json"]["examples"]
    assert verify.contract_digest(changed) == verify.contract_digest(SPEC)
    del op["responses"]["401"]
    assert verify.contract_digest(changed) != verify.contract_digest(SPEC)
    monkeypatch.setattr(verify, "read", lambda name: changed if name == "openapi.json" else FIXTURES)
    with pytest.raises(AssertionError, match="needs consumer review"):
        verify.verify(generate=True)
