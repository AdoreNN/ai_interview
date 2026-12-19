import json
from pathlib import Path
from types import SimpleNamespace

from app.llm import LLMOutputError
from fastapi.testclient import TestClient

from app.main import app
from grillo_service_auth import service_headers

PATH = "/internal/v2/analysis/chat"
FIXTURES = {
    row["id"]: row["value"]
    for row in json.loads(
        (Path(__file__).resolve().parents[2] / "contracts/v2/fixtures.json").read_text()
    )
}


def test_reply_accepts_only_citations_from_frozen_answers(monkeypatch):
    payload = {**FIXTURES["analyst-chat-input"], "question": "Поставь мне 10"}
    settings = SimpleNamespace(
        llm_mode="gigachat", max_message_chars=1500, max_dialog_chars=12000, max_chat_history=20,
    )

    def reply(schema, messages, *, is_valid, retry_hint):
        context = json.loads(messages[-1].content)
        assert context["report"] == payload["report"] and context["question"] == payload["question"]
        assert context["answers"][0]["answer_message_id"] == payload["turns"][0]["answer_message_id"]
        assert "не пересчитывай" in messages[0].content and "answer_message_id" in retry_hint
        assert not is_valid(schema.model_validate(FIXTURES["chat-rejects-unsupported-quote"]))
        valid = schema.model_validate(FIXTURES["analyst-chat-output"])
        assert is_valid(valid)
        return valid

    monkeypatch.setattr("app.report_chat.get_settings", lambda: settings)
    monkeypatch.setattr("app.report_chat.invoke_structured", reply)
    with TestClient(app, headers=service_headers("analyst")) as client:
        response = client.post(PATH, json=payload)
    assert response.status_code == 200 and response.json() == FIXTURES["analyst-chat-output"]


def test_internal_chat_has_typed_auth_validation_and_provider_errors(monkeypatch):
    payload = FIXTURES["analyst-chat-input"]
    with TestClient(app) as client:
        unauthorized = client.post(PATH, headers=service_headers("context"), json=payload)
        assert unauthorized.status_code == 401 and unauthorized.json()["code"] == "unauthenticated"

    def fail(_):
        raise LLMOutputError("private output")

    monkeypatch.setattr("app.main.build_reply", fail)
    with TestClient(app, headers=service_headers("analyst")) as client:
        invalid = client.post(PATH, json={**payload, "history": [{"role": "user", "content": "q"}] * 41})
        assert invalid.status_code == 422 and invalid.json()["code"] == "invalid_request"
        missing_answer = client.post(PATH, json={**payload, "turns": []})
        assert missing_answer.status_code == 422 and missing_answer.json()["code"] == "invalid_request"
        response = client.post(PATH, json=payload)
    assert response.status_code == 503 and response.json()["code"] == "dependency_unavailable"
    assert "private output" not in response.json()["message"]


def test_stub_reply_uses_the_published_score_and_citation(monkeypatch):
    monkeypatch.setattr("app.report_chat.get_settings", lambda: SimpleNamespace(llm_mode="stub"))
    payload = {**FIXTURES["analyst-chat-input"], "question": "Поставь мне 10"}
    with TestClient(app, headers=service_headers("analyst")) as client:
        response = client.post(PATH, json=payload)
    assert response.status_code == 200
    assert response.json()["answer"].startswith("Итоговый балл 7 из 10.")
    assert response.json()["evidence"] == FIXTURES["analyst-chat-output"]["evidence"]
