import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from gigachat import GigaChat
from gigachat.exceptions import RateLimitError
from gigachat.models import ChatCompletion
from httpx import ReadTimeout
from langchain_gigachat.chat_models import GigaChat as ChatGigaChat

from app.agents.api import app
from app.agents.llm import get_llm
from app.agents.stage_context import MAX_CONTEXT_CHARS
from app.core.config import get_llm_settings
from grillo_service_auth import service_headers
from scripts import check_llm

CASES = [
    case
    for case in json.loads((Path(__file__).parents[1] / "contracts/v2/fixtures.json").read_text())
    if case.get("operation") == "runStageTurn"
]
TURNS = {case["id"]: case["value"] for case in CASES}


@pytest.fixture
def reset_database():
    # The private interviewer service has no database.
    pass


@pytest.fixture
def interviewer():
    with TestClient(app) as client:
        yield client


def post_turn(client, payload, stage="tech", audience="interviewers"):
    headers = service_headers(audience) if audience is not None else {}
    return client.post(f"/internal/v2/interviewers/{stage}/turn", json=payload, headers=headers)


@pytest.mark.parametrize(
    "case", [case for case in CASES if case["direction"] == "request"], ids=lambda case: case["id"]
)
def test_contract_requests(interviewer, case):
    response = post_turn(interviewer, case["value"])
    if not case["valid"]:
        assert response.status_code == 422
        assert set(response.json()) == {"code", "message", "trace_id"}
        return
    assert response.status_code == 200
    turn = response.json()
    assert (turn["evaluation"] is not None) == (case["value"]["input_kind"] == "answer")
    if case["value"]["input_kind"] == "timeout":
        assert turn["decision"] == "new_topic"


@pytest.mark.parametrize("stage, topic", [("hr", "Мотивация"), ("tech", "Проектирование"), ("manager", "Ответственность")])
def test_first_question_matches_stage(interviewer, stage, topic):
    response = post_turn(interviewer, {**TURNS["turn-start"], "mode": "standard"}, stage=stage)
    assert response.status_code == 200
    turn = response.json()
    assert turn["decision"] == "new_topic"
    assert turn["evaluation"] is None
    assert turn["next_question"]["topic"] == topic


def test_technical_portfolio_question_references_supplied_evidence(interviewer):
    evidence = {**TURNS["turn-start"]["evidence"][0], "title": "Redis", "excerpt": "Redis caches query results."}
    response = post_turn(interviewer, {**TURNS["turn-start"], "evidence": [evidence]})
    assert response.status_code == 200
    proposal = response.json()["next_question"]
    assert "Redis" in proposal["prompt"]
    assert proposal["source_ids"] == [evidence["evidence_id"]]


def test_followup_limit_counts_history_even_with_inflated_budget(interviewer):
    request = TURNS["turn-after-answer"]
    question = request["current_question"]
    history = []
    for expected in ("follow_up", "follow_up", "new_topic"):
        response = post_turn(
            interviewer, {**request, "current_question": question, "history": history, "followups_remaining": 3}
        )
        assert response.status_code == 200
        turn = response.json()
        assert turn["decision"] == expected
        proposal = turn["next_question"]
        assert (proposal["topic"] == question["topic"]) == (expected == "follow_up")
        history.append({
            "question": question, "response_kind": "answer", "answer_message_id": str(uuid4()),
            "answer": request["answer"], "score": turn["evaluation"]["score"],
            "reason": turn["evaluation"]["reason"], "reaction": None,
        })
        question = {**question, **proposal, "question_id": str(uuid4())}


@pytest.mark.parametrize("kind", ["answer", "timeout"])
def test_exhausted_stage_finishes(interviewer, kind):
    request = {**TURNS[f"turn-after-{kind}"], "topics_remaining": 0, "followups_remaining": 0}
    response = post_turn(interviewer, request)
    assert response.status_code == 200
    turn = response.json()
    assert turn["decision"] == "finish_stage"
    assert turn["next_question"] is None
    assert (turn["evaluation"] is not None) == (kind == "answer")


@pytest.mark.parametrize("audience", [None, "analyst"])
def test_route_requires_service_token_for_interviewers(interviewer, audience):
    response = post_turn(interviewer, TURNS["turn-start"], audience=audience)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == "unauthenticated"


def test_rejects_mismatched_stage_and_invalid_code_evidence(interviewer):
    response = post_turn(interviewer, TURNS["turn-after-answer"], stage="hr")
    assert response.status_code == 422
    request = TURNS["turn-with-code-evidence"]
    response = post_turn(interviewer, {**request, "code_evidence": {**request["code_evidence"], "passed": 4}})
    assert response.status_code == 422


class ModelReplies:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def with_structured_output(self, schema):
        self.schema = schema
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return self.schema.model_validate(reply)


@pytest.fixture
def model_replies(monkeypatch):
    monkeypatch.setattr(get_llm_settings(), "llm_mode", "gigachat")

    def install(replies):
        model = ModelReplies(replies)
        monkeypatch.setattr("app.agents.nodes.base.get_llm", lambda: model)
        return model

    return install


@pytest.mark.parametrize(
    "case", [case for case in CASES if case["direction"] == "response"], ids=lambda case: case["id"]
)
def test_contract_model_responses(interviewer, model_replies, case):
    model = model_replies([case["value"]] * 3)
    response = post_turn(interviewer, TURNS[case.get("paired_request", "turn-start")])
    if case["valid"]:
        assert response.status_code == 200
        assert response.json() == case["value"]
        assert len(model.calls) == 1
    else:
        assert response.status_code == 503
        assert response.json()["code"] == "dependency_unavailable"
        assert len(model.calls) == 3


def test_invalid_model_reply_can_recover(interviewer, model_replies):
    model = model_replies([TURNS["turn-rejects-unknown-question-source"], TURNS["turn-follow-up"]])
    response = post_turn(interviewer, TURNS["turn-with-code-evidence"])
    assert response.status_code == 200
    assert response.json() == TURNS["turn-follow-up"]
    prompt_context = json.loads(model.calls[0][-1].content)
    assert prompt_context["code_evidence"] == TURNS["turn-with-code-evidence"]["code_evidence"]
    assert "session_id" not in prompt_context
    assert len(model.calls[1]) > len(model.calls[0])


def test_model_cannot_finish_stage_with_a_next_question(interviewer, model_replies):
    reply = {**TURNS["turn-closed"], "next_question": TURNS["first-topic"]["next_question"]}
    model = model_replies([reply] * 3)
    response = post_turn(interviewer, TURNS["turn-after-timeout"])
    assert response.status_code == 503
    assert response.json()["code"] == "dependency_unavailable"
    assert len(model.calls) == 3


def test_model_sees_bounded_context_and_cannot_cite_omitted_evidence(interviewer, model_replies):
    request = TURNS["turn-after-answer"]
    question = request["current_question"]
    source = request["evidence"][0]
    additional = [{**source, "evidence_id": str(uuid4()), "excerpt": "x" * 2_000} for _ in range(8)]
    expected = TURNS["turn-follow-up"]
    hidden_source = {**expected["next_question"], "source_ids": [additional[-1]["evidence_id"]]}
    model = model_replies([{**expected, "next_question": hidden_source}, expected])
    history = [
        {
            "question": {**question, "topic": f"topic {index}", "question_id": str(uuid4())},
            "response_kind": "answer", "answer_message_id": str(uuid4()),
            "answer": "old answer " * 900, "score": None, "reason": None, "reaction": None,
        }
        for index in range(12)
    ]
    answer = "а" * 10_000
    response = post_turn(interviewer, {
        **request, "answer": answer, "current_question": {**question, "prompt": "w" * 10_000},
        "history": history, "evidence": [*additional, source],
        "focus_topics": ["x" * 2_000] * 20,
    })
    assert response.status_code == 200 and response.json() == expected
    assert len(model.calls) == 2
    raw_context = model.calls[0][-1].content
    context = json.loads(raw_context)
    assert len(raw_context) <= MAX_CONTEXT_CHARS
    assert context["answer"] == answer
    assert context["current_question"]["topic"] == question["topic"]
    assert [turn["topic"] for turn in context["history"]] == [f"topic {i}" for i in range(8, 12)]
    assert context["evidence"][0]["evidence_id"] == source["evidence_id"]
    assert hidden_source["source_ids"][0] not in raw_context
    assert source["source_url"] not in raw_context


def test_gigachat_parses_nested_turn(interviewer, monkeypatch):
    monkeypatch.setattr(get_llm_settings(), "llm_mode", "gigachat")
    monkeypatch.setattr("app.agents.nodes.base.get_llm", ChatGigaChat)

    def chat(_, payload):
        assert payload.functions[0].name == "StageTurnResponse"
        return ChatCompletion.model_validate({
            "created": 0, "model": "test", "object": "chat.completion",
            "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            "choices": [{"index": 0, "message": {
                "role": "assistant", "function_call": {
                    "name": "StageTurnResponse", "arguments": TURNS["turn-follow-up"],
                },
            }}],
        })

    monkeypatch.setattr(GigaChat, "chat", chat)
    response = post_turn(interviewer, TURNS["turn-after-answer"])
    assert response.status_code == 200
    assert response.json() == TURNS["turn-follow-up"]


@pytest.mark.parametrize(
    "error, status, code",
    [(RateLimitError("https://provider.test", 429, b"private", None), 429, "rate_limited"),
     (ReadTimeout("private"), 503, "dependency_unavailable")],
)
def test_provider_errors_are_sanitized(interviewer, model_replies, error, status, code):
    model = model_replies([error])
    response = post_turn(interviewer, TURNS["turn-start"])
    assert response.status_code == status
    assert response.json()["code"] == code
    assert "private" not in response.text
    assert len(model.calls) == 1


def test_gigachat_client_has_bounded_timeout_and_explicit_tls_settings(monkeypatch):
    settings = get_llm_settings()
    monkeypatch.setattr(settings, "llm_mode", "gigachat")
    monkeypatch.setattr(settings, "gigachat_verify_ssl", True)
    monkeypatch.setattr(settings, "gigachat_ca_bundle_file", "/test/ca.pem")
    client = get_llm.__wrapped__()
    assert isinstance(client, ChatGigaChat)
    assert client.timeout == 20.0 and client.max_retries == 0
    assert client.verify_ssl_certs is True and client.ca_bundle_file == "/test/ca.pem"


@pytest.mark.parametrize("mode, verify_ssl", [("stub", True), ("gigachat", False)])
def test_live_smoke_rejects_stub_or_unverified_tls(monkeypatch, mode, verify_ssl):
    settings = get_llm_settings()
    monkeypatch.setattr(settings, "llm_mode", mode)
    monkeypatch.setattr(settings, "gigachat_verify_ssl", verify_ssl)
    with pytest.raises(SystemExit, match="GIGACHAT_VERIFY_SSL=true"):
        check_llm.main()
