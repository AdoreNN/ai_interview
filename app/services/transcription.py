import logging

import httpx
from fastapi import HTTPException

from app.core.config import get_settings

MAX_AUDIO_BYTES = 5_000_000
logger = logging.getLogger(__name__)


def transcribe(audio: bytes, *, language: str | None = None) -> str:
    settings = get_settings()
    if not settings.stt_url:
        raise HTTPException(status_code=503, detail="Распознавание речи не подключено")
    if not audio:
        raise HTTPException(status_code=422, detail="Пустая аудиозапись")
    headers = {"Content-Type": "application/octet-stream"}
    token = settings.stt_token.get_secret_value()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        response = httpx.post(
            settings.stt_url.rstrip("/") + "/transcribe",
            content=audio, headers=headers,
            params={"language": language or settings.stt_language}, timeout=90,
        )
        if response.status_code in {413, 422}:
            raise HTTPException(status_code=response.status_code, detail="Не удалось распознать аудиозапись")
        response.raise_for_status()
        text = response.json()["text"].strip()
    except (httpx.HTTPError, ValueError, KeyError, AttributeError) as exc:
        logger.warning("STT request failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Распознавание речи временно недоступно") from exc
    if not text:
        raise HTTPException(status_code=422, detail="Речь не обнаружена")
    return text
