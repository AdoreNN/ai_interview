import { FormEvent, KeyboardEvent, ReactNode, useCallback, useEffect, useEffectEvent, useRef, useState } from "react";
import { api, ApiError } from "./api";
import type { History, Interview, Job, PortfolioRequest, PortfolioSource, Quote, Report, Session, SessionCreate, Token } from "./api-v2.generated";
import { Icon } from "./Icons";
import { playPcmStream } from "./audioStream";
import { useAnswerRecorder } from "./answerRecorder";
import { downloadInterviewReport, reportAxisLabels } from "./interviewReport";
import { SettingsDialog } from "./SettingsDialog";
import { CodingPractice } from "./CodingPractice";
import { RoutedAudio } from "./RoutedAudio";
import { readPreferences, savePreferences, setAudioOutput, supportsOutputSelection } from "./preferences";
import type { Preferences } from "./preferences";
import type {
  ChatMessage,
  ExperienceLevel,
  InterviewResponse,
  InterviewSession,
  InterviewProgress,
  StageAgent,
} from "./types";

const demoSessions: InterviewSession[] = [
  {
    session_id: "demo-product",
    created_at: new Date().toISOString(),
    title: "Product designer · Яндекс",
    target_position: "Senior Product Designer",
    level: "senior",
    status: "in_progress",
    has_resume: true,
    mode: "standard",
    answer_limit_seconds: 120,
  },
  {
    session_id: "demo-python",
    created_at: new Date(Date.now() - 86400000).toISOString(),
    title: "Python developer",
    target_position: "Middle Python Developer",
    level: "middle",
    status: "completed",
    has_resume: true,
    mode: "standard",
    answer_limit_seconds: 120,
  },
  {
    session_id: "demo-analyst",
    created_at: new Date(Date.now() - 172800000).toISOString(),
    title: "Системный аналитик",
    target_position: "Junior System Analyst",
    level: "junior",
    status: "created",
    has_resume: false,
    mode: "standard",
    answer_limit_seconds: 120,
  },
];

const initialDemoInterview: InterviewResponse = {
  status: "in_progress",
  current_question:
    "Представьте, что после запуска нового онбординга конверсия выросла, но количество обращений в поддержку увеличилось на 35%. Как вы будете разбираться в ситуации?",
  messages: [
    {
      role: "assistant",
      content:
        "Привет! Я изучил ваше резюме и подготовил вопросы под позицию Senior Product Designer. Начнём с небольшого знакомства, затем перейдём к кейсам и продуктовым решениям.",
    },
    {
      role: "assistant",
      content: "Расскажите о проекте, в котором ваше дизайнерское решение заметно повлияло на продуктовую метрику.",
    },
    {
      role: "user",
      content:
        "В финтех-приложении я переработал первый сценарий перевода. Мы начали с анализа воронки и интервью с пользователями, после чего сократили путь с пяти шагов до трёх. Конверсия в завершённый перевод выросла на 18%.",
    },
    {
      role: "assistant",
      content:
        "Представьте, что после запуска нового онбординга конверсия выросла, но количество обращений в поддержку увеличилось на 35%. Как вы будете разбираться в ситуации?",
    },
  ],
  evaluation_log: [
    {
      skill: "hr.impact",
      score: 8,
      reason: "Ответ содержит контекст, действие и измеримый результат.",
    },
  ],
  final_feedback: null,
};

const demoFollowups = [
  "Какие качественные и количественные данные вы соберёте в первую очередь и почему?",
  "Команда не согласна с вашим решением, а сроки не позволяют провести полноценное исследование. Как будете действовать?",
];

const completedDemoInterview: InterviewResponse = {
  status: "completed",
  current_question: null,
  messages: [
    { role: "assistant", content: "Как вы нашли причину медленного запроса в PostgreSQL?" },
    { role: "user", content: "Сравнил планы через EXPLAIN ANALYZE. Составной индекс ускорил запрос по двум полям." },
    { role: "assistant", content: "Как вы проверили влияние индекса на операции записи?" },
    { role: "user", content: "Замерил время вставки и обновления на тестовой базе с близким объёмом данных." },
  ],
  evaluation_log: [{ skill: "tech.postgresql", score: 8 }],
  final_feedback: {
    skill_averages: { PostgreSQL: 8 },
    weaknesses: ["Укажите результаты замеров до и после добавления индекса."],
  },
};

const workspaceTitles = { interviews: "Интервью", resumes: "Мои резюме", coding: "Лайвкодинг", settings: "Настройки" };
type WorkspacePage = keyof typeof workspaceTitles;

const stageLabels: Record<StageAgent, string> = {
  hr: "HR",
  tech: "Техника",
  manager: "Процессы",
};

const stageOrder: StageAgent[] = ["hr", "tech", "manager"];

// демо-режим без бэкенда: этап определяем по последней оценке
function demoProgress(interview: InterviewResponse): InterviewProgress {
  const completed = interview.status === "completed";
  const last = interview.evaluation_log.at(-1)?.skill.split(".")[0] as StageAgent | undefined;
  const current = completed ? stageOrder.length : Math.max(0, stageOrder.indexOf(last ?? "hr"));
  return {
    percent: completed ? 100 : Math.round((current / stageOrder.length) * 100),
    stages: stageOrder.map((agent, index) => ({
      agent,
      topics_total: 1,
      topics_done: index < current ? 1 : 0,
      status: index < current ? "done" : index === current ? "current" : "upcoming",
    })),
  };
}

const experienceLabels: Record<ExperienceLevel, string> = {
  intern: "Intern",
  junior: "Junior",
  middle: "Middle",
  senior: "Senior",
};

function messageFor(error: unknown) {
  if (error instanceof ApiError) return error.message;
  return "Что-то пошло не так. Попробуйте ещё раз.";
}

function sessionSummary(session: Session): InterviewSession {
  return {
    session_id: session.session_id,
    created_at: session.created_at,
    title: session.title,
    target_position: session.target_position,
    level: session.level,
    mode: session.mode,
    answer_limit_seconds: session.answer_limit_seconds,
    status: session.status,
    has_resume: Boolean(session.resume),
    portfolio: session.portfolio,
    context: { resume_job: session.resume_job, portfolio_job: session.portfolio_job },
  };
}

function interviewView(state: Interview & { tts_enabled?: boolean; stt_enabled?: boolean }): InterviewResponse {
  const messages: ChatMessage[] = [];
  const evaluationLog: InterviewResponse["evaluation_log"] = [];
  for (const turn of state.turns) {
    messages.push({ role: "assistant", content: turn.question.prompt, audioKey: `${turn.question.question_id}/question` });
    if (turn.answer !== null) messages.push({ role: "user", content: turn.answer, answerId: turn.answer_message_id });
    if (turn.response_kind === "timeout") messages.push({ role: "assistant", content: "Время ответа истекло." });
    if (turn.reaction) messages.push({ role: "assistant", content: turn.reaction, audioKey: `${turn.question.question_id}/reaction` });
    if (turn.score !== null) {
      evaluationLog.push({ skill: `${turn.question.stage}.${turn.question.topic}`, score: turn.score, reason: turn.reason });
    }
  }
  if (state.question) messages.push({ role: "assistant", content: state.question.prompt, audioKey: `${state.question.question_id}/question` });
  return {
    status: state.status,
    tts_enabled: state.tts_enabled,
    stt_enabled: state.stt_enabled,
    current_question: state.question?.prompt ?? null,
    question: state.question,
    turn_job: state.turn_job,
    transcription_job: state.transcription_job,
    report_status: state.report_status,
    report_job_id: state.report_job_id,
    messages,
    evaluation_log: evaluationLog,
    progress: {
      percent: state.progress_percent,
      stages: state.stages.map((stage) => ({ ...stage, agent: stage.stage })),
    },
    final_feedback: null,
  };
}

function isPending(status?: Job["status"]): boolean {
  return status === "queued" || status === "running";
}

function useMutationKey() {
  const last = useRef<{ payload: string; key: string } | null>(null);
  return (payload: object) => {
    const body = JSON.stringify(payload);
    if (last.current?.payload !== body) last.current = { payload: body, key: crypto.randomUUID() };
    return last.current.key;
  };
}

function App() {
  const [account, setAccount] = useState<Token | null>(null);
  const [demoMode, setDemoMode] = useState(false);
  const [restoring, setRestoring] = useState(api.hasSavedLogin);
  const [restoreError, setRestoreError] = useState("");

  const [preferences, setPreferences] = useState(readPreferences);

  useEffect(() => {
    savePreferences(preferences);
    const system = window.matchMedia("(prefers-color-scheme: dark)");
    function applyTheme() {
      const theme = preferences.theme === "system" ? (system.matches ? "dark" : "light") : preferences.theme;
      document.documentElement.dataset.theme = theme;
      document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "dark" ? "#0b0b0c" : "#f6f7f3");
    }
    applyTheme();
    system.addEventListener("change", applyTheme);
    return () => system.removeEventListener("change", applyTheme);
  }, [preferences]);

  useEffect(() => {
    localStorage.removeItem("grillo_token");
    localStorage.removeItem("grillo_email");
    if (!api.hasSavedLogin()) return;
    let active = true;
    api.restore().then((auth) => {
      if (active) setAccount(auth);
    }).catch((error: unknown) => {
      if (!active) return;
      if (error instanceof ApiError && error.status === 401) api.forget();
      else setRestoreError(messageFor(error));
    }).finally(() => {
      if (active) setRestoring(false);
    });
    return () => { active = false; };
  }, []);

  if (demoMode) {
    return <Workspace key="demo" demoMode email="" preferences={preferences} onPreferencesChange={setPreferences} onExit={async () => setDemoMode(false)} onExpired={() => {}} />;
  }
  if (!account) {
    return <AuthScreen
      restoring={restoring}
      restoreError={restoreError}
      onAuthenticated={setAccount}
      onDemo={() => setDemoMode(true)}
    />;
  }
  return <Workspace
    key={account.user_id}
    demoMode={false}
    email={account.email}
    preferences={preferences}
    onPreferencesChange={setPreferences}
    selectionKey={`grillo_session:${account.user_id}`}
    onExit={async () => {
      await api.signOut();
      setAccount(null);
    }}
    onExpired={() => {
      api.forget();
      setAccount(null);
    }}
  />;
}

function Workspace({
  demoMode, email, selectionKey, onExit, onExpired, preferences, onPreferencesChange,
}: {
  demoMode: boolean;
  email: string;
  selectionKey?: string;
  onExit: () => Promise<void>;
  onExpired: () => void;
  preferences: Preferences;
  onPreferencesChange: (value: Preferences | ((previous: Preferences) => Preferences)) => void;
}) {
  const [sessions, setSessions] = useState<InterviewSession[]>(demoMode ? demoSessions : []);
  const [selectedId, setSelectedId] = useState(() =>
    selectionKey ? sessionStorage.getItem(selectionKey) : demoSessions[0].session_id,
  );
  const [interview, setInterview] = useState<InterviewResponse | null>(demoMode ? initialDemoInterview : null);
  const demoInterviews = useRef<Record<string, InterviewResponse>>({
    "demo-product": initialDemoInterview, "demo-python": completedDemoInterview,
  });
  const [page, setPage] = useState<WorkspacePage>("interviews");
  const settingsKey = `grillo_answer_seconds:${selectionKey ?? "demo"}`;
  const [answerSeconds, setAnswerSeconds] = useState(() => {
    const saved = Number(localStorage.getItem(settingsKey));
    return Number.isInteger(saved) && saved >= 30 && saved <= 600 ? saved : 120;
  });
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [loading, setLoading] = useState(!demoMode);
  const [cursor, setCursor] = useState<string | null>(null);
  const [error, setError] = useState("");
  const mounted = useRef(false);
  const selectedSession = sessions.find((item) => item.session_id === selectedId) ?? null;
  const context = selectedSession?.context;
  const pendingContext = isPending(context?.resume_job?.status) || isPending(context?.portfolio_job?.status);
  const pendingInterview = (interview?.status === "in_progress" && !interview.question)
    || isPending(interview?.turn_job?.status) || isPending(interview?.transcription_job?.status)
    || interview?.report_status === "pending";
  const deadline = interview?.question ? Date.parse(interview.question.deadline_at) : undefined;

  const handleNewShortcut = useEffectEvent((event: globalThis.KeyboardEvent) => {
    if (event.defaultPrevented || event.isComposing || event.repeat || !event.altKey || !event.shiftKey
      || event.ctrlKey || event.metaKey || event.code !== "KeyN") return;
    event.preventDefault();
    newInterview();
  });

  useEffect(() => {
    const onKeyDown = (event: globalThis.KeyboardEvent) => handleNewShortcut(event);
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    mounted.current = true;
    let active = true;
    if (!demoMode) {
      void Promise.allSettled([
        api.listSessions().then((page) => {
          if (!active) return;
          setSessions((items) => [
            ...items,
            ...page.items.filter((item) => !items.some((current) => current.session_id === item.session_id)).map(sessionSummary),
          ]);
          setCursor(page.next_cursor);
        }),
        selectedId ? loadSelection(selectedId, () => active) : undefined,
      ]).then((results) => {
        if (!active) return;
        const failure = results.find((result) => result.status === "rejected");
        if (failure) showError(failure.reason);
        setLoading(false);
      });
    }
    return () => {
      active = false;
      mounted.current = false;
    };
  }, [demoMode]);

  useEffect(() => {
    if (demoMode || !selectedId || loading || (!pendingContext && !pendingInterview && deadline === undefined)) return;
    const id = selectedId;
    let active = true;
    let timer: number;
    async function update() {
      try {
        if (pendingInterview || (deadline !== undefined && deadline <= Date.now())) {
          const next = await api.getInterview(id);
          if (active) applyInterview(id, interviewView(next));
        }
        if (active && pendingContext) {
          const fresh = await api.getSession(id);
          if (active) saveSession(sessionSummary(fresh));
        }
      } catch (error) {
        if (!active) return;
        showError(error);
        if (error instanceof ApiError && error.status > 0 && error.status < 500) return;
      }
      if (active) timer = window.setTimeout(update, 1000);
    }
    timer = window.setTimeout(update, pendingContext || pendingInterview ? 0 : Math.max(0, (deadline ?? 0) - Date.now()));
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [demoMode, selectedId, loading, pendingContext, pendingInterview, deadline]);

  function rememberSelection(id: string | null) {
    if (selectionKey) {
      if (id) sessionStorage.setItem(selectionKey, id);
      else sessionStorage.removeItem(selectionKey);
    }
    setSelectedId(id);
  }

  function saveSession(session: InterviewSession) {
    setSessions((items) => items.some((item) => item.session_id === session.session_id)
      ? items.map((item) => item.session_id === session.session_id ? session : item)
      : [session, ...items]);
  }

  function applyInterview(id: string, next: InterviewResponse) {
    if (demoMode) demoInterviews.current[id] = next;
    setInterview(next);
    setSessions((items) => items.map((item) => item.session_id === id && item.status !== next.status
      ? { ...item, status: next.status }
      : item));
  }

  async function loadSelection(id: string, active: () => boolean) {
    const fresh = await api.getSession(id).catch((error: unknown) => {
      if (active() && error instanceof ApiError && error.status === 404) rememberSelection(null);
      throw error;
    });
    if (!active()) return;
    saveSession(sessionSummary(fresh));
    if (fresh.status === "created") return;
    const state = await api.getInterview(id);
    if (active()) applyInterview(id, interviewView(state));
  }

  function showError(error?: unknown) {
    if (!mounted.current) return;
    if (!demoMode && error instanceof ApiError && error.status === 401) onExpired();
    else setError(error === undefined ? "" : messageFor(error));
  }

  async function loadMore() {
    if (!cursor || loading || demoMode) return;
    setLoading(true);
    setError("");
    try {
      const page = await api.listSessions(cursor);
      setSessions((items) => [...items, ...page.items.filter(
        (session) => !items.some((item) => item.session_id === session.session_id),
      ).map(sessionSummary)]);
      setCursor(page.next_cursor);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }

  async function chooseSession(session: InterviewSession) {
    openPage("interviews");
    if (session.session_id === selectedId && (interview || session.status === "created")) return;
    rememberSelection(session.session_id);
    setError("");
    setInterview(null);
    if (demoMode) {
      setInterview(demoInterviews.current[session.session_id] ?? null);
      return;
    }
    setLoading(true);
    try {
      await loadSelection(session.session_id, () => mounted.current);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }

  function openPage(next: WorkspacePage) {
    setPage(next);
    setSidebarOpen(false);
  }

  function newInterview() {
    if (loading) return;
    rememberSelection(null);
    setInterview(null);
    setError("");
    openPage("interviews");
  }

  async function logout() {
    setLoading(true);
    setError("");
    try {
      await onExit();
    } catch (error) {
      showError(error);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="app-shell">
      <Sidebar
        open={sidebarOpen}
        sessions={sessions}
        selectedId={selectedId}
        email={email}
        demoMode={demoMode}
        page={page}
        loading={loading}
        hasMore={Boolean(cursor)}
        onMore={() => void loadMore()}
        onClose={() => setSidebarOpen(false)}
        onNew={newInterview}
        onNavigate={openPage}
        onSelect={(item) => void chooseSession(item)}
        onLogout={logout}
      />

      <main className="main-panel">
        {error && (
          <div className="toast" role="alert">
            <span>{error}</span>
            <button aria-label="Закрыть сообщение" onClick={() => setError("")}>
              <Icon name="close" />
            </button>
          </div>
        )}

        <Topbar
          session={selectedSession}
          interview={interview}
          loading={loading}
          page={page}
          onMenu={() => setSidebarOpen(true)}
        />

        <div className="workspace-pane" hidden={page !== "interviews"}>
          {selectedSession && interview ? (
            <InterviewView
              key={selectedSession.session_id}
              session={selectedSession}
              interview={interview}
              loading={loading}
              demoMode={demoMode}
              onInterviewChange={(next) => applyInterview(selectedSession.session_id, next)}
              onLoading={setLoading}
              onError={showError}
              preferences={preferences}
            />
          ) : (
            <SetupView
              key={selectedSession?.session_id ?? "new"}
              existingSession={selectedSession}
              loading={loading}
              demoMode={demoMode}
              defaultAnswerSeconds={answerSeconds}
              onLoading={setLoading}
              onError={showError}
              onSessionChange={saveSession}
              onReady={(session, nextInterview) => {
                saveSession(session);
                rememberSelection(session.session_id);
                if (nextInterview) applyInterview(session.session_id, nextInterview);
                else setInterview(null);
              }}
            />
          )}
        </div>
        {page === "resumes" && <ResumeSessions sessions={sessions} loading={loading} hasMore={Boolean(cursor)}
          onSelect={chooseSession} onMore={loadMore} onNew={newInterview} />}
        {page === "coding" && <CodingPractice demoMode={demoMode} />}
        {page === "settings" && <SettingsView email={email} answerSeconds={answerSeconds} preferences={preferences} onPreferencesChange={onPreferencesChange}
          onSave={(seconds) => {
            localStorage.setItem(settingsKey, String(seconds));
            setAnswerSeconds(seconds);
          }} />}
      </main>
    </div>
  );
}

function AuthScreen({
  restoring,
  restoreError,
  onAuthenticated,
  onDemo,
}: {
  restoring: boolean;
  restoreError: string;
  onAuthenticated: (auth: Token) => void;
  onDemo: () => void;
}) {
  const [isSignUp, setIsSignUp] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [passwordConfirmation, setPasswordConfirmation] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (loading || restoring) return;
    if (isSignUp && password !== passwordConfirmation) {
      setError("Пароли не совпадают");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const auth = isSignUp ? await api.signUp(email, password) : await api.signIn(email, password);
      onAuthenticated(auth);
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="auth-layout">
      <section className="auth-story">
        <a className="brand brand--large brand--link" href="/" aria-label="На главную">
          <span className="brand-mark">g</span>
          <span>grillo</span>
        </a>
        <div className="auth-copy">
          <p className="eyebrow">AI INTERVIEW PRACTICE</p>
          <h1>Собеседование, после которого становишься сильнее.</h1>
          <p>
            Персональные вопросы по вашему резюме, честная оценка ответов и понятный план роста.
          </p>
        </div>
      </section>

      <section className="auth-form-wrap">
        <form className="auth-form" onSubmit={submit}>
          <div>
            <p className="eyebrow">{isSignUp ? "НОВЫЙ АККАУНТ" : "С ВОЗВРАЩЕНИЕМ"}</p>
            <h2>{isSignUp ? "Начать подготовку" : "Войти в Grillo"}</h2>
            <p className="muted">
              {isSignUp ? "Создайте аккаунт за минуту." : "Продолжите с того места, где остановились."}
            </p>
          </div>

          <label>
            <span>Электронная почта</span>
            <input
              type="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              placeholder="you@example.com"
              autoComplete="email"
              required
            />
          </label>
          <label>
            <span>Пароль</span>
            <input
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="Минимум 8 символов"
              autoComplete={isSignUp ? "new-password" : "current-password"}
              minLength={isSignUp ? 8 : 1}
              maxLength={128}
              required
            />
          </label>

          {isSignUp && (
            <label>
              <span>Повторите пароль</span>
              <input
                type="password"
                value={passwordConfirmation}
                onChange={(event) => {
                  setPasswordConfirmation(event.target.value);
                  if (error === "Пароли не совпадают") setError("");
                }}
                placeholder="Введите пароль ещё раз"
                autoComplete="new-password"
                minLength={8}
                maxLength={128}
                required
              />
            </label>
          )}

          {(error || restoreError) && <p className="form-error" role="alert">{error || restoreError}</p>}

          <button className="button button--primary button--wide" disabled={loading || restoring} type="submit">
            {restoring ? "Восстанавливаем вход…" : loading ? <span className="spinner" /> : isSignUp ? "Создать аккаунт" : "Войти"}
            {!loading && !restoring && <Icon name="arrow" />}
          </button>

          <button className="button button--ghost button--wide" type="button" disabled={loading} onClick={onDemo}>
            Посмотреть демо
          </button>

          <p className="auth-switch">
            {isSignUp ? "Уже есть аккаунт?" : "Впервые здесь?"}{" "}
            <button
              type="button"
              onClick={() => {
                setIsSignUp((value) => !value);
                setPasswordConfirmation("");
                setError("");
              }}
            >
              {isSignUp ? "Войти" : "Зарегистрироваться"}
            </button>
          </p>
        </form>
      </section>
    </div>
  );
}

function Sidebar({
  open,
  sessions,
  selectedId,
  email,
  demoMode,
  page,
  loading,
  hasMore,
  onClose,
  onNew,
  onNavigate,
  onSelect,
  onLogout,
  onMore,
}: {
  open: boolean;
  sessions: InterviewSession[];
  selectedId: string | null;
  email: string;
  demoMode: boolean;
  page: WorkspacePage;
  loading: boolean;
  hasMore: boolean;
  onClose: () => void;
  onNew: () => void;
  onNavigate: (page: WorkspacePage) => void;
  onSelect: (session: InterviewSession) => void;
  onLogout: () => void;
  onMore: () => void;
}) {
  return (
    <>
      <button
        className={`sidebar-backdrop ${open ? "is-visible" : ""}`}
        aria-label="Закрыть меню"
        onClick={onClose}
      />
      <aside className={`sidebar ${open ? "is-open" : ""}`}>
        <div className="sidebar-head">
          <button className="brand brand--button" type="button" onClick={onNew} disabled={loading} aria-label="На главную">
            <span className="brand-mark">g</span>
            <span>grillo</span>
            {demoMode && <span className="demo-badge">demo</span>}
          </button>
          <button className="icon-button mobile-only" aria-label="Закрыть меню" onClick={onClose}>
            <Icon name="close" />
          </button>
        </div>

        <button className="new-chat" onClick={onNew} disabled={loading} aria-keyshortcuts="Alt+Shift+N">
          <Icon name="plus" />
          <span>Новое интервью</span>
          <kbd>Alt+Shift+N</kbd>
        </button>

        <nav className="sidebar-nav" aria-label="Основная навигация">
          <button className="nav-row" aria-current={page === "interviews" ? "page" : undefined}
            onClick={() => onNavigate("interviews")}>
            <Icon name="chat" />
            <span>Интервью</span>
          </button>
          <button className="nav-row" aria-current={page === "resumes" ? "page" : undefined}
            onClick={() => onNavigate("resumes")}>
            <Icon name="file" />
            <span>Мои резюме</span>
          </button>
          <button className="nav-row" aria-current={page === "coding" ? "page" : undefined}
            onClick={() => onNavigate("coding")}>
            <Icon name="file" />
            <span>Лайвкодинг</span>
          </button>
        </nav>

        <div className="history">
          <p className="section-label">НЕДАВНИЕ</p>
          <div className="history-list">
            {sessions.map((session) => (
              <button
                key={session.session_id}
                className={`history-item ${selectedId === session.session_id ? "is-active" : ""}`}
                onClick={() => onSelect(session)}
                disabled={loading}
              >
                <span className={`status-dot status-dot--${session.status}`} />
                <span className="history-copy">
                  <strong>{session.title}</strong>
                  <small>{experienceLabels[session.level]}</small>
                </span>
                <Icon name="more" />
              </button>
            ))}
            {sessions.length === 0 && <p className="history-empty">Здесь появятся ваши интервью.</p>}
            {hasMore && <button className="button button--ghost" disabled={loading} onClick={onMore}>Показать ещё</button>}
          </div>
        </div>

        <div className="sidebar-foot">
          <button className="nav-row" aria-current={page === "settings" ? "page" : undefined}
            onClick={() => onNavigate("settings")}>
            <Icon name="settings" />
            <span>Настройки</span>
          </button>
          <div className="profile-row">
            <span className="avatar">{email.slice(0, 1).toUpperCase() || "G"}</span>
            <span className="profile-copy">
              <strong>{demoMode ? "Демо-профиль" : email.split("@")[0]}</strong>
              <small>{demoMode ? "Локальный режим" : email}</small>
            </span>
            <button className="icon-button" aria-label="Выйти" onClick={onLogout}>
              <Icon name="logout" />
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}

function Topbar({
  session,
  interview,
  loading,
  page,
  onMenu,
}: {
  session: InterviewSession | null;
  interview: InterviewResponse | null;
  loading: boolean;
  page: WorkspacePage;
  onMenu: () => void;
}) {
  const stage = interview?.status === "completed" ? "Завершено"
    : interview?.status === "failed" ? "Ошибка интервью"
    : interview?.status === "cancelled" ? "Отменено"
    : interview ? "Интервью идёт" : "Подготовка";
  return (
    <header className="topbar">
      <button className="icon-button mobile-only" aria-label="Открыть меню" onClick={onMenu}>
        <Icon name="menu" />
      </button>
      <div className="topbar-title">
        <strong>{page === "interviews" ? session?.title ?? "Новое интервью" : workspaceTitles[page]}</strong>
        {page === "interviews" && <span>{loading ? "Обновляем…" : stage}</span>}
      </div>
      {page === "interviews" && (interview?.status === "completed" || interview?.status === "in_progress") && (
        <div className="stage-pill">
          <span className={interview.status === "completed" ? "pulse pulse--done" : "pulse"} />
          {interview.status === "completed" ? "Интервью завершено" : "Сессия активна"}
        </div>
      )}
    </header>
  );
}

function ResumeSessions({ sessions, loading, hasMore, onSelect, onMore, onNew }: {
  sessions: InterviewSession[];
  loading: boolean;
  hasMore: boolean;
  onSelect: (session: InterviewSession) => Promise<void>;
  onMore: () => Promise<void>;
  onNew: () => void;
}) {
  return (
    <div className="setup-scroll">
      <section className="setup-container">
        <h1>Мои резюме</h1>
        <p className="muted">Выберите сессию, чтобы посмотреть статус резюме или добавить PDF до старта.</p>
        <ul className="resume-sessions">
          {sessions.map((session) => <li key={session.session_id}>
            <button type="button" className="button button--secondary" disabled={loading}
              onClick={() => void onSelect(session)}>
              {session.title} <Icon name="arrow" />
            </button>
          </li>)}
        </ul>
        {hasMore && <button type="button" className="button button--secondary" disabled={loading}
          onClick={() => void onMore()}>Показать ещё</button>}
        {!sessions.length && !loading && <button type="button" className="button button--primary" onClick={onNew}>
          Новое интервью
        </button>}
      </section>
    </div>
  );
}

function SettingsView({ email, answerSeconds, onSave, preferences, onPreferencesChange }: {
  email: string;
  answerSeconds: number;
  onSave: (value: number) => void;
  preferences: Preferences;
  onPreferencesChange: (value: Preferences | ((previous: Preferences) => Preferences)) => void;
}) {
  const [seconds, setSeconds] = useState(String(answerSeconds));
  const [saved, setSaved] = useState(false);
  const [audioSettingsOpen, setAudioSettingsOpen] = useState(false);
  return (
    <div className="setup-scroll">
      <section className="setup-container workspace-settings">
        <h1>Настройки</h1>
        {email && <p className="muted">{email}</p>}
        <form className="setup-form" onSubmit={(event) => {
          event.preventDefault();
          const value = Number(seconds);
          if (!Number.isInteger(value) || value < 30 || value > 600) return;
          onSave(value);
          setSaved(true);
        }}>
          <label className="field">
            <span>Время на ответ в новых интервью, сек.</span>
            <input type="number" min={30} max={600} step={1} required value={seconds}
              onChange={(event) => { setSeconds(event.target.value); setSaved(false); }} />
          </label>
          <button type="submit" className="button button--primary">Сохранить настройки</button>
          {saved && <p role="status">Настройки сохранены.</p>}
        </form>
        <button type="button" className="button button--secondary" onClick={() => setAudioSettingsOpen(true)}>Внешний вид и звук</button>
        {audioSettingsOpen && <SettingsDialog preferences={preferences} onChange={onPreferencesChange} onClose={() => setAudioSettingsOpen(false)} />}
      </section>
    </div>
  );
}

const jobLabels: Record<Job["status"] | "pending", string> = {
  queued: "В очереди",
  running: "Выполняется",
  pending: "Готовится",
  succeeded: "Готово",
  failed: "Ошибка",
};

function JobState({
  label, status, jobId,
}: {
  label: string;
  status: keyof typeof jobLabels;
  jobId?: string | null;
}) {
  const [detail, setDetail] = useState("");
  useEffect(() => {
    if (status !== "failed" || !jobId) return;
    let active = true;
    api.getJob(jobId).then((job) => {
      if (active) setDetail(job.error?.message ?? "");
    }).catch((error: unknown) => {
      if (active) setDetail(`Не удалось получить причину. ${messageFor(error)}`);
    });
    return () => { active = false; };
  }, [status, jobId]);
  return <p className={status === "failed" ? "job-status job-status--failed" : "job-status"} role="status">
    {label} · {jobLabels[status]}
    {status === "failed" && detail && <span>{detail}</span>}
  </p>;
}

function ContextStatus({ session }: { session: InterviewSession }) {
  const { resume_job, portfolio_job } = session.context ?? {};
  return <>
    {resume_job
      ? <JobState key={resume_job.job_id} label="Резюме" status={resume_job.status} jobId={resume_job.job_id} />
      : session.has_resume && <JobState label="Резюме" status="succeeded" />}
    {portfolio_job
      ? <JobState key={portfolio_job.job_id} label="Проверка портфолио" status={portfolio_job.status} jobId={portfolio_job.job_id} />
      : session.portfolio && <JobState label="Портфолио" status="succeeded" />}
  </>;
}

const repositoryUrl = /^https:\/\/github\.com\/[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}\/?$/;
const portfolioReasons: Record<NonNullable<PortfolioSource["reason"]>, string> = {
  not_found: "Репозиторий не найден или закрыт",
  not_public: "Репозиторий закрыт",
  missing_readme: "README не найден или пуст",
  provider_unavailable: "GitHub временно недоступен",
};

function SetupView({
  existingSession,
  loading,
  demoMode,
  defaultAnswerSeconds,
  onLoading,
  onError,
  onSessionChange,
  onReady,
}: {
  existingSession: InterviewSession | null;
  loading: boolean;
  demoMode: boolean;
  defaultAnswerSeconds: number;
  onLoading: (value: boolean) => void;
  onError: (error?: unknown) => void;
  onSessionChange: (session: InterviewSession) => void;
  onReady: (session: InterviewSession, interview: InterviewResponse | null) => void;
}) {
  const [position, setPosition] = useState(existingSession?.target_position ?? "");
  const [title, setTitle] = useState(existingSession?.title ?? "");
  const [level, setLevel] = useState<ExperienceLevel>(existingSession?.level ?? "middle");
  const [mode, setMode] = useState<Session["mode"]>(existingSession?.mode ?? "standard");
  const [secondsDraft, setSeconds] = useState<string | null>(null);
  const seconds = secondsDraft ?? String(existingSession?.answer_limit_seconds ?? defaultAnswerSeconds);
  const [file, setFile] = useState<File | null>(null);
  const [repositories, setRepositories] = useState(() =>
    existingSession?.portfolio?.sources.map(({ repository_url }) => repository_url).join("\n") ?? "",
  );
  const [portfolioConsent, setPortfolioConsent] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const resumeKey = useRef("");
  const mutationKey = useMutationKey();
  const portfolioKey = useMutationKey();
  const portfolioMode = !demoMode && existingSession?.mode === "portfolio_defense";
  const portfolioJob = existingSession?.context?.portfolio_job;
  const waitForPortfolio = portfolioMode && !existingSession.portfolio?.sources.some(
    (source) => source.status === "ready" && source.evidence_ids.length > 0,
  );
  const preparingContext = isPending(existingSession?.context?.resume_job?.status) || isPending(portfolioJob?.status);
  const canStart = !existingSession || existingSession.status === "created";
  const repositoryUrls = repositories.split("\n").map((url) => url.trim().replace(/\/$/, "")).filter(Boolean);
  const validRepositories = repositoryUrls.length >= 1 && repositoryUrls.length <= 3
    && new Set(repositoryUrls.map((url) => url.toLowerCase())).size === repositoryUrls.length
    && repositoryUrls.every((url) => repositoryUrl.test(url) && !/\/\.{1,2}$/.test(url));
  const invalidRepositories = repositoryUrls.length > 0 && !validRepositories;

  async function uploadResume() {
    if (!existingSession || !file || loading) return;
    onError();
    onLoading(true);
    try {
      const { job_id, status } = await api.uploadResume(existingSession.session_id, file, resumeKey.current);
      onSessionChange({
        ...existingSession,
        has_resume: false,
        context: { resume_job: { job_id, status }, portfolio_job: existingSession.context?.portfolio_job ?? null },
      });
      setFile(null);
    } catch (error) {
      onError(error);
    } finally {
      onLoading(false);
    }
  }

  async function addPortfolio() {
    if (!existingSession || !portfolioMode || !canStart || !validRepositories
      || !portfolioConsent || loading || isPending(portfolioJob?.status)) return;
    const payload: PortfolioRequest = { repository_urls: repositoryUrls, consent: true };
    onError();
    onLoading(true);
    try {
      const { job_id, status } = await api.analyzePortfolio(existingSession.session_id, payload,
        portfolioKey({ ...payload, previousJob: portfolioJob?.job_id }));
      onSessionChange({
        ...existingSession,
        portfolio: null,
        context: { resume_job: existingSession.context?.resume_job ?? null, portfolio_job: { job_id, status } },
      });
    } catch (error) {
      onError(error);
    } finally {
      onLoading(false);
    }
  }

  async function begin(event: FormEvent) {
    event.preventDefault();
    if (loading || !position.trim() || preparingContext || waitForPortfolio || !canStart) return;
    const limit = Number(seconds);
    if (!Number.isInteger(limit) || limit < 30 || limit > 600) return;
    const details = {
      title: title.trim() || position.trim().slice(0, 120),
      target_position: position.trim(),
      level,
      answer_limit_seconds: limit,
    };
    onLoading(true);
    onError();
    try {
      if (demoMode) {
        await new Promise((resolve) => window.setTimeout(resolve, 550));
        const session: InterviewSession = {
          ...details,
          session_id: `demo-${Date.now()}`,
          created_at: new Date().toISOString(),
          mode,
          status: "in_progress",
          has_resume: Boolean(file),
        };
        onReady(session, {
          ...initialDemoInterview,
          messages: [
            {
              role: "assistant",
              content: `Привет! Начинаем тренировку на позицию «${position.trim()}». Я буду задавать вопросы по одному и в конце соберу обратную связь.`,
            },
            { role: "assistant", content: "Расскажите коротко о себе и опыте, который лучше всего подходит этой роли." },
          ],
          current_question: "Расскажите коротко о себе и опыте, который лучше всего подходит этой роли.",
          evaluation_log: [],
        });
        return;
      }

      if (!existingSession) {
        if (mode === "targeted_drill") return;
        const payload: SessionCreate = { ...details, mode };
        onReady(sessionSummary(await api.createSession(payload, mutationKey(payload))), null);
      } else {
        const id = existingSession.session_id;
        const job = await api.startInterview(id, mutationKey({ id }));
        onReady({ ...existingSession, status: "in_progress" }, {
          status: "in_progress",
          current_question: null,
          messages: [],
          evaluation_log: [],
          final_feedback: null,
          progress: { percent: 0, stages: [] },
          turn_job: job,
        });
      }
    } catch (err) {
      onError(err);
    } finally {
      onLoading(false);
    }
  }

  return (
    <div className="setup-scroll">
      <div className="setup-container">
        <div className="setup-intro">
          <span className="setup-icon"><Icon name="spark" /></span>
          <h1>{existingSession ? "Параметры сессии" : "К какой роли готовимся?"}</h1>
        </div>

        <form className="setup-form" onSubmit={begin}>
          <section className="setup-section">
            <div className="setup-section-head">
              <span>01</span>
              <div>
                <h2>Целевая позиция</h2>
                <p>Используем её для сложности и тем вопросов.</p>
              </div>
            </div>
            <div className="field-grid">
              <label className="field field--wide">
                <span>Позиция</span>
                <input
                  value={position}
                  onChange={(event) => setPosition(event.target.value)}
                  placeholder="Например, Product Designer"
                  required
                  maxLength={160}
                  disabled={Boolean(existingSession)}
                />
              </label>
              <label className="field field--wide">
                <span>Название сессии <em>необязательно</em></span>
                <input
                  value={title}
                  onChange={(event) => setTitle(event.target.value)}
                  placeholder="Собеседование в компанию"
                  maxLength={120}
                  disabled={Boolean(existingSession)}
                />
              </label>
            </div>
          </section>

          <section className="setup-section">
            <div className="setup-section-head">
              <span>02</span>
              <div>
                <h2>Уровень опыта</h2>
                <p>Влияет на глубину и ожидаемую самостоятельность.</p>
              </div>
            </div>
            <div className="segmented" role="radiogroup" aria-label="Уровень опыта">
              {(Object.keys(experienceLabels) as ExperienceLevel[]).map((value) => (
                <button
                  className={level === value ? "is-selected" : ""}
                  type="button"
                  role="radio"
                  aria-checked={level === value}
                  onClick={() => setLevel(value)}
                  disabled={Boolean(existingSession)}
                  key={value}
                >
                  {experienceLabels[value]}
                </button>
              ))}
            </div>
          </section>

          <section className="setup-section">
            <div className="setup-section-head">
              <span>03</span>
              <h2>Настройки интервью</h2>
            </div>
            <div className="field-grid">
              <label className="field">
                <span>Режим</span>
                <select
                  value={mode}
                  onChange={(event) => setMode(event.target.value as SessionCreate["mode"])}
                  disabled={Boolean(existingSession)}
                >
                  <option value="standard">Стандартное интервью</option>
                  <option value="portfolio_defense">Защита проекта</option>
                  {mode === "targeted_drill" && <option value="targeted_drill">Прицельная тренировка</option>}
                </select>
              </label>
              <label className="field">
                <span>Время на ответ, сек.</span>
                <input
                  type="number" min={30} max={600} step={1} required
                  value={seconds}
                  onChange={(event) => setSeconds(event.target.value)}
                  disabled={Boolean(existingSession)}
                />
              </label>
            </div>
          </section>

          {(demoMode || (existingSession && canStart)) && <section className="setup-section">
            <div className="setup-section-head">
              <span>04</span>
              <div>
                <h2>Резюме</h2>
                <p>Необязательно, но с ним вопросы будут персональнее.</p>
              </div>
            </div>
            <input
              ref={fileInput}
              className="visually-hidden"
              type="file"
              aria-label="PDF-резюме"
              tabIndex={-1}
              accept="application/pdf,.pdf"
              onChange={(event) => {
                const selected = event.target.files?.[0];
                if (!selected) return;
                setFile(selected);
                resumeKey.current = crypto.randomUUID();
                event.target.value = "";
              }}
            />
            <button className={`dropzone ${file ? "has-file" : ""}`} type="button" disabled={loading} onClick={() => fileInput.current?.click()}>
              <span className="dropzone-icon"><Icon name={file ? "check" : "upload"} /></span>
              <span>
                <strong>{file ? file.name : "Добавить PDF-резюме"}</strong>
                <small>{file ? `${(file.size / 1_000_000).toFixed(1)} МБ` : "PDF до 5 МБ"}</small>
              </span>
              <span className="dropzone-action">{file ? "Заменить" : "Выбрать файл"}</span>
            </button>
            {!demoMode && file && (
              <button className="button button--secondary" type="button" disabled={loading} onClick={() => void uploadResume()}>
                Загрузить PDF
              </button>
            )}
          </section>}

          {portfolioMode && canStart && <section className="setup-section portfolio-fields">
            <div className="setup-section-head"><h2>Проекты GitHub</h2></div>
            <div className="field-grid">
              <label className="field">
                <span>Ссылки на публичные репозитории</span>
                <textarea value={repositories} rows={3} maxLength={600} placeholder="https://github.com/owner/project"
                  aria-describedby="portfolio-hint" aria-invalid={invalidRepositories}
                  onChange={(event) => setRepositories(event.target.value)} />
              </label>
              <p className="muted" id="portfolio-hint">{invalidRepositories
                ? "Укажите от 1 до 3 разных ссылок вида https://github.com/owner/project."
                : "От одной до трёх ссылок, по одной на строку."}</p>
              <label className="portfolio-consent">
                <input type="checkbox" checked={portfolioConsent} onChange={(event) => setPortfolioConsent(event.target.checked)} />
                Разрешаю прочитать публичные README для подготовки интервью.
              </label>
              <button type="button" className="button button--secondary" onClick={() => void addPortfolio()}
                disabled={loading || isPending(portfolioJob?.status) || !validRepositories || !portfolioConsent}>
                Проверить репозитории
              </button>
              {existingSession.portfolio && <ul className="portfolio-results" aria-live="polite">
                {existingSession.portfolio.sources.map((source) => <li key={source.repository_url}>
                  {source.repository_url.replace("https://github.com/", "")} · {source.reason ? portfolioReasons[source.reason] : "Готово"}
                </li>)}
              </ul>}
            </div>
          </section>}

          {!demoMode && existingSession && <ContextStatus session={existingSession} />}
          <div className="setup-actions">
            {waitForPortfolio && !preparingContext && <p>Для старта нужен готовый проект GitHub.</p>}
            {canStart && <button className="button button--primary" type="submit" disabled={loading || !position.trim() || preparingContext || waitForPortfolio}>
              {loading ? <><span className="spinner" /> Подождите…</> : <>
                {demoMode || existingSession ? "Начать интервью" : "Создать сессию"} <Icon name="arrow" />
              </>}
            </button>}
          </div>
        </form>
      </div>
    </div>
  );
}

function InterviewView({
  session,
  interview,
  loading,
  demoMode,
  onInterviewChange,
  onLoading,
  onError,
  preferences,
}: {
  session: InterviewSession;
  interview: InterviewResponse;
  loading: boolean;
  demoMode: boolean;
  onInterviewChange: (value: InterviewResponse) => void;
  onLoading: (value: boolean) => void;
  onError: (error?: unknown) => void;
  preferences: Preferences;
}) {
  const [answer, setAnswer] = useState("");
  const [sending, setSending] = useState(false);
  const [savingReport, setSavingReport] = useState(false);
  const [now, setNow] = useState(Date.now);
  const [speechCursor, setSpeechCursor] = useState<number | null>(null);
  const [startingSpeech, setStartingSpeech] = useState(false);
  const audioContext = useRef<AudioContext | null>(null);
  const playbackGain = useRef<GainNode | null>(null);
  const outputId = supportsOutputSelection() ? preferences.outputDeviceId : "";
  const advanceSpeech = useCallback((index: number) => setSpeechCursor(index + 1), []);
  useEffect(() => () => {
    if (audioContext.current) void audioContext.current.close();
  }, []);
  useEffect(() => {
    if (playbackGain.current) playbackGain.current.gain.value = preferences.volume;
  }, [preferences.volume]);
  useEffect(() => {
    if (audioContext.current) void setAudioOutput(audioContext.current, outputId).catch(() => {
      setSpeechCursor(null);
      onError(new ApiError("Устройство вывода недоступно. Проверьте настройки звука.", 0));
    });
  }, [outputId]);
  const canSpeak = interview.tts_enabled && !demoMode;
  const canRecord = interview.stt_enabled && !demoMode;
  const retrievedTranscript = useRef<string | null>(null);
  const recording = useAnswerRecorder(
    async (audio, signal) => {
      const transcript = await api.transcribeAnswer(session.session_id, interview.question?.question_id, audio, signal);
      if (!signal.aborted) retrievedTranscript.current = transcript.transcription_id;
      return transcript.text;
    },
    text => setAnswer(previous => previous.trim() ? previous.trimEnd() + " " + text : text),
    error => onError(error instanceof ApiError ? error : new ApiError(error instanceof Error ? error.message : messageFor(error), 0)),
    preferences,
    interview.question?.question_id,
    interview.question?.deadline_at,
  );
  const recordingBusy = recording.state !== "idle";
  const speechIndex = speechCursor === null ? -1 : interview.messages.findIndex(
    (message, index) => index >= speechCursor && Boolean(message.audioKey),
  );

  function toggleSpeech() {
    if (startingSpeech) return;
    if (speechCursor !== null) {
      setSpeechCursor(null);
      return;
    }
    const lastAssistant = interview.messages.map(message => Boolean(message.audioKey)).lastIndexOf(true);
    if (window.AudioContext) {
      setStartingSpeech(true);
      const context = audioContext.current ??= new AudioContext();
      if (!playbackGain.current) {
        playbackGain.current = context.createGain();
        playbackGain.current.connect(context.destination);
      }
      playbackGain.current.gain.value = preferences.volume;
      void context.resume().catch(() => undefined);
      void setAudioOutput(context, outputId).then(() => {
        if (context.state !== "closed") setSpeechCursor(Math.max(0, lastAssistant));
      }).catch(() => {
        onError(new ApiError("Устройство вывода недоступно. Проверьте настройки звука.", 0));
      }).finally(() => setStartingSpeech(false));
    } else {
      setSpeechCursor(Math.max(0, lastAssistant));
    }
  }
  const endRef = useRef<HTMLDivElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const scoreCount = interview.evaluation_log.length;
  const mutationKey = useMutationKey();
  const cancelKey = useMutationKey();
  const completed = interview.status === "completed";
  const active = interview.status === "in_progress";
  const question = interview.question;
  const deadline = question ? Date.parse(question.deadline_at) : null;
  const remaining = deadline === null ? null : Math.max(0, Math.ceil((deadline - now) / 1000));
  const showComposer = active && Boolean(interview.current_question) && (demoMode || Boolean(question));
  const canAnswer = showComposer && remaining !== 0 && !sending && !loading;
  const progress = interview.progress ?? demoProgress(interview);
  const barWidth = completed ? 100 : Math.max(progress.percent, 4);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [interview.messages.length, sending]);

  useEffect(() => {
    if (deadline === null) return;
    setNow(Date.now());
    const timer = window.setInterval(() => {
      const current = Date.now();
      setNow(current);
      if (current >= deadline) window.clearInterval(timer);
    }, 250);
    return () => window.clearInterval(timer);
  }, [deadline]);

  useEffect(() => {
    setAnswer("");
    if (textarea.current) textarea.current.style.height = "auto";
  }, [question?.question_id]);

  useEffect(() => {
    const job = interview.transcription_job;
    if (!question || !job || job.status !== "succeeded" || job.question_id !== question.question_id
      || recordingBusy || retrievedTranscript.current === job.job_id) return;
    const controller = new AbortController();
    void api.getTranscription(session.session_id, job.job_id, controller.signal).then(result => {
      if (!controller.signal.aborted && result.question_id === question.question_id) {
        retrievedTranscript.current = job.job_id;
        setAnswer(previous => previous.trim() ? previous : result.text);
      }
    }).catch(error => { if (!controller.signal.aborted) onError(error); });
    return () => controller.abort();
  }, [interview.transcription_job?.job_id, interview.transcription_job?.status, question?.question_id, recordingBusy, session.session_id]);

  async function recover(error: unknown) {
    onError(error);
    if (error instanceof ApiError && (error.status === 409 || error.status === 0)) {
      try {
        onInterviewChange(interviewView(await api.getInterview(session.session_id)));
      } catch (readError) {
        onError(readError);
      }
    }
  }

  async function submitAnswer() {
    const value = answer.trim();
    if (!value || !canAnswer || recordingBusy || (deadline !== null && Date.now() >= deadline)) return;
    setSending(true);
    onLoading(true);
    onError();
    const optimistic: ChatMessage[] = [...interview.messages, { role: "user", content: value }];
    try {
      if (demoMode) {
        setAnswer("");
        if (textarea.current) textarea.current.style.height = "auto";
        onInterviewChange({ ...interview, messages: optimistic });
        await new Promise((resolve) => window.setTimeout(resolve, 850));
        const nextIndex = scoreCount;
        const nextQuestion = demoFollowups[nextIndex] ?? null;
        if (nextQuestion) {
          onInterviewChange({
            ...interview,
            messages: [...optimistic, { role: "assistant", content: nextQuestion }],
            current_question: nextQuestion,
            evaluation_log: [
              ...interview.evaluation_log,
              { skill: `tech.case_${nextIndex + 1}`, score: 7 + (nextIndex % 2), reason: "Ответ структурирован и опирается на данные." },
            ],
          });
        } else {
          onInterviewChange({
            ...interview,
            messages: optimistic,
            current_question: null,
            status: "completed",
            evaluation_log: [...interview.evaluation_log, { skill: "manager.collaboration", score: 8, reason: "Зрелый подход к коммуникации." }],
            final_feedback: {
              skill_averages: { "product thinking": 8.2, communication: 8, analytics: 7.4 },
              weaknesses: ["Чётче формулировать критерии принятия решения", "Раньше обозначать риски эксперимента"],
            },
          });
        }
      } else if (question) {
        const payload = { question_id: question.question_id, answer: value };
        const job = await api.answerInterview(session.session_id, payload, mutationKey(payload));
        onInterviewChange({ ...interview, messages: optimistic, current_question: null, question: null, turn_job: job });
      }
    } catch (err) {
      await recover(err);
    } finally {
      setSending(false);
      onLoading(false);
    }
  }

  async function cancel() {
    if (loading || !active || !window.confirm("Отменить интервью? Продолжить эту сессию будет нельзя.")) return;
    const id = session.session_id;
    onLoading(true);
    onError();
    try {
      onInterviewChange(interviewView(await api.cancelInterview(id, cancelKey({ id }))));
    } catch (error) {
      await recover(error);
    } finally {
      onLoading(false);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submitAnswer();
    }
  }

  async function saveReport() {
    setSavingReport(true);
    onError();
    try {
      await downloadInterviewReport(session, interview);
    } catch {
      onError(new ApiError("Не удалось сохранить PDF-отчёт. Попробуйте ещё раз.", 0));
    } finally {
      setSavingReport(false);
    }
  }

  return (
    <div className="interview-layout">
      <div className="progress-strip">
        <div className="progress-meta">
          <span>ПРОГРЕСС</span>
          <strong>{completed ? 100 : progress.percent}%</strong>
        </div>
        <div className="progress-track"><span style={{ width: `${barWidth}%` }} /></div>
        <div className="stage-list" aria-label="Этапы интервью">
          {progress.stages.map((stage) => (
            <span key={stage.agent} className={`is-${stage.status}`} aria-current={stage.status === "current" ? "step" : undefined}>
              {stage.status === "done" && <Icon name="check" />}
              {stageLabels[stage.agent]}
              {stage.status === "current" && stage.topics_total > 1 && (
                <em title="Текущая тема этапа">{Math.min(stage.topics_done + 1, stage.topics_total)}/{stage.topics_total}</em>
              )}
            </span>
          ))}
          <span className={completed ? "is-done" : "is-upcoming"}>
            {completed && <Icon name="check" />}
            Итоги
          </span>
        </div>
        {canSpeak && (
          <button type="button" className="button button--ghost" disabled={startingSpeech || (recordingBusy && speechCursor === null)} onClick={toggleSpeech}>
            {speechCursor === null ? "Включить голос интервьюера" : "Выключить голос интервьюера"}
          </button>
        )}
      </div>

      <div className="conversation" aria-live="polite">
        <div className="conversation-inner">
          <div className="session-kicker">
            <span>{experienceLabels[session.level]}</span>
            <span>{session.target_position}</span>
            {demoMode && session.has_resume && <span><Icon name="file" /> резюме учтено</span>}
          </div>

          {interview.messages.map((message, index) => (
            <Message
              key={message.answerId ?? message.audioKey ?? `${index}-${message.content.slice(0, 12)}`}
              message={message}
              preferences={preferences}
              isLatest={Boolean(interview.current_question) && index === interview.messages.length - 1}
              loadAudio={canSpeak && message.audioKey && speechCursor === null
                ? (signal) => api.interviewAudio(session.session_id, message.audioKey!, signal)
                : undefined}
              speech={canSpeak && index === speechIndex ? (
                <AutomaticSpeech
                  sessionId={session.session_id}
                  audioKey={message.audioKey!}
                  index={index}
                  context={audioContext.current}
                  destination={playbackGain.current}
                  preferences={preferences}
                  onNext={advanceSpeech}
                />
              ) : undefined}
            />
          ))}

          {demoMode && sending && (
            <div className="message message--assistant">
              <div className="assistant-mark">g</div>
              <div className="thinking"><i /><i /><i /><span>анализирую ответ</span></div>
            </div>
          )}

          {completed && demoMode && interview.final_feedback && (
            <FeedbackCard interview={interview} />
          )}
          {completed && !demoMode && (
            <ReportCard key={`${interview.report_status}:${interview.report_job_id}`} session={session} sessionId={session.session_id}
              interview={interview} />
          )}
          <div ref={endRef} />
        </div>
      </div>

      {showComposer ? (
        <div className="composer-wrap">
          <div className="composer">
            <textarea
              ref={textarea}
              value={answer}
              onChange={(event) => {
                setAnswer(event.target.value);
                event.target.style.height = "auto";
                event.target.style.height = `${Math.min(event.target.scrollHeight, 180)}px`;
              }}
              onKeyDown={onKeyDown}
              placeholder="Ответьте своими словами…"
              rows={1}
              maxLength={10000}
              readOnly={!canAnswer || recordingBusy}
              aria-label="Ответ на вопрос"
            />
            <div className="composer-foot">
              <span><kbd>Enter</kbd> отправить · <kbd>Shift ↵</kbd> новая строка</span>
              <span className="char-count">{answer.length > 0 ? answer.length : ""}</span>
              {canRecord && (
                <button
                  type="button"
                  className="button button--ghost"
                  disabled={recording.state !== "recording" && (!canAnswer || recordingBusy || speechIndex >= 0)}
                  onClick={() => recording.state === "recording" ? recording.stop() : void recording.start()}
                >
                  {recording.state === "recording" ? "Завершить запись"
                    : recording.state === "transcribing" ? "Распознаю…"
                    : recording.state === "requesting" ? "Подключаю микрофон…" : "Записать ответ"}
                </button>
              )}
              <button
                className="send-button"
                aria-label="Отправить ответ"
                disabled={!answer.trim() || !canAnswer || recordingBusy}
                onClick={() => void submitAnswer()}
              >
                <Icon name="arrow" />
              </button>
            </div>
          </div>
          <p className="composer-note">Grillo может ошибаться. Отвечайте так, как говорили бы живому интервьюеру.</p>
        </div>
      ) : !active ? (
        <div className="completion-bar">
          <span>{completed ? "Интервью завершено" : interview.status === "cancelled" ? "Интервью отменено" : "Интервью остановлено"}</span>
          {completed && demoMode && <button className="button button--secondary" disabled={savingReport || !interview.final_feedback} onClick={() => void saveReport()}>
            {savingReport ? "Создаю PDF…" : "Сохранить результат"}
          </button>}
        </div>
      ) : null}
      {!demoMode && (
        <div className="interview-controls">
          <div>
            <ContextStatus session={session} />
            {interview.turn_job && <JobState key={interview.turn_job.job_id} label="Ход интервью"
              status={interview.turn_job.status} jobId={interview.turn_job.job_id} />}
            {interview.transcription_job && <JobState key={interview.transcription_job.job_id} label="Расшифровка"
              status={interview.transcription_job.status} jobId={interview.transcription_job.job_id} />}
            {question && remaining !== null && (remaining > 0
              ? <time className="answer-timer" role="timer" dateTime={question.deadline_at}
                  title={new Date(question.deadline_at).toLocaleString("ru-RU")}>
                  На ответ {Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, "0")}
                </time>
              : <p className="job-status" role="status">Время истекло. Ждём следующий вопрос.</p>)}
          </div>
          {active && <button className="button button--ghost" disabled={loading} onClick={() => void cancel()}>
            Отменить интервью
          </button>}
        </div>
      )}
    </div>
  );
}

function Message({ message, isLatest, loadAudio, speech, preferences }: {
  message: ChatMessage;
  isLatest: boolean;
  speech?: ReactNode;
  loadAudio?: (signal: AbortSignal) => Promise<Blob>;
  preferences: Preferences;
}) {
  if (message.role === "user") {
    return (
      <article className="message message--user" id={message.answerId ? `answer-${message.answerId}` : undefined}
        tabIndex={message.answerId ? -1 : undefined}>
        <div className="user-bubble">{message.content}</div>
      </article>
    );
  }
  return (
    <article className="message message--assistant">
      <div className="assistant-mark">g</div>
      <div className="assistant-content">
        {isLatest && <p className="message-label">СЛЕДУЮЩИЙ ВОПРОС</p>}
        <p>{message.content}</p>
        {loadAudio && <MessageAudio loadAudio={loadAudio} preferences={preferences} />}
        {speech}
      </div>
    </article>
  );
}

function AutomaticSpeech({ sessionId, audioKey, index, context, onNext, destination, preferences }: {
  sessionId: string;
  audioKey: string;
  index: number;
  context: AudioContext | null;
  onNext: (index: number) => void;
  destination: GainNode | null;
  preferences: Preferences;
}) {
  const [url, setUrl] = useState("");
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let objectUrl = "";

    async function play() {
      if (context?.state === "suspended") {
        await Promise.race([
          context.resume().catch(() => undefined),
          new Promise<void>((resolve) => window.setTimeout(resolve, 300)),
        ]);
      }
      if (signal.aborted) return;
      if (context?.state === "running") {
        const response = await api.interviewAudioStream(sessionId, audioKey, signal);
        if (response.body && response.headers.get("content-type") === "application/octet-stream") {
          await playPcmStream(response.body, context, signal, () => setPlaying(true), destination ?? context.destination);
          if (!signal.aborted) onNext(index);
          return;
        }
        const blob = await response.blob();
        if (!signal.aborted) {
          objectUrl = URL.createObjectURL(blob);
          setUrl(objectUrl);
        }
        return;
      }

      const blob = await api.interviewAudio(sessionId, audioKey, signal);
      if (!signal.aborted) {
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      }
    }

    void play().catch((caught) => {
      if (!signal.aborted) setError(messageFor(caught));
    });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [sessionId, audioKey, index, context, destination, onNext]);

  return (
    <div>
      {url && !error ? (
        <RoutedAudio
          className="interview-audio"
          controls
          preferences={preferences}
          src={url}
          aria-label="Реплика интервьюера"
          onEnded={() => onNext(index)}
          onError={() => setError("Не удалось воспроизвести реплику")}
        />
      ) : <p role="status">{error || (playing ? "Интервьюер говорит…" : "Готовлю аудио…")}</p>}
      <button type="button" className="button button--ghost" onClick={() => onNext(index)}>
        Пропустить озвучку
      </button>
    </div>
  );
}

function MessageAudio({ loadAudio, preferences }: { loadAudio: (signal: AbortSignal) => Promise<Blob>; preferences: Preferences }) {
  const [url, setUrl] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);

  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => () => {
    if (url) URL.revokeObjectURL(url);
  }, [url]);

  async function listen() {
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);
    setError("");
    try {
      const blob = await loadAudio(controller.signal);
      if (!controller.signal.aborted) setUrl(URL.createObjectURL(blob));
    } catch (caught) {
      if (!controller.signal.aborted) setError(messageFor(caught));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  return (
    <div>
      {url
        ? <RoutedAudio className="interview-audio" controls preferences={preferences} src={url} aria-label="Реплика интервьюера" />
        : <button type="button" className="button button--ghost" disabled={loading} onClick={() => void listen()}>
            {loading ? "Готовлю аудио…" : "Озвучить"}
          </button>}
      {error && <p role="status">{error}</p>}
    </div>
  );
}

function GrowthList({ label, items }: { label: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div className="growth-list">
      <p className="section-label">{label}</p>
      {items.map((item, index) => (
        <div key={`${index}-${item.slice(0, 16)}`}><span>0{index + 1}</span><p>{item}</p></div>
      ))}
    </div>
  );
}

function scoreLabel(score: number | null) {
  return score === null ? "Недостаточно данных" : `${score.toLocaleString("ru-RU")} / 10`;
}

function Citations({ evidence, answers }: { evidence: Quote[]; answers: ChatMessage[] }) {
  const quotes = evidence.filter(({ answer_message_id, quote }) =>
    answers.some((answer) => answer.answerId === answer_message_id && answer.content.includes(quote)),
  );
  if (!quotes.length) return null;
  return (
    <div className="report-citations">
      {quotes.map(({ answer_message_id, quote }, index) => (
        <button key={`${answer_message_id}-${index}`} type="button" title="Перейти к ответу"
          onClick={() => document.getElementById(`answer-${answer_message_id}`)?.focus()}>
          «{quote}» <span aria-hidden="true">↗</span>
        </button>
      ))}
    </div>
  );
}

function ReportCard({ sessionId, session, interview }: { sessionId: string; session: InterviewSession; interview: InterviewResponse }) {
  const { report_status: status, report_job_id: jobId, messages: answers } = interview;
  const [report, setReport] = useState<Report | null>(null);
  const [savingReport, setSavingReport] = useState(false);
  const [error, setError] = useState("");
  const [loadVersion, setLoadVersion] = useState(0);

  useEffect(() => {
    if (status !== "ready") return;
    let active = true;
    let timer: number;
    async function load() {
      try {
        const result = await api.getReport(sessionId);
        if (!active) return;
        if (result.session_id !== sessionId) throw new Error("Wrong report session");
        if ("job_id" in result) timer = window.setTimeout(load, 1000);
        else setReport(result);
      } catch (error) {
        if (active) setError(`Не удалось загрузить отчёт. ${messageFor(error)}`);
      }
    }
    void load();
    return () => { active = false; window.clearTimeout(timer); };
  }, [sessionId, status, loadVersion]);

  return (
    <section className="feedback-card" aria-label="Разбор интервью">
      <div className="feedback-head">
        <div>
          <h2>Разбор интервью</h2>
          {report && <p>{report.summary}</p>}
          {(status === "pending" || status === "failed") && <JobState label="Отчёт" status={status} jobId={jobId} />}
          {(!status || status === "not_requested") && <p>Отчёт недоступен.</p>}
          {status === "ready" && !report && !error && <p role="status">Загружаем отчёт…</p>}
          {error && <>
            <p role="alert">{error}</p>
            <button type="button" className="button button--secondary" onClick={() => {
              setError("");
              setLoadVersion((version) => version + 1);
            }}>Загрузить отчёт</button>
          </>}
        </div>
        {report && <div className="report-overall"><span>Общий балл</span><strong>{scoreLabel(report.overall_score)}</strong></div>}
      </div>
      {report && <>
        <div className="report-axes">
          {report.axes.map((axis) => (
            <div className="report-axis" key={axis.axis}>
              <h3>{reportAxisLabels[axis.axis]}</h3>
              <strong>{scoreLabel(axis.score)}</strong>
              <p>{axis.rationale}</p>
              <Citations evidence={axis.evidence} answers={answers} />
            </div>
          ))}
        </div>
        <GrowthList label="ОЦЕНКИ ПО НАВЫКАМ" items={report.skill_scores.map(({ skill, score }) => `${skill} · ${scoreLabel(score)}`)} />
        <GrowthList label="СИЛЬНЫЕ СТОРОНЫ" items={report.strengths} />
        <GrowthList label="ТОЧКИ РОСТА" items={report.weaknesses} />
        <GrowthList label="РЕКОМЕНДАЦИИ" items={report.next_steps} />
        <button className="button button--secondary report-download" disabled={savingReport} onClick={async () => {
          setSavingReport(true);
          try { await downloadInterviewReport(session, interview, report); }
          catch { setError("Не удалось сохранить PDF-отчёт. Попробуйте ещё раз."); }
          finally { setSavingReport(false); }
        }}>{savingReport ? "Создаю PDF…" : "Сохранить результат"}</button>
        <AnalystChat sessionId={sessionId} answers={answers} />
      </>}
    </section>
  );
}

function AnalystChat({ sessionId, answers }: { sessionId: string; answers: ChatMessage[] }) {
  const [history, setHistory] = useState<History | null>(null);
  const [question, setQuestion] = useState("");
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const [loadVersion, setLoadVersion] = useState(0);
  const attempt = useRef<{ question: string; key: string } | null>(null);

  useEffect(() => {
    let active = true;
    api.getAnalystHistory(sessionId).then((result) => {
      if (active) setHistory(result);
    }).catch((error: unknown) => {
      if (active) setError(`Не удалось загрузить историю. ${messageFor(error)}`);
    });
    return () => { active = false; };
  }, [sessionId, loadVersion]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = question.trim();
    if (!value || sending || !history) return;
    if (attempt.current?.question !== value) attempt.current = { question: value, key: crypto.randomUUID() };
    setSending(true);
    setError("");
    try {
      await api.askAnalyst(sessionId, { question: value }, attempt.current.key);
      setHistory(await api.getAnalystHistory(sessionId));
      attempt.current = null;
      setQuestion("");
    } catch (error) {
      setError(messageFor(error));
    } finally {
      setSending(false);
    }
  }

  return (
    <section className="analyst-chat" aria-label="Чат с аналитиком">
      <h3>Чат с аналитиком</h3>
      {history?.messages.map((message) => (
        <div key={message.message_id} className={`analyst-chat-message analyst-chat-message--${message.role}`}>
          <span>{message.role === "assistant" ? "Аналитик" : "Вы"}</span>
          <p>{message.content}</p>
          <Citations evidence={message.evidence} answers={answers} />
        </div>
      ))}
      {error && <p className="analyst-chat-error" role="alert">{error}</p>}
      {!history ? (
        error ? <button type="button" className="button button--secondary" onClick={() => {
          setError("");
          setLoadVersion((version) => version + 1);
        }}>Загрузить историю</button> : <p role="status">Загружаем историю…</p>
      ) : (
        <form className="analyst-chat-form" onSubmit={submit}>
          <input value={question} onChange={(event) => setQuestion(event.target.value)} readOnly={sending}
            maxLength={2000} placeholder="Задайте вопрос по отчёту…" aria-label="Вопрос аналитику" />
          <button type="submit" className="send-button" aria-label="Отправить вопрос" disabled={!question.trim() || sending}>
            <Icon name="arrow" />
          </button>
        </form>
      )}
      {sending && <p role="status">Аналитик готовит ответ…</p>}
    </section>
  );
}

function FeedbackCard({ interview }: { interview: InterviewResponse }) {
  const analyst = interview.final_feedback?.analyst;
  const scores = Object.entries(interview.final_feedback?.skill_averages ?? {});
  const computed = scores.length ? scores.reduce((sum, [, value]) => sum + value, 0) / scores.length : 0;
  const average = analyst?.stats.overall_score ?? computed;
  const weaknesses = analyst?.feedback.weaknesses ?? interview.final_feedback?.weaknesses ?? [];
  return (
    <section className="feedback-card">
      <div className="feedback-head">
        <div>
          <p className="eyebrow">
            ИТОГИ ИНТЕРВЬЮ{analyst?.stats.overall_band_label ? ` · ${analyst.stats.overall_band_label.toUpperCase()}` : ""}
          </p>
          <h2>{analyst ? "Разбор аналитика" : "Оценки по темам"}</h2>
          {analyst && <p>{analyst.feedback.summary}</p>}
        </div>
        <div className="total-score"><strong>{average.toFixed(1)}</strong><span>/ 10</span></div>
      </div>
      <div className="score-grid">
        {scores.map(([skill, score]) => (
          <div className="score-row" key={skill}>
            <div><span>{skill.replaceAll("_", " ")}</span><strong>{score.toFixed(1)}</strong></div>
            <div className="score-track"><span style={{ width: `${score * 10}%` }} /></div>
          </div>
        ))}
      </div>
      {analyst && <GrowthList label="СИЛЬНЫЕ СТОРОНЫ" items={analyst.feedback.strengths} />}
      <GrowthList label="ТОЧКИ РОСТА" items={weaknesses} />
      {analyst && <GrowthList label="РЕКОМЕНДАЦИИ" items={analyst.feedback.recommendations} />}
    </section>
  );
}

export default App;
