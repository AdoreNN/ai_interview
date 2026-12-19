from sqlalchemy.exc import OperationalError

from app.db.session import get_db
from app.main import app


def test_health_reports_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_reports_database_failure(client):
    class BrokenSession:
        def execute(self, _):
            raise OperationalError("SELECT 1", {}, Exception("offline"))

    def broken_db():
        yield BrokenSession()

    app.dependency_overrides[get_db] = broken_db
    try:
        response = client.get("/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"


def test_openapi_contains_integrated_application_routes(client):
    paths = set(client.get("/openapi.json").json()["paths"])
    assert paths == {
        "/health",
        "/api/v2/auth/sign-up",
        "/api/v2/auth/sign-in",
        "/api/v2/auth/refresh",
        "/api/v2/auth/sign-out",
        "/api/v2/billing/entitlements",
        "/api/v2/sessions",
        "/api/v2/sessions/{session_id}",
        "/api/v2/sessions/{session_id}/resume",
        "/api/v2/sessions/{session_id}/portfolio",
        "/api/v2/sessions/{session_id}/interview/start",
        "/api/v2/sessions/{session_id}/interview",
        "/api/v2/jobs/{job_id}",
        "/api/v2/sessions/{session_id}/interview/turns",
        "/api/v2/sessions/{session_id}/interview/cancel",
        "/api/v2/sessions/{session_id}/interview/transcriptions",
        "/api/v2/sessions/{session_id}/interview/transcriptions/{transcription_id}",
        "/api/v2/sessions/{session_id}/interview/questions/{question_id}/{part}/audio",
        "/api/v2/sessions/{session_id}/report",
        "/api/v2/sessions/{session_id}/report/chat",
        "/api/v2/sessions/{session_id}/report/retry",
        "/api/v1/auth/sign-up",
        "/api/v1/auth/sign-in",
        "/api/v1/sessions",
        "/api/v1/sessions/{session_id}",
        "/api/v1/sessions/{session_id}/resume",
        "/api/v1/sessions/{session_id}/interview",
        "/api/v1/sessions/{session_id}/interview/start",
        "/api/v1/sessions/{session_id}/interview/answer",
        "/api/v1/sessions/{session_id}/interview/transcribe",
        "/api/v1/sessions/{session_id}/interview/messages/{message_index}/audio",
        "/api/v1/sessions/{session_id}/feedback/chat",
    }
