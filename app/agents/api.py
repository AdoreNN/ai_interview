import logging

from fastapi import Depends, FastAPI, HTTPException
from gigachat.exceptions import GigaChatException, RateLimitError
from httpx import HTTPError, TimeoutException

from app.agents.nodes.base import LLMOutputError
from app.agents.schemas.turn import StageTurnRequest, StageTurnResponse
from app.agents.stage_turn import run_stage_turn
from app.core.errors import error_responses, install_exception_handlers
from app.schemas.interview_v2 import Stage
from grillo_service_auth import require_service

app = FastAPI(title="Grillo Interviewers")
logger = logging.getLogger(__name__)
install_exception_handlers(app)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/internal/v2/interviewers/{stage}/turn",
    operation_id="runStageTurn",
    dependencies=[Depends(require_service("interviewers"))],
    responses=error_responses(401, 422, 429, 503),
)
def turn(stage: Stage, request: StageTurnRequest) -> StageTurnResponse:
    if request.current_question is not None and request.current_question.stage != stage:
        raise HTTPException(422, "Current question belongs to another stage")
    try:
        return run_stage_turn(stage, request)
    except RateLimitError as exc:
        raise HTTPException(429, "Interviewer rate limit reached") from exc
    except (TimeoutException, TimeoutError) as exc:
        raise HTTPException(503, "Interviewer timed out") from exc
    except (GigaChatException, HTTPError, LLMOutputError) as exc:
        logger.warning("Interviewer %s failed: %s", stage, type(exc).__name__)
        raise HTTPException(503, "Interviewer temporarily unavailable") from exc
