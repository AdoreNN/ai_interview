import uuid

from fastapi.responses import StreamingResponse

from app.core.config import get_settings
from app.worker import process_one, transcribe_answer
from tests.test_interviews_v2 import current, open_started_question, owner, session_id
from tests.test_sessions_v2 import sign_up


AUDIO = b"\x1a\x45\xdf\xa3test-audio"


def test_v2_speech_and_transcription(client, owner, session_id, monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, "tts_url", "http://tts.invalid")
    monkeypatch.setattr(settings, "stt_url", "http://stt.invalid")
    monkeypatch.setattr(settings, "blob_root", tmp_path)
    question, answer = open_started_question(client, owner, session_id, monkeypatch)
    root = f"/api/v2/sessions/{session_id}/interview"
    state = client.get(root, headers=owner)
    assert state.headers["X-TTS-Enabled"] == "true"
    assert state.headers["X-STT-Enabled"] == "true"
    revision = state.json()["revision"]

    spoken = []
    monkeypatch.setattr("app.api.routes.interviews_v2.synthesize", lambda text: spoken.append(text) or b"wav")
    monkeypatch.setattr("app.api.routes.interviews_v2.stream_speech", lambda text: StreamingResponse(iter([b"pcm"]), media_type="application/octet-stream"))
    audio_url = f"{root}/questions/{question.question_id}/question/audio"
    assert client.get(audio_url, headers=owner).content == b"wav"
    assert spoken == [question.prompt]
    assert client.get(f"{audio_url}?stream=true", headers=owner).content == b"pcm"
    assert client.get(f"{root}/questions/{uuid.uuid4()}/question/audio", headers=owner).status_code == 404

    other = sign_up(client, "voice-other@example.com")
    assert client.get(audio_url, headers=other).status_code == 404

    headers = {**owner, "Idempotency-Key": "transcription-first"}
    def upload(headers, content=AUDIO):
        return client.post(f"{root}/transcriptions", headers=headers,
            data={"question_id": str(question.question_id)}, files={"file": ("answer.webm", content, "audio/webm")})

    accepted = upload(headers)
    assert accepted.status_code == 202, accepted.text
    job = accepted.json()
    assert upload(headers).json() == job
    assert upload(headers, AUDIO + b"different").status_code == 409
    assert upload({**owner, "Idempotency-Key": "transcription-second"}).status_code == 409
    assert upload({**other, "Idempotency-Key": "transcription-other"}).status_code == 404
    assert current(session_id).revision == revision
    assert client.get(root, headers=owner).json()["transcription_job"]["job_id"] == job["job_id"]
    assert len(list(tmp_path.iterdir())) == 1

    calls = []
    monkeypatch.setattr("app.worker.transcribe", lambda audio, *, language: calls.append((audio, language)) or "Распознанный ответ SQL")
    assert process_one({"transcribe": transcribe_answer})
    assert calls == [(AUDIO, "ru")]
    assert list(tmp_path.iterdir()) == []
    complete = client.get(f"/api/v2/jobs/{job['job_id']}", headers=owner).json()
    assert complete["status"] == "succeeded"
    transcript = client.get(complete["result"]["href"], headers=owner)
    assert transcript.json() == {"transcription_id": job["job_id"], "question_id": str(question.question_id), "text": "Распознанный ответ SQL", "language": "ru"}
    assert client.get(complete["result"]["href"], headers=other).status_code == 404

    # Recognition is a draft. The original question and its deadline stay open.
    assert current(session_id).revision == revision
    assert current(session_id).question.question_id == question.question_id
    assert client.post(f"{root}/turns", headers={**owner, "Idempotency-Key": "accept-transcript"}, json=answer).status_code == 202

