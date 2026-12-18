from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AnyUrl, BaseModel, ConfigDict, Field, model_validator

from app.models.interview_session import ExperienceLevel
from app.schemas.context import EvidenceSource, Resume, SuggestedQuestion
from app.schemas.interview_v2 import InterviewTurn, Question

TurnText = Annotated[str, Field(min_length=1, max_length=10_000, pattern=r"\S")]
Score = Annotated[int, Field(strict=True, ge=0, le=10)]
Count = Annotated[int, Field(strict=True, ge=0)]
Decision = Literal["new_topic", "follow_up", "finish_stage"]
MAX_FOLLOWUPS = 2


class CodeEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    run_id: UUID
    status: Literal["verified", "unavailable"]
    verdict: Literal["passed", "failed", "time_limit", "memory_limit", "compile_error", "runtime_error"] | None
    passed: Count | None
    total: Annotated[int, Field(strict=True, ge=1)] | None

    @model_validator(mode="after")
    def check_result(self) -> Self:
        if self.status == "verified":
            if self.verdict is None or self.passed is None or self.total is None or self.passed > self.total:
                raise ValueError("Verified code evidence requires a verdict and valid test counts")
        elif any(value is not None for value in (self.verdict, self.passed, self.total)):
            raise ValueError("Unavailable code evidence cannot contain test results")
        return self


class StageQuestion(Question):
    model_config = ConfigDict(extra="forbid")


class StageSuggestedQuestion(SuggestedQuestion):
    model_config = ConfigDict(extra="forbid")


class StageResume(Resume):
    model_config = ConfigDict(extra="forbid")

    experience_years: dict[str, Count]
    suggested_questions: list[StageSuggestedQuestion]


class StageEvidenceSource(EvidenceSource):
    model_config = ConfigDict(extra="forbid")

    source_url: Annotated[AnyUrl, Field(max_length=2048)]


class StageHistoryTurn(InterviewTurn):
    model_config = ConfigDict(extra="forbid")

    question: StageQuestion
    answer_message_id: UUID | None = Field()
    answer: TurnText | None = Field()
    score: Score | None = Field()
    reason: TurnText | None = Field()
    reaction: TurnText | None = Field()

    @model_validator(mode="after")
    def check_response_kind(self) -> Self:
        if self.response_kind == "answer":
            if self.answer_message_id is None or self.answer is None:
                raise ValueError("An answer requires a message ID and text")
        elif any(value is not None for value in (self.answer_message_id, self.answer, self.score, self.reason)):
            raise ValueError("A timeout cannot contain an answer or evaluation")
        return self


class StageTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    turn_id: UUID
    revision: Count
    mode: Literal["standard", "portfolio_defense", "targeted_drill"]
    target_position: str
    level: ExperienceLevel
    input_kind: Literal["start_stage", "answer", "timeout"]
    current_question: StageQuestion | None
    answer: TurnText | None
    history: list[StageHistoryTurn]
    resume: StageResume | None
    evidence: list[StageEvidenceSource]
    focus_topics: list[str]
    topics_remaining: Count
    followups_remaining: Count
    code_evidence: CodeEvidence | None = None

    @model_validator(mode="after")
    def check_input_kind(self) -> Self:
        if (
            (self.current_question is not None) != (self.input_kind != "start_stage")
            or (self.answer is not None) != (self.input_kind == "answer")
        ):
            raise ValueError("Current question and answer must match input_kind")
        if self.code_evidence is None and "code_evidence" in self.model_fields_set:
            raise ValueError("Omit code_evidence when it is absent")
        return self


class TurnEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score: Score
    reason: TurnText


class QuestionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1, max_length=120, pattern=r"\S")
    prompt: TurnText
    source_ids: list[UUID] = Field(json_schema_extra={"uniqueItems": True})

    @model_validator(mode="after")
    def check_sources(self) -> Self:
        if len(set(self.source_ids)) != len(self.source_ids):
            raise ValueError("Question sources must be unique")
        return self


class StageTurnResponse(BaseModel):
    """Решение интервьюера, оценка ответа и следующий вопрос."""

    model_config = ConfigDict(extra="forbid")

    decision: Decision
    evaluation: TurnEvaluation | None
    reaction: TurnText | None
    next_question: QuestionProposal | None

    @model_validator(mode="after")
    def check_decision(self) -> Self:
        if (self.next_question is None) != (self.decision == "finish_stage"):
            raise ValueError("Only finish_stage omits the next question")
        return self


def matches_stage_request(
    turn: StageTurnResponse,
    request: StageTurnRequest,
    allowed: list[Decision],
    seen_topics: set[str],
    sources: set[UUID],
) -> bool:
    if turn.decision not in allowed or (turn.evaluation is not None) != (request.input_kind == "answer"):
        return False
    proposal = turn.next_question
    if proposal is None:
        return True
    if not sources.issuperset(proposal.source_ids):
        return False
    if turn.decision == "follow_up":
        return request.current_question is not None and proposal.topic == request.current_question.topic
    return proposal.topic.strip().casefold() not in seen_topics
