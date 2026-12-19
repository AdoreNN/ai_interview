const SAMPLE_RATE = 24000;
const BUFFER_SECONDS = 0.12;

export async function playPcmStream(
  body: ReadableStream<Uint8Array>,
  context: AudioContext,
  signal: AbortSignal,
  onAudio: () => void,
  destination: AudioNode = context.destination,
): Promise<void> {
  const reader = body.getReader();
  const sources = new Set<AudioBufferSourceNode>();
  let nextTime = 0;
  let trailingByte: number | undefined;
  let receivedAudio = false;

  function schedule(buffer: AudioBuffer, onEnd?: () => void) {
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(destination);
    source.onended = () => {
      sources.delete(source);
      source.disconnect();
      onEnd?.();
    };
    sources.add(source);
    if (nextTime <= context.currentTime) {
      nextTime = context.currentTime + BUFFER_SECONDS;
    }
    source.start(nextTime);
    nextTime += buffer.duration;
  }

  function cancel() {
    void reader.cancel().catch(() => undefined);
    for (const source of sources) source.stop();
  }

  signal.addEventListener("abort", cancel, { once: true });
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done || signal.aborted) break;
      const prefix = trailingByte === undefined ? 0 : 1;
      const bytes = new Uint8Array(prefix + value.length);
      if (prefix) bytes[0] = trailingByte!;
      bytes.set(value, prefix);
      const samples = Math.floor(bytes.length / 2);
      trailingByte = bytes.length % 2 ? bytes[bytes.length - 1] : undefined;
      if (!samples) continue;

      const pcm = new DataView(bytes.buffer);
      const buffer = context.createBuffer(1, samples, SAMPLE_RATE);
      const channel = buffer.getChannelData(0);
      for (let index = 0; index < samples; index++) {
        channel[index] = pcm.getInt16(index * 2, true) / 32768;
      }
      schedule(buffer);
      if (!receivedAudio) {
        receivedAudio = true;
        onAudio();
      }
    }
    if (!signal.aborted) {
      if (!receivedAudio || trailingByte !== undefined) throw new Error("Сервис вернул неполное аудио");
      await new Promise<void>((resolve) => {
        schedule(context.createBuffer(1, 1, SAMPLE_RATE), resolve);
      });
    }
  } finally {
    signal.removeEventListener("abort", cancel);
    cancel();
    reader.releaseLock();
  }
}
