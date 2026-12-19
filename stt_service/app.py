import logging
import os
import secrets
import subprocess
import tempfile
import wave
from functools import lru_cache
from threading import Lock
from time import monotonic
from typing import Literal

from fastapi import Body, FastAPI, Header, HTTPException, Query
from transformers import AutoModel

MODEL = "ai-sage/GigaAM-Multilingual-v2"
REVISION = "c21483b5e185ff32f6fb2e2c801f92f4e7fbfee8"
TOKEN = os.environ.get("STT_TOKEN", "")
MAX_BYTES = 10_000_000
MAX_SECONDS = 120
SAMPLE_RATE = 16000
Language = Literal["auto", "ru", "ru-en", "en"]

logger = logging.getLogger("uvicorn.error")
app = FastAPI()
inference_lock = Lock()


@lru_cache(maxsize=1)
def load_model():
    return AutoModel.from_pretrained(
        MODEL, revision=REVISION, trust_remote_code=True,
        language="auto", device="cuda", fp16_encoder=True,
    ).eval()


def decode_audio(audio: bytes) -> bytes:
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-i", "pipe:0",
             "-t", str(MAX_SECONDS + 1), "-ac", "1", "-ar", str(SAMPLE_RATE),
             "-f", "s16le", "pipe:1"],
            input=audio, capture_output=True, check=True, timeout=15,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(status_code=422, detail="Не удалось прочитать аудиозапись") from exc
    if not result.stdout:
        raise HTTPException(status_code=422, detail="Пустая аудиозапись")
    if len(result.stdout) > MAX_SECONDS * SAMPLE_RATE * 2:
        raise HTTPException(status_code=413, detail="Ответ длиннее двух минут")
    return result.stdout


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "model": MODEL, "loaded": bool(load_model.cache_info().currsize)}


@app.post("/transcribe")
def transcribe(
    audio: bytes = Body(media_type="application/octet-stream"),
    language: Language = Query(default="auto"),
    authorization: str = Header(default=""),
) -> dict:
    if TOKEN and not secrets.compare_digest(authorization.encode(), f"Bearer {TOKEN}".encode()):
        raise HTTPException(status_code=401, detail="Invalid STT token")
    if not audio or len(audio) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Недопустимый размер записи")

    started = monotonic()
    pcm = decode_audio(audio)
    duration = len(pcm) / (2 * SAMPLE_RATE)
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "answer.wav")
        with wave.open(path, "wb") as file:
            file.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            file.writeframes(pcm)
        with inference_lock:
            model = load_model()
            if duration > 30:
                result = model.transcribe_longform(path, language=language)
            else:
                result = model.transcribe(path, language=language)
    text = result["e2e"].text.strip()
    logger.info("STT completed language=%s audio=%.2fs elapsed=%.3fs chars=%d",
                language, duration, monotonic() - started, len(text))
    return {"text": text}
