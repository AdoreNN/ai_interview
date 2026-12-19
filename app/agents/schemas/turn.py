from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AnyUrl, BaseModel, ConfigDict, Field, model_validator

from app.models.interview_session import ExperienceLevel
from app.schemas.context import EvidenceSource, Resume, SuggestedQuestion
from grillo_contracts import interview

TurnText = interview.TurnText
Score = interview.Score
Count = interview.Count
CodeEvidence = interview.CodeEvidence
StageQuestion = interview.StageQuestion
StageHistoryTurn = interview.StageHistoryTurn
Decision = Literal["new_topic", "follow_up", "finish_stage"]
MAX_FOLLOWUPS = 2


class StageSuggestedQuestion(SuggestedQuestion):
    model_config = ConfigDict(extra="forbid")


class StageResume(Resume):
    model_config = ConfigDict(extra="forbid")

    experience_years: dict[str, Count]
    suggested_questions: list[StageSuggestedQuestion]


class StageEvidenceSource(EvidenceSource):
    model_config = ConfigDict(extra="forbid")

    source_url: Annotated[AnyUrl, Field(max_length=2048)]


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
