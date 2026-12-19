export interface Preferences {
  theme: "dark" | "light" | "system";
  inputDeviceId: string;
  outputDeviceId: string;
  volume: number;
  noiseSuppression: boolean;
}

export const defaultPreferences: Preferences = {
  theme: "dark",
  inputDeviceId: "",
  outputDeviceId: "",
  volume: 1,
  noiseSuppression: true,
};

const STORAGE_KEY = "grillo_preferences";

export function readPreferences(): Preferences {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}");
    return {
      theme: ["dark", "light", "system"].includes(saved.theme) ? saved.theme : defaultPreferences.theme,
      inputDeviceId: typeof saved.inputDeviceId === "string" ? saved.inputDeviceId : "",
      outputDeviceId: typeof saved.outputDeviceId === "string" ? saved.outputDeviceId : "",
      volume: typeof saved.volume === "number" && saved.volume >= 0 && saved.volume <= 1 ? saved.volume : 1,
      noiseSuppression: typeof saved.noiseSuppression === "boolean" ? saved.noiseSuppression : true,
    };
  } catch {
    return defaultPreferences;
  }
}

export function savePreferences(preferences: Preferences) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(preferences));
  } catch {
    // Settings still apply for the current page if storage is unavailable.
  }
}

export function microphoneConstraints(preferences: Preferences): MediaTrackConstraints {
  return {
    echoCancellation: true,
    noiseSuppression: preferences.noiseSuppression,
    ...(preferences.inputDeviceId ? { deviceId: { exact: preferences.inputDeviceId } } : {}),
  };
}

export function supportsOutputSelection() {
  return typeof HTMLMediaElement !== "undefined" && "setSinkId" in HTMLMediaElement.prototype
    && (typeof AudioContext === "undefined" || "setSinkId" in AudioContext.prototype);
}

export async function setAudioOutput(target: AudioContext | HTMLMediaElement, deviceId: string) {
  const sink = target as typeof target & { sinkId?: string; setSinkId?: (id: string) => Promise<void> };
  if ((sink.sinkId ?? "") === deviceId) return;
  if (sink.setSinkId) await sink.setSinkId(deviceId);
  else if (deviceId) throw new Error("Выбор устройства вывода не поддерживается браузером.");
}

export function microphoneError(error: unknown): Error {
  if (error instanceof DOMException) {
    if (error.name === "NotAllowedError") return new Error("Разрешите доступ к микрофону в настройках браузера.");
    if (["NotFoundError", "OverconstrainedError"].includes(error.name)) {
      return new Error("Микрофон недоступен. Выберите другое устройство в настройках.");
    }
    if (error.name === "NotReadableError") return new Error("Не удалось открыть микрофон. Проверьте подключение устройства.");
  }
  return error instanceof Error ? error : new Error("Не удалось подключить микрофон.");
}
