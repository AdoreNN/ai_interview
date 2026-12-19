import { useEffect, useRef, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import { Icon } from "./Icons";
import { defaultPreferences, microphoneConstraints, microphoneError, setAudioOutput, supportsOutputSelection } from "./preferences";
import type { Preferences } from "./preferences";

const themes = [
  { value: "dark", label: "Тёмная" },
  { value: "light", label: "Светлая" },
  { value: "system", label: "Системная" },
] as const;

export function SettingsDialog({ preferences, onChange, onClose }: {
  preferences: Preferences;
  onChange: Dispatch<SetStateAction<Preferences>>;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const testContext = useRef<AudioContext | null>(null);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const [testing, setTesting] = useState(false);
  const mounted = useRef(false);
  const media = navigator.mediaDevices;
  const outputSupported = supportsOutputSelection();
  const canChooseOutput = outputSupported && media;

  useEffect(() => {
    const element = dialog.current;
    mounted.current = true;
    element?.showModal();
    return () => {
      mounted.current = false;
      element?.close();
      if (testContext.current) void testContext.current.close().catch(() => undefined);
    };
  }, []);

  useEffect(() => {
    async function refresh() {
      if (!media?.enumerateDevices) return;
      try {
        const list = await media.enumerateDevices();
        if (mounted.current) setDevices(list);
      } catch {
        if (mounted.current) setError("Не удалось получить список аудиоустройств.");
      }
    }
    void refresh();
    media?.addEventListener("devicechange", refresh);
    return () => media?.removeEventListener("devicechange", refresh);
  }, [media]);

  async function checkMicrophone() {
    setChecking(true);
    setError("");
    setStatus("");
    let stream: MediaStream | undefined;
    try {
      stream = await media.getUserMedia({ audio: microphoneConstraints(preferences) });
      const list = await media.enumerateDevices();
      if (mounted.current) {
        setDevices(list);
        setStatus("Микрофон подключён. Список устройств обновлён.");
      }
    } catch (caught) {
      if (mounted.current) setError(microphoneError(caught).message);
    } finally {
      stream?.getTracks().forEach(track => track.stop());
      if (mounted.current) setChecking(false);
    }
  }

  async function chooseOutput() {
    const chooser = media as MediaDevices & { selectAudioOutput?: () => Promise<MediaDeviceInfo> };
    try {
      const chosen = await chooser.selectAudioOutput?.();
      const list = await media.enumerateDevices();
      if (chosen && mounted.current) {
        setDevices(list);
        onChange(current => ({ ...current, outputDeviceId: chosen.deviceId }));
        setError("");
      }
    } catch {
      if (mounted.current) setError("Не удалось получить доступ к устройству вывода.");
    }
  }

  async function testSpeaker() {
    setTesting(true);
    setError("");
    let context: AudioContext | undefined;
    try {
      context = new AudioContext();
      testContext.current = context;
      await context.resume();
      await setAudioOutput(context, outputSupported ? preferences.outputDeviceId : "");
      if (!mounted.current) return;
      const tone = context.createOscillator();
      const gain = context.createGain();
      const start = context.currentTime;
      tone.frequency.value = 440;
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(preferences.volume * 0.15, start + 0.04);
      gain.gain.setValueAtTime(preferences.volume * 0.15, start + 0.35);
      gain.gain.linearRampToValueAtTime(0, start + 0.5);
      tone.connect(gain).connect(context.destination);
      tone.start();
      tone.stop(start + 0.5);
      await new Promise<void>(resolve => window.setTimeout(resolve, 550));
    } catch {
      if (mounted.current) setError("Не удалось воспроизвести звук на выбранном устройстве.");
    } finally {
      if (context && context.state !== "closed") await context.close().catch(() => undefined);
      if (testContext.current === context) testContext.current = null;
      if (mounted.current) setTesting(false);
    }
  }

  function deviceOptions(kind: MediaDeviceKind, selected: string) {
    const available = devices.filter(device => device.kind === kind && device.deviceId && device.deviceId !== "default");
    return <>
      <option value="">По умолчанию (система)</option>
      {selected && !available.some(device => device.deviceId === selected) && <option value={selected}>Ранее выбранное устройство</option>}
      {available.map((device, index) => <option key={device.deviceId} value={device.deviceId}>
        {device.label || `${kind === "audioinput" ? "Микрофон" : "Устройство вывода"} ${index + 1}`}
      </option>)}
    </>;
  }

  return (
    <dialog ref={dialog} className="settings-dialog" aria-labelledby="settings-title" onCancel={event => { event.preventDefault(); onClose(); }}>
      <header className="settings-header">
        <h2 id="settings-title">Настройки</h2>
        <button type="button" className="icon-button" aria-label="Закрыть настройки" onClick={onClose}><Icon name="close" /></button>
      </header>
      <div className="settings-body">
        <section className="settings-section">
          <h3>Внешний вид</h3>
          <div className="segmented settings-themes" role="group" aria-label="Тема оформления">
            {themes.map(theme => <button key={theme.value} type="button" aria-pressed={preferences.theme === theme.value}
              className={preferences.theme === theme.value ? "is-selected" : ""}
              onClick={() => onChange({ ...preferences, theme: theme.value })}>{theme.label}</button>)}
          </div>
        </section>
        <section className="settings-section">
          <h3>Звук</h3>
          <label className="field settings-field"><span>Микрофон</span>
            <select aria-label="Микрофон" value={preferences.inputDeviceId} disabled={!media?.getUserMedia} onChange={event => onChange({ ...preferences, inputDeviceId: event.target.value })}>
              {deviceOptions("audioinput", preferences.inputDeviceId)}
            </select>
          </label>
          <button type="button" className="button button--ghost" disabled={!media?.getUserMedia || checking} onClick={() => void checkMicrophone()}>{checking ? "Подключаю…" : "Проверить микрофон и обновить список"}</button>
          <label className="field settings-field"><span>Динамики / наушники</span>
            <select aria-label="Динамики / наушники" value={canChooseOutput ? preferences.outputDeviceId : ""} disabled={!canChooseOutput} onChange={event => onChange({ ...preferences, outputDeviceId: event.target.value })}>
              {deviceOptions("audiooutput", preferences.outputDeviceId)}
            </select>
          </label>
          {!canChooseOutput && <p className="settings-note">Браузер использует системное устройство вывода.</p>}
          {canChooseOutput && "selectAudioOutput" in media && <button type="button" className="button button--ghost" onClick={() => void chooseOutput()}>Выбрать другое устройство</button>}
          <label className="settings-volume"><span>Громкость интервьюера <strong>{Math.round(preferences.volume * 100)}%</strong></span>
            <input type="range" min="0" max="100" value={Math.round(preferences.volume * 100)} onChange={event => onChange({ ...preferences, volume: Number(event.target.value) / 100 })} />
          </label>
          <button type="button" className="button button--ghost" disabled={!window.AudioContext || testing} onClick={() => void testSpeaker()}>{testing ? "Воспроизвожу…" : "Проверить звук"}</button>
          <label className="settings-check"><input type="checkbox" checked={preferences.noiseSuppression} onChange={event => onChange({ ...preferences, noiseSuppression: event.target.checked })} /><span>Шумоподавление микрофона</span></label>
          {!media && <p className="settings-note">Для доступа к устройствам откройте сайт через HTTPS или localhost.</p>}
          {status && <p className="settings-note" role="status">{status}</p>}
          {error && <p className="form-error" role="alert">{error}</p>}
        </section>
      </div>
      <footer className="settings-footer">
        <button className="button button--ghost" type="button" onClick={() => { onChange(defaultPreferences); setError(""); setStatus(""); }}>Сбросить</button>
        <button className="button button--primary" type="button" onClick={onClose}>Готово</button>
      </footer>
    </dialog>
  );
}
