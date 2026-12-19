import type {
  ChatAsk, ChatReply, Error as ApiProblem, History, Interview, Job, PortfolioRequest, Report, Session, SessionCreate,
  Sessions, Token, Transcript, UserTurn,
} from "./api-v2.generated";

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

async function requestResponse(path: string, options: RequestInit = {}, token?: string): Promise<Response> {
  const headers = new Headers(options.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (typeof options.body === "string") headers.set("Content-Type", "application/json");

  let response: Response;
  try {
    response = await fetch(`${API_ROOT}${path}`, {
      signal: AbortSignal.timeout(15_000), ...options, headers, credentials: "include",
    });
  } catch {
    throw new ApiError("Не удалось связаться с сервером.", 0);
  }

  if (!response.ok) {
    const problem: Partial<ApiProblem> | null = await response.json().catch(() => null);
    throw new ApiError(problem?.message || "Сервер не смог выполнить запрос", response.status);
  }
  return response;
}

async function request<T>(path: string, options: RequestInit = {}, token?: string): Promise<T> {
  const response = await requestResponse(path, options, token);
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

async function authorizedResponse(path: string, options?: RequestInit): Promise<Response> {
  const initial = access;
  if (!initial) throw new ApiError("Войдите снова.", 401);
  try {
    return await requestResponse(path, options, initial.access_token);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error;
    const current = access === initial ? await refresh(initial.user_id) : access;
    if (current?.user_id !== initial.user_id) throw new ApiError("Войдите снова.", 401);
    return requestResponse(path, options, current.access_token);
  }
}

async function authorized<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await authorizedResponse(path, options);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

async function getInterview(id: string) {
  const response = await authorizedResponse(`/sessions/${id}/interview`);
  const state: Interview & { tts_enabled?: boolean; stt_enabled?: boolean } = await response.json();
  if (response.headers.has("X-TTS-Enabled")) state.tts_enabled = response.headers.get("X-TTS-Enabled") === "true";
  if (response.headers.has("X-STT-Enabled")) state.stt_enabled = response.headers.get("X-STT-Enabled") === "true";
  return state;
}

async function transcribeAnswer(id: string, questionId: string | undefined, audio: Blob, signal: AbortSignal) {
  if (!questionId) throw new ApiError("Вопрос больше не открыт.", 409);
  const body = new FormData();
  body.set("file", audio, "answer");
  body.set("question_id", questionId);
  const requestSignal = AbortSignal.any([signal, AbortSignal.timeout(150_000)]);
  let job = await authorized<Job>(`/sessions/${id}/interview/transcriptions`, {
    method: "POST", body, headers: { "Idempotency-Key": crypto.randomUUID() }, signal: requestSignal,
  });
  while (job.status === "queued" || job.status === "running") {
    await new Promise(resolve => window.setTimeout(resolve, 750));
    requestSignal.throwIfAborted();
    job = await authorized<Job>(`/jobs/${job.job_id}`, { signal: requestSignal });
  }
  if (job.status !== "succeeded" || !job.result) {
    throw new ApiError(job.error?.message ?? "Не удалось распознать ответ.", 503);
  }
  const result = await authorized<Transcript>(`/sessions/${id}/interview/transcriptions/${job.result.resource_id}`, { signal: requestSignal });
  if (result.question_id !== questionId) throw new ApiError("Вопрос больше не открыт.", 409);
  return result;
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
  codingHint: (task: string, code: string, error: string, signal: AbortSignal) =>
    authorized<{ hint: string | null }>("/coding/hint", {
      method: "POST", body: JSON.stringify({ task, code, error }), signal,
    }),
  createSession: (payload: SessionCreate, key: string) => mutate<Session>("/sessions", key, payload),
  uploadResume: (id: string, file: File, key: string) => {
    const body = new FormData();
    body.set("file", file);
    return authorized<Job>(`/sessions/${id}/resume`, {
      method: "POST", headers: { "Idempotency-Key": key }, body,
    });
  },
  analyzePortfolio: (id: string, payload: PortfolioRequest, key: string) =>
    mutate<Job>(`/sessions/${id}/portfolio`, key, payload),
  getInterview,
  transcribeAnswer,
  getTranscription: (id: string, transcriptionId: string, signal: AbortSignal) =>
    authorized<Transcript>(`/sessions/${id}/interview/transcriptions/${transcriptionId}`, { signal }),
  interviewAudioStream: (id: string, audioKey: string, signal: AbortSignal) =>
    authorizedResponse(`/sessions/${id}/interview/questions/${audioKey}/audio?stream=true`, { signal }),
  interviewAudio: async (id: string, audioKey: string, signal: AbortSignal) =>
    (await authorizedResponse(`/sessions/${id}/interview/questions/${audioKey}/audio`, { signal })).blob(),
  getJob: (id: string) => authorized<Job>(`/jobs/${id}`),
  startInterview: (id: string, key: string) => mutate<Job>(`/sessions/${id}/interview/start`, key),
  answerInterview: (id: string, payload: UserTurn, key: string) =>
    mutate<Job>(`/sessions/${id}/interview/turns`, key, payload),
  cancelInterview: (id: string, key: string) => mutate<Interview>(`/sessions/${id}/interview/cancel`, key),
  getReport: (id: string) => authorized<Report | Job>(`/sessions/${id}/report`),
  getAnalystHistory: (id: string) => authorized<History>(`/sessions/${id}/report/chat`),
  askAnalyst: (id: string, payload: ChatAsk, key: string) => mutate<ChatReply>(`/sessions/${id}/report/chat`, key, payload),
};
