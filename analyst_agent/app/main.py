import logging

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from gigachat.exceptions import GigaChatException, RateLimitError
from httpx import HTTPError

from app.graph import analyst_graph
from app.llm import LLMOutputError
from app.report import build_report
from app.report_chat import build_reply
from app.schemas import ChatRequest, ChatResponse, FeedbackResponse, InterviewData
from app.stats import EmptyInterviewError
from grillo_contracts.analyst import AnalystChatAnswer, AnalystChatRequest, Report, ReportRequest, quotes_match
from grillo_contracts.errors import error_responses, v2_error, v2_http_error
from grillo_service_auth import require_service

logger = logging.getLogger(__name__)

app = FastAPI(title="analyst_agent")
service_auth = Depends(require_service("analyst"))


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    if request.url.path.startswith("/internal/v2/"):
        return v2_http_error(exc)
    return await http_exception_handler(request, exc)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    if request.url.path.startswith("/internal/v2/"):
        return v2_error(422, "invalid_request", "Request validation failed")
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(EmptyInterviewError)
async def _empty(_: Request, exc: EmptyInterviewError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(LLMOutputError)
async def _llm_output(_: Request, exc: LLMOutputError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.exception_handler(GigaChatException)
async def _gigachat(_: Request, exc: GigaChatException) -> JSONResponse:
    logger.warning("GigaChat error: %s", type(exc).__name__)
    return JSONResponse(status_code=502, content={"detail": "Сбой при обращении к GigaChat"})


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "agent": "analyst_agent"}


@app.post("/v1/feedback", response_model=FeedbackResponse, dependencies=[service_auth])
def feedback(data: InterviewData) -> FeedbackResponse:
    result = analyst_graph.invoke({"mode": "feedback", "interview": data})
    return FeedbackResponse(stats=result["stats"], feedback=result["feedback"])


@app.post("/v1/chat", response_model=ChatResponse, dependencies=[service_auth])
def chat(req: ChatRequest) -> ChatResponse:
    result = analyst_graph.invoke(
        {
            "mode": "chat",
            "interview": req.interview,
            "feedback": req.feedback,
            "history": req.history,
            "question": req.question,
        }
    )
    return ChatResponse(answer=result["answer"])


@app.post(
    "/internal/v2/analysis/reports", operation_id="buildReport", dependencies=[service_auth],
    responses=error_responses(401, 422, 429, 503), response_model_exclude_unset=True,
)
def report_v2(request: ReportRequest) -> Report:
    try:
        return build_report(request)
    except RateLimitError as exc:
        raise HTTPException(429, "Analyst rate limit reached") from exc
    except (GigaChatException, HTTPError, LLMOutputError) as exc:
        raise HTTPException(503, "Analyst is unavailable") from exc


@app.post(
    "/internal/v2/analysis/chat", operation_id="buildAnalystReply", dependencies=[service_auth],
    responses=error_responses(401, 422, 429, 503),
)
def chat_v2(request: AnalystChatRequest) -> AnalystChatAnswer:
    if not quotes_match(request.turns, (quote for axis in request.report.axes for quote in axis.evidence)):
        raise HTTPException(422, "Report citations do not match the interview")
    try:
        return build_reply(request)
    except RateLimitError as exc:
        raise HTTPException(429, "Analyst rate limit reached") from exc
    except (GigaChatException, HTTPError, LLMOutputError) as exc:
        raise HTTPException(503, "Analyst is unavailable") from exc
