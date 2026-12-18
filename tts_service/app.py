import io
import logging
import os
import secrets
from collections.abc import Generator
from functools import lru_cache
from threading import Lock
from time import monotonic
from uuid import uuid4

import anyio
import numpy as np
import soundfile
import torch
from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

MODEL = "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"
REVISION = "85e237c12c027371202489a0ec509ded67b5e4b5"
SPEAKER = os.getenv("QWEN_TTS_SPEAKER", "Ryan")
LANGUAGE = os.getenv("QWEN_TTS_LANGUAGE", "Russian")
DEVICE = os.getenv("QWEN_TTS_DEVICE", "cpu")
TOKEN = os.getenv("TTS_TOKEN", "")
TEMPERATURE = float(os.getenv("QWEN_TTS_TEMPERATURE", "0.65"))
LOG_TEXT = os.getenv("QWEN_TTS_LOG_TEXT", "0") == "1"
logger = logging.getLogger("uvicorn.error")

if DEVICE not in {"cpu", "cuda"}:
    raise RuntimeError("QWEN_TTS_DEVICE must be cpu or cuda")

torch.set_num_threads(int(os.getenv("QWEN_TTS_THREADS", "4")))
app = FastAPI()
inference_lock = Lock()


class AudioStreamResponse(StreamingResponse):
    def __init__(self, chunks: Generator[bytes, None, None], request_id: str):
        self.chunks = chunks
        super().__init__(chunks, media_type="application/octet-stream", headers={"X-Request-ID": request_id})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # An interrupted response must close the generator and release the GPU lock.
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self.chunks.close)


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@lru_cache(maxsize=1)
def load_model():
    if DEVICE == "cuda":
        from faster_qwen3_tts import FasterQwen3TTS

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is unavailable in this Python environment")
        # Turing can fail in FP16 on this checkpoint. Use native BF16 on Ampere and newer.
        dtype = torch.bfloat16 if torch.cuda.get_device_capability()[0] >= 8 else torch.float32
        return FasterQwen3TTS.from_pretrained(
            MODEL, device="cuda", dtype=dtype, attn_implementation="sdpa",
        )

    from qwen_tts import Qwen3TTSModel

    return Qwen3TTSModel.from_pretrained(
        MODEL, revision=REVISION, device_map="cpu", dtype=torch.float32,
        attn_implementation="sdpa",
    )


@lru_cache(maxsize=32)
def generate_wav(text: str) -> bytes:
    with torch.inference_mode():
        audio, sample_rate = load_model().generate_custom_voice(
            text=text, language=LANGUAGE, speaker=SPEAKER, temperature=TEMPERATURE,
        )
    output = io.BytesIO()
    soundfile.write(output, audio[0], sample_rate, format="WAV", subtype="PCM_16")
    return output.getvalue()


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "device": DEVICE}


def check_token(authorization: str) -> None:
    if TOKEN and not secrets.compare_digest(
        authorization.encode(), f"Bearer {TOKEN}".encode()
    ):
        raise HTTPException(status_code=401, detail="Invalid TTS token")


def log_request(text: str, mode: str) -> tuple[str, float]:
    request_id = uuid4().hex[:12]
    logger.info("TTS %s received mode=%s chars=%d", request_id, mode, len(text))
    if LOG_TEXT:
        logger.info("TTS %s text=%r", request_id, text)
    return request_id, monotonic()


@app.post("/speech")
def speech(request: SpeechRequest, authorization: str = Header(default="")) -> Response:
    check_token(authorization)
    request_id, started = log_request(request.text, "wav")
    try:
        with inference_lock:
            logger.info("TTS %s generating queued=%.3fs", request_id, monotonic() - started)
            audio = generate_wav(request.text)
        logger.info("TTS %s completed elapsed=%.3fs bytes=%d", request_id, monotonic() - started, len(audio))
    except Exception:
        logger.exception("TTS %s failed", request_id)
        raise
    return Response(audio, media_type="audio/wav", headers={"X-Request-ID": request_id})


@app.post("/speech/stream")
def speech_stream(request: SpeechRequest, authorization: str = Header(default="")) -> StreamingResponse:
    check_token(authorization)
    if DEVICE != "cuda":
        raise HTTPException(status_code=501, detail="Streaming requires CUDA")

    request_id, started = log_request(request.text, "pcm")

    def chunks():
        total_bytes = 0
        outcome = "cancelled"
        try:
            with inference_lock:
                logger.info("TTS %s generating queued=%.3fs", request_id, monotonic() - started)
                for audio, sample_rate, _ in load_model().generate_custom_voice_streaming(
                    text=request.text, language=LANGUAGE, speaker=SPEAKER,
                    temperature=TEMPERATURE, chunk_size=8,
                ):
                    if sample_rate != 24000:
                        raise RuntimeError(f"Unexpected sample rate: {sample_rate}")
                    if audio.size:
                        pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
                        if not total_bytes:
                            logger.info("TTS %s first_audio elapsed=%.3fs", request_id, monotonic() - started)
                        total_bytes += len(pcm)
                        yield pcm
            outcome = "completed"
        except Exception:
            outcome = "failed"
            logger.exception("TTS %s generation error", request_id)
            raise
        finally:
            logger.info(
                "TTS %s %s elapsed=%.3fs bytes=%d audio=%.3fs",
                request_id, outcome, monotonic() - started, total_bytes, total_bytes / 48000,
            )

    return AudioStreamResponse(chunks(), request_id)
