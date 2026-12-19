from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.dependencies import get_v2_user
from app.api.routes import coding
from app.db.session import get_db
from app.main import create_app


def test_coding_hint_requires_login_and_limits_input(monkeypatch):
    app = create_app()
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(rollback=lambda: None)
    payload = {"task": "Сумма пары", "code": "def has_pair(nums, target): pass", "error": "AssertionError"}
    calls = []

    def invoke(messages, **kwargs):
        calls.append(messages[-1].content)
        return SimpleNamespace(content="Не используйте один индекс дважды.")

    monkeypatch.setattr(coding, "get_llm_settings", lambda: SimpleNamespace(llm_mode="gigachat"))
    monkeypatch.setattr(coding, "get_llm", lambda: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(coding, "time", lambda: 60)
    with TestClient(app) as client:
        assert client.post("/api/v2/coding/hint", json=payload).status_code == 401
        user = SimpleNamespace(id=uuid4())
        app.dependency_overrides[get_v2_user] = lambda: user
        assert client.post("/api/v2/coding/hint", json={**payload, "code": "x" * 8001}).status_code == 422
        for _ in range(5):
            response = client.post("/api/v2/coding/hint", json=payload)
            assert response.json() == {"hint": "Не используйте один индекс дважды."}
        assert client.post("/api/v2/coding/hint", json=payload).status_code == 429
    assert len(calls) == 5 and all(payload["code"] in call for call in calls)
