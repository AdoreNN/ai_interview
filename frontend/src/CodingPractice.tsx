import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { codingTasks } from "./codingTasks";

type Result = { kind: "passed" | "unavailable" } | { kind: "failed"; error: string };
const maxCodeLength = 8000;

function checkPython(setup: string, code: string, checks: string, signal: AbortSignal): Promise<Result> {
  return new Promise((resolve) => {
    const frame = document.createElement("iframe");
    frame.hidden = true;
    frame.title = "Среда выполнения Python";
    frame.sandbox.add("allow-scripts");
    const channel = new MessageChannel();
    const finish = (result: Result) => {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", cancel);
      channel.port1.close();
      frame.remove();
      resolve(result);
    };
    const cancel = () => finish({ kind: "unavailable" });
    let timer = window.setTimeout(cancel, 90_000);
    signal.addEventListener("abort", cancel, { once: true });
    channel.port1.onmessage = ({ data }: MessageEvent<Result | { kind: "ready" }>) => {
      if (data.kind === "ready") {
        window.clearTimeout(timer);
        timer = window.setTimeout(() => finish({
          kind: "failed", error: "Решение выполнялось дольше 3 секунд.",
        }), 3000);
      } else {
        finish(data);
      }
    };
    // The sandbox has an opaque origin, and replies use the transferred port.
    frame.onload = () => frame.contentWindow?.postMessage({ setup, code, checks }, "*", [channel.port2]);
    frame.src = "/coding-runner.html";
    document.body.append(frame);
  });
}

export function CodingPractice({ demoMode }: { demoMode: boolean }) {
  const [selected, setSelected] = useState(0);
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [result, setResult] = useState<Result>();
  const [hint, setHint] = useState<{ text: string; fromModel: boolean }>();
  const [busy, setBusy] = useState<"check" | "hint">();
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  const task = codingTasks[selected];
  const code = drafts[selected] ?? task.starter;

  async function check() {
    const controller = new AbortController();
    pending.current = controller;
    setBusy("check");
    setResult(undefined);
    setHint(undefined);
    const checked = await checkPython(task.setup, code, task.checks, controller.signal);
    if (controller.signal.aborted) return;
    setResult(checked);
    setBusy(undefined);
  }

  async function askHint(error: string) {
    const controller = new AbortController();
    pending.current = controller;
    setBusy("hint");
    const response = demoMode ? null : await api.codingHint(task.description, code, error,
      AbortSignal.any([controller.signal, AbortSignal.timeout(25_000)])).catch(() => null);
    if (controller.signal.aborted) return;
    setHint({ text: response?.hint ?? task.hint, fromModel: Boolean(response?.hint) });
    setBusy(undefined);
  }

  return (
    <div className="setup-scroll">
      <div className="setup-container">
        <section className="setup-section coding-practice" aria-labelledby="coding-task-title">
          <div className="settings-field">
            <label htmlFor="coding-task">Задача</label>
            <select id="coding-task" value={selected} disabled={Boolean(busy)} onChange={(event) => {
              setSelected(Number(event.target.value));
              setResult(undefined);
              setHint(undefined);
            }}>
              {codingTasks.map((item, index) => <option key={item.title} value={index}>{item.title}</option>)}
            </select>
          </div>
          <h1 id="coding-task-title">{task.title}</h1>
          <p>{task.description}</p>
          {task.setup && <pre><code>{task.setup}</code></pre>}
          <label htmlFor="coding-solution">Решение на Python</label>
          <textarea id="coding-solution" rows={12} value={code} spellCheck={false} autoCapitalize="off"
            disabled={Boolean(busy)} maxLength={maxCodeLength} onChange={(event) => {
              setDrafts({ ...drafts, [selected]: event.target.value });
              setResult(undefined);
              setHint(undefined);
            }} />
          <details>
            <summary>Проверки assert</summary>
            <pre><code>{task.checks}</code></pre>
          </details>
          <div className="coding-actions">
            <button type="button" className="button button--primary" disabled={Boolean(busy) || !code.trim()}
              onClick={() => void check()}>{busy === "check" ? "Проверяем…" : "Проверить"}</button>
            {result?.kind === "failed" && !hint && <button type="button" className="button button--secondary"
              disabled={Boolean(busy)} onClick={() => void askHint(result.error)}>
              {busy === "hint" ? "Готовим подсказку…" : demoMode ? "Подсказка" : "Подсказка по коду"}
            </button>}
          </div>
          <div role="status">
            {result?.kind === "passed" && <p>Все проверки прошли.</p>}
            {result?.kind === "unavailable" && <p>Не удалось запустить Python. Проверьте соединение и попробуйте снова.</p>}
            {result?.kind === "failed" && <><p>Проверка не прошла.</p><pre>{result.error}</pre></>}
            {hint && <p><strong>{hint.fromModel ? "Совет GigaChat" : "Подсказка к задаче"}</strong><br />{hint.text}</p>}
          </div>
        </section>
      </div>
    </div>
  );
}
