from collections.abc import Iterable
from statistics import mean
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AnyUrl, BaseModel, ConfigDict, Field, model_validator

from grillo_contracts.interview import CodeEvidence, Score, StageHistoryTurn, TurnText


class Quote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer_message_id: UUID
    quote: Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]


class AxisResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axis: Literal["technical_accuracy", "answer_structure", "depth"]
    score: Score | None
    rationale: TurnText
    evidence: list[Quote] = Field(max_length=5)

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        if self.score is not None and not self.evidence:
            raise ValueError("A scored axis requires a quote")
        return self


class SkillScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str
    score: Score


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    rubric_version: str
    summary: TurnText
    axes: list[AxisResult] = Field(min_length=3, max_length=3)
    skill_scores: list[SkillScore]
    next_steps: list[TurnText]
    overall_score: Annotated[float, Field(strict=True, ge=0, le=10)] | None
    strengths: list[TurnText]
    weaknesses: list[TurnText]
    code_evidence: CodeEvidence | None = None

    @model_validator(mode="after")
    def check_scores(self) -> Self:
        scores = [axis.score for axis in self.axes if axis.score is not None]
        if len({axis.axis for axis in self.axes}) != 3:
            raise ValueError("Report must contain one result per axis")
        if self.overall_score != (round(mean(scores), 2) if scores else None):
            raise ValueError("Overall score does not match the axis scores")
        if "code_evidence" in self.model_fields_set and self.code_evidence is None:
            raise ValueError("Omit unavailable code evidence or supply its status")
        return self


def quotes_match(turns: Iterable[StageHistoryTurn], evidence: Iterable[Quote]) -> bool:
    answers = {turn.answer_message_id: turn.answer for turn in turns if turn.answer is not None}
    return all(item.quote in answers.get(item.answer_message_id, "") for item in evidence)


class ReportEvidenceSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: UUID
    source_url: Annotated[AnyUrl, Field(max_length=2048)]
    title: str = Field(min_length=1, max_length=256)
    excerpt: str = Field(min_length=1, max_length=2000)


class ReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    target_position: str
    level: Literal["intern", "junior", "middle", "senior"]
    mode: Literal["standard", "portfolio_defense", "targeted_drill"]
    turns: list[StageHistoryTurn]
    evidence: list[ReportEvidenceSource]
    code_evidence: CodeEvidence | None = None

    def matches(self, report: Report) -> bool:
        return (
            self.session_id == report.session_id
            and self.code_evidence == report.code_evidence
            and quotes_match(self.turns, (quote for axis in report.axes for quote in axis.evidence))
        )


class ChatAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]


class ChatEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: TurnText


class AnalystChatRequest(ChatAsk):
    report: Report
    turns: list[StageHistoryTurn]
    history: list[ChatEntry] = Field(max_length=40)


class AnalystChatAnswer(BaseModel):
    """Ответ аналитика с дословными цитатами из интервью."""

    model_config = ConfigDict(extra="forbid")

    answer: TurnText
    evidence: list[Quote]


class ChatReply(AnalystChatAnswer):
    message_id: UUID


class ChatHistoryEntry(ChatEntry):
    message_id: UUID
    evidence: list[Quote]

    @model_validator(mode="after")
    def check_user_evidence(self) -> Self:
        if self.role == "user" and self.evidence:
            raise ValueError("Only analyst messages can contain citations")
        return self


class History(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[ChatHistoryEntry]
