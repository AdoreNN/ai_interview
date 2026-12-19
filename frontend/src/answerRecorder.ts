import { useEffect, useRef, useState } from "react";
import { microphoneConstraints, microphoneError } from "./preferences";
import type { Preferences } from "./preferences";

type State = "idle" | "requesting" | "recording" | "transcribing";

export function useAnswerRecorder(
  transcribe: (audio: Blob, signal: AbortSignal) => Promise<string>,
  onText: (text: string) => void,
  onError: (error: unknown) => void,
  preferences: Preferences,
  questionId?: string,
  deadline?: string,
) {
  const [state, setState] = useState<State>("idle");
  const recorder = useRef<MediaRecorder | null>(null);
  const pending = useRef<AbortController | null>(null);
  const timer = useRef<number | null>(null);
  const generation = useRef(0);

  useEffect(() => {
    setState("idle");
    return () => {
      generation.current += 1;
      pending.current?.abort();
      pending.current = null;
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = null;
      const current = recorder.current;
      recorder.current = null;
      if (current) {
        current.onstop = null;
        if (current.state !== "inactive") current.stop();
        current.stream.getTracks().forEach(track => track.stop());
      }
    };
  }, [questionId]);

  function stop() {
    if (recorder.current?.state === "recording") recorder.current.stop();
  }

  async function start() {
    if (state !== "idle") return;
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      onError(new Error("Браузер не поддерживает запись с микрофона"));
      return;
    }

    setState("requesting");
    const started = generation.current;
    const active = () => generation.current === started;
    let stream: MediaStream | undefined;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: microphoneConstraints(preferences) });
      if (!active()) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }

      const current = new MediaRecorder(stream);
      recorder.current = current;
      const chunks: Blob[] = [];
      let failed = false;

      current.ondataavailable = event => {
        if (event.data.size) chunks.push(event.data);
      };
      current.onerror = () => {
        failed = true;
        onError(new Error("Ошибка записи с микрофона"));
        stop();
      };
      current.onstop = async () => {
        if (timer.current !== null) window.clearTimeout(timer.current);
        timer.current = null;
        current.stream.getTracks().forEach(track => track.stop());
        recorder.current = null;
        if (!active()) return;
        if (failed || !chunks.length) {
          if (!failed) onError(new Error("Запись пуста"));
          setState("idle");
          return;
        }
        const controller = new AbortController();
        pending.current = controller;
        setState("transcribing");
        try {
          const text = await transcribe(new Blob(chunks, { type: current.mimeType || "audio/webm" }), controller.signal);
          if (active() && !controller.signal.aborted) onText(text);
        } catch (error) {
          if (active() && !controller.signal.aborted) onError(error);
        } finally {
          if (active() && !controller.signal.aborted) setState("idle");
          if (pending.current === controller) pending.current = null;
        }
      };
      current.start();
      setState("recording");
      const duration = deadline ? Math.min(115_000, Math.max(0, Date.parse(deadline) - Date.now())) : 115_000;
      timer.current = window.setTimeout(stop, duration);
    } catch (error) {
      stream?.getTracks().forEach(track => track.stop());
      if (active()) {
        setState("idle");
        onError(microphoneError(error));
      }
    }
  }

  return { state, start, stop };
}
