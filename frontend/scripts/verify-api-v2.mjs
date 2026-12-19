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
    if (options.body instanceof FormData) assert.equal(options.headers.get("Content-Type"), null);
    const call = {
      path,
      method: options.method ?? "GET",
      token: options.headers.get("Authorization"),
      key: options.headers.get("Idempotency-Key"),
      credentials: options.credentials,
      body: typeof options.body === "string" ? JSON.parse(options.body) : options.body,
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
  const { api, ApiError } = await import(`${moduleUrl}#${encodeURIComponent(t.name)}`);
  return { api, ApiError, calls, storage };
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
    Response.json(fixtures["interview-active"]),
  ];
  const { api, calls } = await setup(t, () => responses.shift());
  await api.restore();
  const sessionId = fixtures["interview-active"].session_id;
  const job = await api.answerInterview(sessionId, fixtures["interview-answer"], "answer-v2-test");
  assert.deepEqual(job, fixtures["queued-job"]);
  assert.deepEqual(await api.getInterview(sessionId), fixtures["interview-active"]);
  assert.equal(calls[1].path, `/api/v2/sessions/${sessionId}/interview/turns`);
  assert.equal(calls[1].key, "answer-v2-test");
  assert.deepEqual(calls[1].body, fixtures["interview-answer"]);
  assert.equal(calls[2].path, `/api/v2/sessions/${sessionId}/interview`);
});

test("recovery reads context, the saved deadline and a terminal error from its Job", async (t) => {
  const responses = [
    Response.json(fixtures["refreshToken-token"]),
    Response.json(fixtures["context-recovery"]),
    Response.json(fixtures["interview-active"]),
    Response.json(fixtures["turn-failure-recovery"]),
    Response.json(fixtures["job-failure"]),
  ];
  const { api, calls } = await setup(t, () => responses.shift());
  await api.restore();
  const sessionId = fixtures["interview-active"].session_id;
  assert.deepEqual(await api.getSession(sessionId), fixtures["context-recovery"]);
  assert.deepEqual(await api.getInterview(sessionId), fixtures["interview-active"]);
  const failed = await api.getInterview(sessionId);
  assert.equal(failed.status, "failed");
  assert.deepEqual((await api.getJob(failed.turn_job.job_id)).error, fixtures["job-failure"].error);
  assert.deepEqual(calls.slice(1).map(({ path }) => path), [
    `/api/v2/sessions/${sessionId}`,
    `/api/v2/sessions/${sessionId}/interview`,
    `/api/v2/sessions/${sessionId}/interview`,
    `/api/v2/jobs/${failed.turn_job.job_id}`,
  ]);
});

test("PDF upload sends multipart with the same key after a token refresh", async (t) => {
  const responses = [
    Response.json(fixtures["login-token"]),
    new Response(null, { status: 401 }),
    Response.json(fixtures["refreshToken-token"]),
    Response.json(fixtures["uploadResume-queued"], { status: 202 }),
  ];
  const { api, calls } = await setup(t, () => responses.shift());
  await api.restore();
  const queued = fixtures["uploadResume-queued"];
  const file = new File(["%PDF-1.7"], "resume.pdf", { type: "application/pdf" });
  assert.deepEqual(await api.uploadResume(queued.session_id, file, "pdf-upload-test"), queued);
  assert.equal(calls[3].path, `/api/v2/sessions/${queued.session_id}/resume`);
  assert.equal(calls[3].key, "pdf-upload-test");
  assert.deepEqual([...calls[3].body.entries()], [["file", file]]);
  assert.deepEqual(calls[3], { ...calls[1], token: calls[3].token });
});

test("portfolio submission sends the shared repository and consent payload", async (t) => {
  const token = fixtures["refreshToken-token"];
  const payload = fixtures["candidate-portfolio"];
  const queued = fixtures["analyzePortfolio-queued"];
  const responses = [Response.json(token), Response.json(queued, { status: 202 })];
  const { api, calls } = await setup(t, () => responses.shift());
  await api.restore();
  assert.deepEqual(await api.analyzePortfolio(queued.session_id, payload, "portfolio-test-key"), queued);
  assert.deepEqual(calls[1], {
    path: `/api/v2/sessions/${queued.session_id}/portfolio`, method: "POST",
    token: `Bearer ${token.access_token}`, key: "portfolio-test-key", credentials: "include", body: payload,
  });
});

test("a late answer returns the shared error and cancellation uses its own key", async (t) => {
  const responses = [
    Response.json(fixtures["refreshToken-token"]),
    Response.json(fixtures["deadline-conflict"], { status: 409 }),
    Response.json(fixtures["interview-cancelled"]),
  ];
  const { api, ApiError, calls } = await setup(t, () => responses.shift());
  await api.restore();
  const sessionId = fixtures["interview-active"].session_id;
  await assert.rejects(api.answerInterview(sessionId, fixtures["interview-answer"], "late-v2-test"), (error) =>
    error instanceof ApiError && error.status === 409 && error.message === fixtures["deadline-conflict"].message,
  );
  assert.deepEqual(await api.cancelInterview(sessionId, "cancel-v2-test"), fixtures["interview-cancelled"]);
  assert.deepEqual(calls[2], {
    path: `/api/v2/sessions/${sessionId}/interview/cancel`,
    method: "POST",
    token: `Bearer ${fixtures["refreshToken-token"].access_token}`,
    key: "cancel-v2-test",
    credentials: "include",
    body: undefined,
  });
});

test("v2 report and analyst chat load shared fixtures and retry a failed question with the same key", async (t) => {
  const report = fixtures["report-ready"];
  const queued = fixtures["getReport-queued"];
  const history = fixtures["chat-history-with-evidence"];
  const question = fixtures["chat-question"];
  const problem = fixtures["error-dependency_unavailable"];
  const conflict = fixtures["error-conflict"];
  const responses = [
    Response.json(fixtures["refreshToken-token"]),
    Response.json(queued, { status: 202 }),
    Response.json(conflict, { status: 409 }),
    Response.json(report),
    Response.json(problem, { status: 503 }),
    Response.json(fixtures["chat-reply"]),
    Response.json(history),
  ];
  const { api, ApiError, calls } = await setup(t, () => responses.shift());
  const token = await api.restore();
  const id = report.session_id;
  const key = "analyst-retry-test";
  assert.deepEqual(await api.getReport(id), queued);
  await assert.rejects(api.getAnalystHistory(id), (error) =>
    error instanceof ApiError && error.status === 409 && error.message === conflict.message,
  );
  assert.deepEqual(await api.getReport(id), report);
  await assert.rejects(api.askAnalyst(id, question, key), (error) =>
    error instanceof ApiError && error.status === 503 && error.message === problem.message,
  );
  assert.deepEqual(await api.askAnalyst(id, question, key), fixtures["chat-reply"]);
  assert.deepEqual(await api.getAnalystHistory(id), history);

  const path = `/api/v2/sessions/${id}/report`;
  assert.deepEqual(calls.slice(1).map(({ path, method }) => [method, path]), [
    ["GET", path], ["GET", `${path}/chat`], ["GET", path],
    ["POST", `${path}/chat`], ["POST", `${path}/chat`], ["GET", `${path}/chat`],
  ]);
  assert.ok(calls.slice(1).every(({ token: header }) => header === `Bearer ${token.access_token}`));
  assert.equal(calls[4].key, key);
  assert.deepEqual(calls[4].body, question);
  assert.deepEqual(calls[5], calls[4]);
});
