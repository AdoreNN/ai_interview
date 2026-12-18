import { FormEvent, KeyboardEvent, useEffect, useRef, useState } from "react";
import { api, ApiError, readTurn } from "./api";
import type { Interview, Session, SessionCreate, Token } from "./api-v2.generated";
import { Icon } from "./Icons";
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
    title: session.title,
    target_position: session.target_position,
    level: session.level,
    mode: session.mode,
    answer_limit_seconds: session.answer_limit_seconds,
    status: session.status,
    has_resume: Boolean(session.resume),
    portfolio_ready: session.portfolio?.sources.some((source) => source.status === "ready" && source.evidence_ids.length > 0),
  };
}

function interviewView(state: Interview): InterviewResponse {
  const messages: ChatMessage[] = [];
  const evaluationLog: InterviewResponse["evaluation_log"] = [];
  for (const turn of state.turns) {
    messages.push({ role: "assistant", content: turn.question.prompt });
    if (turn.answer !== null) messages.push({ role: "user", content: turn.answer });
    if (turn.response_kind === "timeout") messages.push({ role: "assistant", content: "Время ответа истекло." });
    if (turn.reaction) messages.push({ role: "assistant", content: turn.reaction });
    if (turn.score !== null) {
      evaluationLog.push({ skill: `${turn.question.stage}.${turn.question.topic}`, score: turn.score, reason: turn.reason });
    }
  }
  if (state.question) messages.push({ role: "assistant", content: state.question.prompt });
  const skillScores = new Map<string, number[]>();
  for (const { skill, score } of evaluationLog) {
    skillScores.set(skill, [...(skillScores.get(skill) ?? []), score]);
  }
  return {
    status: state.status,
    current_question: state.question?.prompt ?? null,
    question_id: state.question?.question_id,
    messages,
    evaluation_log: evaluationLog,
    progress: {
      percent: state.progress_percent,
      stages: state.stages.map((stage) => ({ ...stage, agent: stage.stage })),
    },
    final_feedback: state.status === "completed" && evaluationLog.length ? {
      skill_averages: Object.fromEntries([...skillScores].map(([skill, scores]) => [
        skill, scores.reduce((sum, score) => sum + score, 0) / scores.length,
      ])),
    } : null,
  };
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
    return <Workspace key="demo" demoMode email="" onExit={async () => setDemoMode(false)} onExpired={() => {}} />;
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
  demoMode, email, onExit, onExpired,
}: {
  demoMode: boolean;
  email: string;
  onExit: () => Promise<void>;
  onExpired: () => void;
}) {
  const [sessions, setSessions] = useState<InterviewSession[]>(demoMode ? demoSessions : []);
  const [selectedId, setSelectedId] = useState<string | null>(demoMode ? demoSessions[0].session_id : null);
  const [interview, setInterview] = useState<InterviewResponse | null>(demoMode ? initialDemoInterview : null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [cursor, setCursor] = useState<string | null>(null);
  const [error, setError] = useState("");
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    let active = !demoMode;
    if (active) {
      setLoading(true);
      api.listSessions().then((page) => {
        if (!active) return;
        setSessions(page.items.map(sessionSummary));
        setCursor(page.next_cursor);
      }).catch((error: unknown) => {
        if (active) showError(error);
      }).finally(() => {
        if (active) setLoading(false);
      });
    }
    return () => {
      active = false;
      mounted.current = false;
    };
  }, [demoMode]);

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
    setSelectedId(session.session_id);
    setSidebarOpen(false);
    setError("");
    setInterview(null);
    if (demoMode) {
      if (session.status !== "created") setInterview(initialDemoInterview);
      return;
    }
    setLoading(true);
    try {
      const fresh = await api.getSession(session.session_id);
      setSessions((items) => items.map((item) => item.session_id === fresh.session_id ? sessionSummary(fresh) : item));
      if (fresh.status !== "created") {
        const state = await api.getInterview(fresh.session_id);
        setInterview(interviewView(state));
        if (state.turn_job?.status === "queued" || state.turn_job?.status === "running") {
          setInterview(interviewView(await readTurn(fresh.session_id, state.turn_job.job_id)));
        }
      }
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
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

  const selectedSession = sessions.find((item) => item.session_id === selectedId) ?? null;

  return (
    <div className="app-shell">
      <Sidebar
        open={sidebarOpen}
        sessions={sessions}
        selectedId={selectedId}
        email={email}
        demoMode={demoMode}
        loading={loading}
        hasMore={Boolean(cursor)}
        onMore={() => void loadMore()}
        onClose={() => setSidebarOpen(false)}
        onNew={() => {
          setSelectedId(null);
          setInterview(null);
          setSidebarOpen(false);
        }}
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
          onMenu={() => setSidebarOpen(true)}
        />

        {selectedSession && interview ? (
          <InterviewView
            key={selectedSession.session_id}
            session={selectedSession}
            interview={interview}
            loading={loading}
            demoMode={demoMode}
            onInterviewChange={(next) => {
              setInterview(next);
              setSessions((items) => items.map((item) => item.session_id === selectedId
                ? { ...item, status: next.status }
                : item));
            }}
            onLoading={setLoading}
            onError={showError}
          />
        ) : (
          <SetupView
            key={selectedId ?? "new"}
            existingSession={selectedSession}
            loading={loading}
            demoMode={demoMode}
            onLoading={setLoading}
            onError={showError}
            onReady={(session, nextInterview) => {
              setSessions((items) => [session, ...items.filter((item) => item.session_id !== session.session_id)]);
              setSelectedId(session.session_id);
              setInterview(nextInterview);
            }}
          />
        )}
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
  loading,
  hasMore,
  onClose,
  onNew,
  onSelect,
  onLogout,
  onMore,
}: {
  open: boolean;
  sessions: InterviewSession[];
  selectedId: string | null;
  email: string;
  demoMode: boolean;
  loading: boolean;
  hasMore: boolean;
  onClose: () => void;
  onNew: () => void;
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

        <button className="new-chat" onClick={onNew} disabled={loading}>
          <Icon name="plus" />
          <span>Новое интервью</span>
          <kbd>⌘ N</kbd>
        </button>

        <nav className="sidebar-nav" aria-label="Основная навигация">
          <button className="nav-row is-active">
            <Icon name="chat" />
            <span>Интервью</span>
          </button>
          <button className="nav-row">
            <Icon name="file" />
            <span>Мои резюме</span>
            <span className="soon">скоро</span>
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
          <button className="nav-row">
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
  onMenu,
}: {
  session: InterviewSession | null;
  interview: InterviewResponse | null;
  loading: boolean;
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
        <strong>{session?.title ?? "Новое интервью"}</strong>
        <span>{loading ? "Обновляем…" : stage}</span>
      </div>
      {(interview?.status === "completed" || interview?.status === "in_progress") && (
        <div className="stage-pill">
          <span className={interview.status === "completed" ? "pulse pulse--done" : "pulse"} />
          {interview.status === "completed" ? "Итоги готовы" : "Сессия активна"}
        </div>
      )}
    </header>
  );
}

function SetupView({
  existingSession,
  loading,
  demoMode,
  onLoading,
  onError,
  onReady,
}: {
  existingSession: InterviewSession | null;
  loading: boolean;
  demoMode: boolean;
  onLoading: (value: boolean) => void;
  onError: (error?: unknown) => void;
  onReady: (session: InterviewSession, interview: InterviewResponse | null) => void;
}) {
  const [position, setPosition] = useState(existingSession?.target_position ?? "");
  const [title, setTitle] = useState(existingSession?.title ?? "");
  const [level, setLevel] = useState<ExperienceLevel>(existingSession?.level ?? "middle");
  const [mode, setMode] = useState<Session["mode"]>(existingSession?.mode ?? "standard");
  const [seconds, setSeconds] = useState(String(existingSession?.answer_limit_seconds ?? 120));
  const [file, setFile] = useState<File | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const mutationKey = useMutationKey();
  const waitForPortfolio = !demoMode && existingSession?.mode === "portfolio_defense" && !existingSession.portfolio_ready;
  const canStart = !existingSession || existingSession.status === "created";

  async function begin(event: FormEvent) {
    event.preventDefault();
    if (loading || !position.trim() || waitForPortfolio || !canStart) return;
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
        onReady({ ...existingSession, status: "in_progress" }, null);
        const state = await readTurn(id, job.job_id);
        onReady({ ...existingSession, status: state.status }, interviewView(state));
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

          {demoMode && <section className="setup-section">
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
              accept="application/pdf,.pdf"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            />
            <button className={`dropzone ${file ? "has-file" : ""}`} type="button" onClick={() => fileInput.current?.click()}>
              <span className="dropzone-icon"><Icon name={file ? "check" : "upload"} /></span>
              <span>
                <strong>{file ? file.name : "Добавить PDF-резюме"}</strong>
                <small>{file ? `${(file.size / 1024 / 1024).toFixed(1)} МБ · готово к анализу` : "до 5 МБ · данные останутся внутри сессии"}</small>
              </span>
              <span className="dropzone-action">{file ? "Заменить" : "Выбрать файл"}</span>
            </button>
          </section>}

          <div className="setup-actions">
            {waitForPortfolio && <p>Для старта нужен готовый проект GitHub.</p>}
            {canStart && <button className="button button--primary" type="submit" disabled={loading || !position.trim() || waitForPortfolio}>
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
}: {
  session: InterviewSession;
  interview: InterviewResponse;
  loading: boolean;
  demoMode: boolean;
  onInterviewChange: (value: InterviewResponse) => void;
  onLoading: (value: boolean) => void;
  onError: (error?: unknown) => void;
}) {
  const [answer, setAnswer] = useState("");
  const [sending, setSending] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const scoreCount = interview.evaluation_log.length;
  const mutationKey = useMutationKey();
  const completed = interview.status === "completed";
  const active = interview.status === "in_progress";
  const canAnswer = active && Boolean(interview.current_question) && (demoMode || Boolean(interview.question_id));
  const progress = interview.progress ?? demoProgress(interview);
  const barWidth = completed ? 100 : Math.max(progress.percent, 4);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [interview.messages.length, sending]);

  async function submitAnswer() {
    const value = answer.trim();
    if (!value || sending || loading || !canAnswer) return;
    setAnswer("");
    if (textarea.current) textarea.current.style.height = "auto";
    setSending(true);
    onLoading(true);
    onError();
    const optimistic: ChatMessage[] = [...interview.messages, { role: "user", content: value }];
    onInterviewChange({ ...interview, messages: optimistic });
    let accepted = false;
    try {
      if (demoMode) {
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
      } else if (interview.question_id) {
        const payload = { question_id: interview.question_id, answer: value };
        const job = await api.answerInterview(session.session_id, payload, mutationKey(payload));
        accepted = true;
        onInterviewChange({ ...interview, messages: optimistic, current_question: null, question_id: undefined });
        onInterviewChange(interviewView(await readTurn(session.session_id, job.job_id)));
      }
    } catch (err) {
      if (!accepted) {
        onInterviewChange(interview);
        setAnswer(value);
      }
      onError(err);
    } finally {
      setSending(false);
      onLoading(false);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submitAnswer();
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
      </div>

      <div className="conversation" aria-live="polite">
        <div className="conversation-inner">
          <div className="session-kicker">
            <span>{experienceLabels[session.level]}</span>
            <span>{session.target_position}</span>
            {session.has_resume && <span><Icon name="file" /> резюме учтено</span>}
          </div>

          {interview.messages.map((message, index) => (
            <Message
              key={`${index}-${message.content.slice(0, 12)}`}
              message={message}
              isLatest={Boolean(interview.current_question) && index === interview.messages.length - 1}
            />
          ))}

          {sending && (
            <div className="message message--assistant">
              <div className="assistant-mark">g</div>
              <div className="thinking"><i /><i /><i /><span>анализирую ответ</span></div>
            </div>
          )}

          {interview.status === "completed" && interview.final_feedback && (
            <FeedbackCard interview={interview} />
          )}
          <div ref={endRef} />
        </div>
      </div>

      {canAnswer ? (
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
              disabled={sending || loading}
              aria-label="Ответ на вопрос"
            />
            <div className="composer-foot">
              <span><kbd>Enter</kbd> отправить · <kbd>Shift ↵</kbd> новая строка</span>
              <span className="char-count">{answer.length > 0 ? answer.length : ""}</span>
              <button
                className="send-button"
                aria-label="Отправить ответ"
                disabled={!answer.trim() || sending}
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
          {completed && <button className="button button--secondary" onClick={() => window.print()}>Сохранить результат</button>}
        </div>
      ) : null}
    </div>
  );
}

function Message({ message, isLatest }: { message: ChatMessage; isLatest: boolean }) {
  if (message.role === "user") {
    return (
      <article className="message message--user">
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
      </div>
    </article>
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
