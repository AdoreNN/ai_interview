from uuid import UUID, uuid5

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from app.agents.schemas.turn import (
    MAX_FOLLOWUPS,
    Decision,
    QuestionProposal,
    StageHistoryTurn,
    StageTurnRequest,
    StageTurnResponse,
    matches_stage_request,
)
from app.core.config import get_settings
from app.schemas.context import Portfolio, Resume
from app.schemas.interview_v2 import Interview, InterviewTurn, Stage, StageProgress
from grillo_service_auth import service_headers

STAGE_TOPICS: dict[Stage, int] = {"hr": 3, "tech": 4, "manager": 3}
INTERVIEWER_TIMEOUT_SECONDS = 70.0


class TurnGraphState(BaseModel):
    interview: Interview
    request: StageTurnRequest
    stage_index: int
    next_question: QuestionProposal | None = None


def prepare_turn(
    interview: Interview, turn_id: UUID, snapshot: dict, pending: InterviewTurn | None
) -> TurnGraphState:
    stage = pending.question.stage if pending else "hr"
    index = tuple(STAGE_TOPICS).index(stage)
    history = interview.turns[:-1] if pending else interview.turns
    stages = interview.stages or [
        StageProgress(
            stage=name,
            topics_done=total if i < index else 0,
            topics_total=total,
            status="done" if i < index else "current" if i == index else "upcoming",
        )
        for i, (name, total) in enumerate(STAGE_TOPICS.items())
    ]
    if tuple(item.stage for item in stages) != tuple(STAGE_TOPICS) or stages[index].status != "current":
        raise ValueError("The interview stage is not current")
    if stages[index].topics_done >= stages[index].topics_total:
        raise ValueError("The current stage has no open topic")

    context = snapshot["context"]
    resume = Resume.model_validate(context["resume"]) if "resume" in context else None
    portfolio = Portfolio.model_validate(context["portfolio"]) if "portfolio" in context else None
    request = StageTurnRequest.model_validate({
        "session_id": interview.session_id,
        "turn_id": uuid5(turn_id, stage),
        "revision": interview.revision,
        "mode": snapshot["mode"],
        "target_position": snapshot["target_position"],
        "level": snapshot["level"],
        "input_kind": pending.response_kind if pending else "start_stage",
        "current_question": pending.question.model_dump() if pending else None,
        "answer": pending.answer if pending else None,
        "history": [turn.model_dump() for turn in history],
        "resume": resume.model_dump() if resume else None,
        "evidence": [source.model_dump() for source in portfolio.evidence] if portfolio else [],
        "focus_topics": portfolio.topics if portfolio else [],
        "topics_remaining": 0,
        "followups_remaining": 0,
    })
    return TurnGraphState(
        interview=interview.model_copy(update={"stages": stages}), request=request, stage_index=index,
    )


def _request_stage_turn(stage: Stage, request: StageTurnRequest) -> StageTurnResponse:
    url = get_settings().interviewers_url.rstrip("/")
    response = httpx.post(
        f"{url}/internal/v2/interviewers/{stage}/turn",
        json=request.model_dump(mode="json", exclude_unset=True),
        headers=service_headers("interviewers"),
        timeout=INTERVIEWER_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return StageTurnResponse.model_validate(response.json())


def _apply_turn(
    interview: Interview, index: int, request: StageTurnRequest, response: StageTurnResponse
) -> Interview:
    stages = list(interview.stages)
    stage = stages[index]
    turns = list(interview.turns)
    closed_stage = response.decision == "finish_stage"
    if request.current_question is not None:
        evaluation = response.evaluation
        turns[-1] = turns[-1].model_copy(update={
            "score": evaluation.score if evaluation else None,
            "reason": evaluation.reason if evaluation else None,
            "reaction": response.reaction,
        })
        if response.decision != "follow_up":
            stage = stage.model_copy(update={"topics_done": stage.topics_done + 1})
    stages[index] = stage.model_copy(update={"status": "done"}) if closed_stage else stage

    completed = closed_stage and index == len(stages) - 1
    if closed_stage and not completed:
        stages[index + 1] = stages[index + 1].model_copy(update={"status": "current"})
    return interview.model_copy(update={
        "status": "completed" if completed else "in_progress",
        "turns": turns,
        "stages": stages,
        "progress_percent": sum(stage.topics_done for stage in stages) * 100 // sum(STAGE_TOPICS.values()),
        "turn_job": None,
    })


def _interviewer(state: TurnGraphState) -> dict:
    interview, index, request = state.interview, state.stage_index, state.request
    stage = interview.stages[index]
    current = request.current_question
    history = {
        turn.question.question_id: turn.question.topic.strip().casefold()
        for turn in request.history if turn.question.stage == stage.stage
    }
    seen_topics = set(history.values())
    used_followups = 0
    if current is not None:
        topic = current.topic.strip().casefold()
        seen_topics.add(topic)
        used_followups = sum(value == topic for value in history.values())

    remaining = stage.topics_total - stage.topics_done - int(current is not None)
    followups = max(0, MAX_FOLLOWUPS - used_followups) if request.input_kind == "answer" else 0
    request = request.model_copy(update={"topics_remaining": remaining, "followups_remaining": followups})
    allowed: list[Decision] = ["new_topic"] if remaining else ["finish_stage"]
    if followups:
        allowed.append("follow_up")
    response = _request_stage_turn(stage.stage, request)
    sources = {source.evidence_id for source in request.evidence}
    if not matches_stage_request(response, request, allowed, seen_topics, sources):
        raise ValueError("Interviewer response does not match the turn")

    interview = _apply_turn(interview, index, request, response)
    if response.decision == "finish_stage" and interview.status != "completed":
        index += 1
        next_stage = interview.stages[index].stage
        request = request.model_copy(update={
            "turn_id": uuid5(request.turn_id, next_stage),
            "input_kind": "start_stage",
            "current_question": None,
            "answer": None,
            "history": [*request.history, StageHistoryTurn.model_validate(interview.turns[-1].model_dump())],
        })
    return {
        "interview": interview,
        "request": request,
        "stage_index": index,
        "next_question": response.next_question,
    }


def _after_turn(state: TurnGraphState) -> str:
    if state.next_question is None and state.interview.status != "completed":
        return "interviewer"
    return END


graph = StateGraph(TurnGraphState)
graph.add_node("interviewer", _interviewer)
graph.add_edge(START, "interviewer")
graph.add_conditional_edges("interviewer", _after_turn, ["interviewer", END])
worker_graph = graph.compile()
