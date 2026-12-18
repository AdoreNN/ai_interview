import json
import logging
from typing import NoReturn
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class ProxiedAudioStream(StreamingResponse):
    def __init__(self, upstream, first_chunk: bytes):
        self.upstream = upstream

        def chunks():
            yield first_chunk
            while chunk := upstream.read1(8192):
                yield chunk

        super().__init__(
            chunks(),
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.upstream.close()


def _speech_request(text: str, suffix: str = "") -> Request:
    settings = get_settings()
    service_url = settings.tts_url
    if not service_url:
        raise HTTPException(status_code=503, detail="Озвучка не подключена")

    headers = {"Content-Type": "application/json"}
    token = settings.tts_token.get_secret_value()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return Request(
        f"{service_url.rstrip('/')}/speech{suffix}",
        data=json.dumps({"text": text}).encode("utf-8"),
        headers=headers,
    )


def synthesize(text: str) -> bytes:
    try:
        with urlopen(_speech_request(text), timeout=180) as response:
            return response.read()
    except (URLError, TimeoutError) as exc:
        _raise_unavailable(exc)


def stream_speech(text: str) -> StreamingResponse | None:
    try:
        response = urlopen(_speech_request(text, "/stream"), timeout=60)
    except HTTPError as exc:
        exc.close()
        if exc.code in {404, 501}:
            return None
        _raise_unavailable(exc)
    except (URLError, TimeoutError) as exc:
        _raise_unavailable(exc)

    # Wait for the first bytes before sending a successful status to the browser.
    try:
        first_chunk = response.read1(8192)
        if not first_chunk:
            raise OSError("TTS returned an empty audio stream")
    except OSError as exc:
        response.close()
        _raise_unavailable(exc)

    return ProxiedAudioStream(response, first_chunk)


def _raise_unavailable(exc: Exception) -> NoReturn:
    logger.warning("TTS request failed: %s", exc)
    raise HTTPException(status_code=503, detail="Озвучка временно недоступна") from exc
