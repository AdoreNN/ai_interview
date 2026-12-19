from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Stage = Literal["hr", "tech", "manager"]
TurnText = Annotated[str, Field(min_length=1, max_length=10_000, pattern=r"\S")]
Score = Annotated[int, Field(strict=True, ge=0, le=10)]
Count = Annotated[int, Field(strict=True, ge=0)]


class Question(BaseModel):
    question_id: UUID
    stage: Stage
    topic: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=10_000)
    source_ids: list[UUID]
    opened_at: AwareDatetime
    deadline_at: AwareDatetime


class InterviewTurn(BaseModel):
    question: Question
    response_kind: Literal["answer", "timeout"]
    answer_message_id: UUID | None = None
    answer: str | None = None
    score: int | None = Field(default=None, ge=0, le=10)
    reason: str | None = None
    reaction: str | None = None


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
