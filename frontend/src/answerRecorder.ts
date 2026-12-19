import { useEffect, useRef, useState } from "react";
import { microphoneConstraints, microphoneError } from "./preferences";
import type { Preferences } from "./preferences";

type State = "idle" | "requesting" | "recording" | "transcribing";

export function useAnswerRecorder(
  transcribe: (audio: Blob, signal: AbortSignal) => Promise<string>,
  onText: (text: string) => void,
  onError: (error: unknown) => void,
  preferences: Preferences,
) {
  const [state, setState] = useState<State>("idle");
  const recorder = useRef<MediaRecorder | null>(null);
  const pending = useRef<AbortController | null>(null);
  const timer = useRef<number | null>(null);
  const disposed = useRef(false);

  useEffect(() => {
    disposed.current = false;
    return () => {
      disposed.current = true;
      pending.current?.abort();
      if (timer.current !== null) window.clearTimeout(timer.current);
      const current = recorder.current;
      if (current) {
        current.onstop = null;
        if (current.state !== "inactive") current.stop();
        current.stream.getTracks().forEach(track => track.stop());
      }
    };
  }, []);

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
    let stream: MediaStream | undefined;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: microphoneConstraints(preferences) });
      if (disposed.current) {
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
        if (disposed.current) return;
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
          if (!controller.signal.aborted) onText(text);
        } catch (error) {
          if (!controller.signal.aborted) onError(error);
        } finally {
          if (!controller.signal.aborted) setState("idle");
          pending.current = null;
        }
      };
      current.start();
      setState("recording");
      timer.current = window.setTimeout(stop, 115_000);
    } catch (error) {
      stream?.getTracks().forEach(track => track.stop());
      if (!disposed.current) {
        setState("idle");
        onError(microphoneError(error));
      }
    }
  }

  return { state, start, stop };
}
