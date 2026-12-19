import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from grillo_contracts.analyst import Report, ReportRequest
from grillo_service_auth import service_headers


def test_report_endpoint_builds_valid_report_and_handles_missing_answers(monkeypatch):
    fixtures = json.loads((Path(__file__).resolve().parents[2] / "contracts/v2/fixtures.json").read_text())
    request = next(case["value"] for case in fixtures if case["id"] == "analyst-input")
    monkeypatch.setattr(get_settings(), "llm_mode", "stub")
    with TestClient(app) as client:
        path = "/internal/v2/analysis/reports"
        assert client.post(path, json=request).status_code == 401
        response = client.post(path, json=request, headers=service_headers("analyst"))
        assert response.status_code == 200, response.text
        report = Report.model_validate(response.json())
        assert ReportRequest.model_validate(request).matches(report)
        assert len(report.axes) == 3
        assert report.overall_score is not None
        empty = client.post(path, json={**request, "turns": []}, headers=service_headers("analyst"))
        assert empty.status_code == 200
        assert empty.json()["overall_score"] is None
        assert all(axis["score"] is None for axis in empty.json()["axes"])
