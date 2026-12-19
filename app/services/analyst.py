import logging

import httpx
from fastapi import HTTPException, status

from app.core.config import get_settings
from app.schemas.report import ReportRequest
from grillo_contracts.analyst import (
    AnalystChatAnswer,
    AnalystChatRequest,
    Report,
    quotes_match,
)
from grillo_service_auth import service_headers

logger = logging.getLogger(__name__)


def request_report(snapshot: ReportRequest) -> Report:
    settings = get_settings()
    response = httpx.post(
        f"{settings.analyst_url.rstrip('/')}/internal/v2/analysis/reports",
        json=snapshot.model_dump(mode="json", exclude_unset=True),
        headers=service_headers("analyst"),
        timeout=settings.analyst_timeout,
    )
    response.raise_for_status()
    report = Report.model_validate(response.json())
    if not snapshot.matches(report):
        raise ValueError("Report does not match the interview snapshot")
    return report


def request_analyst_reply(snapshot: AnalystChatRequest) -> AnalystChatAnswer:
    settings = get_settings()
    try:
        response = httpx.post(
            f"{settings.analyst_url.rstrip('/')}/internal/v2/analysis/chat",
            json=snapshot.model_dump(mode="json", exclude_unset=True),
            headers=service_headers("analyst"),
            timeout=settings.analyst_timeout,
        )
        response.raise_for_status()
        answer = AnalystChatAnswer.model_validate(response.json())
        if not quotes_match(snapshot.turns, answer.evidence):
            raise ValueError("Analyst reply contains unsupported citations")
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "Analyst is unavailable") from exc
    return answer


def request_feedback(state: dict) -> dict:
    settings = get_settings()
    response = httpx.post(
        f"{settings.analyst_url.rstrip('/')}/v1/feedback",
        json=state,
        headers=service_headers("analyst"),
        timeout=settings.analyst_timeout,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or not all(
        isinstance(data.get(key), dict) for key in ("stats", "feedback")
    ):
        raise ValueError("Invalid analyst feedback response")
    return data


def build_feedback(state: dict) -> dict | None:
    """Итоговый разбор интервью от analyst_agent; None, если сервис недоступен."""
    try:
        return request_feedback(state)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Analyst feedback unavailable: %s", type(exc).__name__)
        return None


def answer_question(
    interview: dict, feedback: dict | None, history: list[dict], question: str
) -> str:
    settings = get_settings()
    try:
        response = httpx.post(
            f"{settings.analyst_url.rstrip('/')}/v1/chat",
            json={
                "interview": interview,
                "feedback": feedback,
                "history": history,
                "question": question,
            },
            headers=service_headers("analyst"),
            timeout=settings.analyst_timeout,
        )
        response.raise_for_status()
        return response.json()["answer"]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Analyst is unavailable",
        ) from exc
