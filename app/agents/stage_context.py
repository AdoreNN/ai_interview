import json
from itertools import islice
from uuid import UUID

from app.agents.schemas.turn import StageResume, StageTurnRequest
from app.schemas.interview_v2 import Stage

MAX_CONTEXT_CHARS = 24_000


def _clip(text: str, limit: int) -> str:
    text = text[:limit]
    while len(json.dumps(text, ensure_ascii=False)) > limit + 2:
        text = text[: len(text) // 2]
    return text


def _resume_context(resume: StageResume, stage: Stage) -> dict[str, object]:
    questions = (question for question in resume.suggested_questions if question.stage == stage)
    return {
        "skills": [skill[:100] for skill in resume.skills[:12]],
        "experience_years": {skill[:100]: years for skill, years in islice(resume.experience_years.items(), 8)},
        "suggested_questions": [
            {"topic": question.topic[:120], "prompt": question.prompt[:360]}
            for question in islice(questions, 4)
        ],
    }


def stage_context(stage: Stage, request: StageTurnRequest, followups_remaining: int) -> tuple[str, set[UUID]]:
    current = request.current_question
    data: dict[str, object] = {
        "mode": request.mode,
        "target_position": request.target_position[:256],
        "level": request.level,
        "input_kind": request.input_kind,
        "current_question": {"topic": current.topic, "prompt": _clip(current.prompt, 6_000)} if current else None,
        "answer": _clip(request.answer, 10_500) if request.answer is not None else None,
        "followups_remaining": followups_remaining,
    }
    optional: dict[str, object] = {"topics_remaining": request.topics_remaining}
    if stage == "tech" and request.code_evidence is not None:
        optional["code_evidence"] = request.code_evidence.model_dump(mode="json")
    current_sources = set(current.source_ids) if current else set()
    sources = sorted(request.evidence, key=lambda source: source.evidence_id not in current_sources)[:4]
    recent_turns = islice((turn for turn in reversed(request.history) if turn.question.stage == stage), 4)
    history = [
        {
            "topic": turn.question.topic,
            "prompt": turn.question.prompt[:320],
            "response_kind": turn.response_kind,
            "answer": turn.answer[:320] if turn.answer is not None else None,
        }
        for turn in recent_turns
    ]
    optional.update({
        "evidence": [
            {
                "evidence_id": str(source.evidence_id),
                "title": _clip(source.title, 256),
                "excerpt": _clip(source.excerpt, 1_000),
            }
            for source in sources
        ],
        "focus_topics": [topic[:120] for topic in request.focus_topics[:8]],
        "history": list(reversed(history)),
        "resume": _resume_context(request.resume, stage) if request.resume else None,
    })
    for field, value in optional.items():
        candidate = {**data, field: value}
        if len(json.dumps(candidate, ensure_ascii=False)) <= MAX_CONTEXT_CHARS:
            data = candidate

    source_ids = {source.evidence_id for source in sources} if "evidence" in data else set()
    return json.dumps(data, ensure_ascii=False), source_ids
