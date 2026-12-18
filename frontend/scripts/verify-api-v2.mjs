import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { test } from "node:test";

const fixtures = Object.fromEntries(
  JSON.parse(readFileSync(new URL("../../contracts/v2/fixtures.json", import.meta.url), "utf8"))
    .map(({ id, value }) => [id, value]),
);
const source = readFileSync(new URL("../src/api.ts", import.meta.url), "utf8");
const moduleUrl = `data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source)).toString("base64")}`;

async function setup(t, respond) {
  const storage = new Map();
  const calls = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    const call = {
      path,
      method: options.method ?? "GET",
      token: options.headers.get("Authorization"),
      key: options.headers.get("Idempotency-Key"),
      credentials: options.credentials,
      body: options.body ? JSON.parse(options.body) : undefined,
    };
    calls.push(call);
    return respond(call);
  });
  const original = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      setItem: (key, value) => storage.set(key, value),
      getItem: (key) => storage.get(key) ?? null,
      removeItem: (key) => storage.delete(key),
    },
  });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, "localStorage", original);
    else delete globalThis.localStorage;
  });
  const { api, ApiError, readTurn } = await import(`${moduleUrl}#${encodeURIComponent(t.name)}`);
  return { api, ApiError, readTurn, calls, storage };
}

test("v2 registration, list, pagination, create, and logout use the shared contract", async (t) => {
  const registrations = [
    Response.json(fixtures["signUp-token"], { status: 201 }),
    Response.json(fixtures["session-list"]),
    Response.json({ items: [], next_cursor: null }),
    Response.json(fixtures["session-created"], { status: 201 }),
    new Response(null, { status: 204 }),
  ];
  const { api, calls, storage } = await setup(t, () => registrations.shift());
  const credentials = fixtures["signUp-credentials"];
  assert.equal(api.hasSavedLogin(), false);
  assert.deepEqual(await api.signUp(credentials.email, credentials.password), fixtures["signUp-token"]);
  assert.deepEqual([...storage], [["grillo_signed_in", "1"]]);
  assert.deepEqual(await api.listSessions(), fixtures["session-list"]);
  await api.listSessions("next page");
  assert.deepEqual(await api.createSession(fixtures["session-create"], "create-v2-test"), fixtures["session-created"]);
  await api.signOut();
  assert.equal(storage.size, 0);
  assert.deepEqual(calls.map(({ method, path }) => [method, path]), [
    ["POST", "/api/v2/auth/sign-up"],
    ["GET", "/api/v2/sessions"],
    ["GET", "/api/v2/sessions?cursor=next%20page"],
    ["POST", "/api/v2/sessions"],
    ["POST", "/api/v2/auth/sign-out"],
  ]);
  assert.ok(calls.every(({ credentials }) => credentials === "include"));
  assert.deepEqual(calls[0].body, credentials);
  assert.equal(calls[1].token, `Bearer ${fixtures["signUp-token"].access_token}`);
  assert.equal(calls[3].key, "create-v2-test");
  assert.deepEqual(calls[3].body, fixtures["session-create"]);
});

test("an expired access token refreshes once and retries the same create request", async (t) => {
  const auth = { ...fixtures["login-token"], access_token: "expired" };
  const responses = [
    Response.json(auth),
    Response.json({ code: "unauthenticated", message: "Invalid token", trace_id: "fixture" }, { status: 401 }),
    Response.json(fixtures["refreshToken-token"]),
    Response.json(fixtures["session-created"], { status: 201 }),
  ];
  const { api, calls } = await setup(t, () => responses.shift());
  const credentials = fixtures["signIn-credentials"];
  await api.signIn(credentials.email, credentials.password);
  await api.createSession(fixtures["session-create"], "retry-v2-test");
  assert.deepEqual(calls.map(({ path }) => path), [
    "/api/v2/auth/sign-in", "/api/v2/sessions", "/api/v2/auth/refresh", "/api/v2/sessions",
  ]);
  assert.equal(calls[3].token, `Bearer ${fixtures["refreshToken-token"].access_token}`);
  assert.deepEqual(calls[3], { ...calls[1], token: calls[3].token });
});

test("a v2 sign-in error does not establish a local session", async (t) => {
  const problem = { code: "unauthenticated", message: "Неверные учётные данные", trace_id: "fixture" };
  const { api, ApiError, calls, storage } = await setup(t, () => Response.json(problem, { status: 401 }));
  await assert.rejects(api.signIn("fixture@example.org", "invalid"), (error) =>
    error instanceof ApiError && error.status === 401 && error.message === problem.message,
  );
  assert.equal(calls.length, 1);
  assert.equal(storage.size, 0);
});

test("accepted v2 turns use a question ID and read the resulting interview", async (t) => {
  const responses = [
    Response.json(fixtures["refreshToken-token"]),
    Response.json(fixtures["queued-job"], { status: 202 }),
    Response.json(fixtures["finished-job-resource"]),
    Response.json(fixtures["interview-active"]),
  ];
  const { api, readTurn, calls } = await setup(t, () => responses.shift());
  await api.restore();
  const sessionId = fixtures["interview-active"].session_id;
  const job = await api.answerInterview(sessionId, fixtures["interview-answer"], "answer-v2-test");
  assert.deepEqual(await readTurn(sessionId, job.job_id), fixtures["interview-active"]);
  assert.equal(calls[1].path, `/api/v2/sessions/${sessionId}/interview/turns`);
  assert.equal(calls[1].key, "answer-v2-test");
  assert.deepEqual(calls[1].body, fixtures["interview-answer"]);
  assert.equal(calls[2].path, `/api/v2/jobs/${job.job_id}`);
});
