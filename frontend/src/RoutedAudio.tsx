import { useEffect, useRef, useState } from "react";
import type { ComponentPropsWithoutRef } from "react";
import { setAudioOutput, supportsOutputSelection } from "./preferences";
import type { Preferences } from "./preferences";

export function RoutedAudio({ preferences, ...props }: ComponentPropsWithoutRef<"audio"> & { preferences: Preferences }) {
  const audio = useRef<HTMLAudioElement>(null);
  const started = useRef(false);
  const [error, setError] = useState("");
  const deviceId = supportsOutputSelection() ? preferences.outputDeviceId : "";

  useEffect(() => {
    if (audio.current) audio.current.volume = preferences.volume;
  }, [preferences.volume]);

  useEffect(() => {
    const element = audio.current;
    if (!element) return;
    let active = true;
    setError("");
    void setAudioOutput(element, deviceId).then(() => {
      if (active && !started.current) {
        started.current = true;
        void element.play().catch(() => undefined);
      }
    }).catch(() => {
      if (active) {
        element.pause();
        setError("Устройство вывода недоступно. Проверьте настройки звука.");
      }
    });
    return () => { active = false; };
  }, [deviceId]);

  return <>
    <audio {...props} ref={audio} />
    {error && <p role="status">{error}</p>}
  </>;
}
