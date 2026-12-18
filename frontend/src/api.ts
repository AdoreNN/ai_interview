import type { Error as ApiProblem, Interview, Job, Session, SessionCreate, Sessions, Token, UserTurn } from "./api-v2.generated";

const API_ROOT = (import.meta.env?.VITE_API_BASE_URL ?? "/api/v2").replace(/\/$/, "");
const SESSION_MARKER = "grillo_signed_in";
let access: Token | null = null;
let refreshInFlight: Promise<Token> | null = null;

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, options: RequestInit = {}, token?: string): Promise<T> {
  const headers = new Headers(options.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (options.body) headers.set("Content-Type", "application/json");

  let response: Response;
  try {
    response = await fetch(`${API_ROOT}${path}`, { ...options, headers, credentials: "include" });
  } catch {
    throw new ApiError("Не удалось связаться с сервером.", 0);
  }

  if (!response.ok) {
    const problem: Partial<ApiProblem> | null = await response.json().catch(() => null);
    throw new ApiError(problem?.message || "Сервер не смог выполнить запрос", response.status);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

function authRequest<T>(action: () => Promise<T>): Promise<T> {
  return navigator.locks ? navigator.locks.request("grillo-auth", action) : action();
}

function remember(token: Token) {
  access = token;
  localStorage.setItem(SESSION_MARKER, "1");
  return token;
}

function forget() {
  access = null;
  localStorage.removeItem(SESSION_MARKER);
}

function refresh(userId?: string): Promise<Token> {
  refreshInFlight ??= authRequest(async () => {
    const token = await request<Token>("/auth/refresh", { method: "POST" });
    if (userId && token.user_id !== userId) throw new ApiError("Войдите снова.", 401);
    return remember(token);
  }).finally(() => { refreshInFlight = null; });
  return refreshInFlight;
}

async function authorized<T>(path: string, options?: RequestInit): Promise<T> {
  const initial = access;
  if (!initial) throw new ApiError("Войдите снова.", 401);
  try {
    return await request<T>(path, options, initial.access_token);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error;
    const current = access === initial ? await refresh(initial.user_id) : access;
    if (current?.user_id !== initial.user_id) throw new ApiError("Войдите снова.", 401);
    return request<T>(path, options, current.access_token);
  }
}

function mutate<T>(path: string, key: string, payload?: object): Promise<T> {
  return authorized<T>(path, {
    method: "POST",
    headers: { "Idempotency-Key": key },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
}

function sign(path: string, email: string, password: string): Promise<Token> {
  return authRequest(async () => remember(await request<Token>(path, {
    method: "POST",
    body: JSON.stringify({ email, password }),
  })));
}

export const api = {
  hasSavedLogin: () => localStorage.getItem(SESSION_MARKER) === "1",
  forget,
  restore: () => refresh(),
  signIn: (email: string, password: string) => sign("/auth/sign-in", email, password),
  signUp: (email: string, password: string) => sign("/auth/sign-up", email, password),
  signOut: () => authRequest(async () => {
    try {
      await request<void>("/auth/sign-out", { method: "POST" });
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) throw error;
    }
    forget();
  }),

  listSessions: (cursor?: string) =>
    authorized<Sessions>(cursor ? `/sessions?cursor=${encodeURIComponent(cursor)}` : "/sessions"),
  getSession: (id: string) => authorized<Session>(`/sessions/${id}`),
  createSession: (payload: SessionCreate, key: string) => mutate<Session>("/sessions", key, payload),
  getInterview: (id: string) => authorized<Interview>(`/sessions/${id}/interview`),
  startInterview: (id: string, key: string) => mutate<Job>(`/sessions/${id}/interview/start`, key),
  answerInterview: (id: string, payload: UserTurn, key: string) =>
    mutate<Job>(`/sessions/${id}/interview/turns`, key, payload),
};

export async function readTurn(sessionId: string, jobId: string): Promise<Interview> {
  const userId = access?.user_id;
  for (let attempt = 0; attempt < 200; attempt += 1) {
    if (access?.user_id !== userId) throw new ApiError("Войдите снова.", 401);
    const job = await authorized<Job>(`/jobs/${jobId}`);
    if (access?.user_id !== userId) throw new ApiError("Войдите снова.", 401);
    if (job.status === "succeeded") return api.getInterview(sessionId);
    if (job.status === "failed") throw new ApiError(job.error?.message ?? "Ход не удалось обработать.", 409);
    await new Promise((resolve) => window.setTimeout(resolve, 750));
  }
  throw new ApiError("Обработка продолжается. Откройте сессию ещё раз, чтобы обновить состояние.", 408);
}
