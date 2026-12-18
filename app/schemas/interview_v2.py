import uuid
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.core.errors import Error

Stage = Literal["hr", "tech", "manager"]
JobStatus = Literal["queued", "running", "succeeded", "failed"]


class UserTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: uuid.UUID
    answer: str = Field(min_length=1, max_length=10_000, pattern=r"\S")


class Question(BaseModel):
    question_id: uuid.UUID
    stage: Stage
    topic: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=10_000)
    source_ids: list[uuid.UUID]
    opened_at: AwareDatetime
    deadline_at: AwareDatetime


class InterviewTurn(BaseModel):
    question: Question
    response_kind: Literal["answer", "timeout"]
    answer_message_id: uuid.UUID | None = None
    answer: str | None = None
    score: int | None = Field(default=None, ge=0, le=10)
    reason: str | None = None
    reaction: str | None = None


class StageProgress(BaseModel):
    stage: Stage
    topics_done: int = Field(ge=0)
    topics_total: int = Field(ge=0)
    status: Literal["upcoming", "current", "done"]


class JobPointer(BaseModel):
    model_config = ConfigDict(from_attributes=True, validate_by_name=True)

    job_id: uuid.UUID = Field(validation_alias="id")
    status: JobStatus


class JobResource(BaseModel):
    resource_type: Literal["session", "interview", "report", "transcription", "practice_plan"]
    resource_id: uuid.UUID
    href: str = Field(pattern=r"^/api/v2/")


class JobResponse(JobPointer):
    job_type: Literal[
        "parse_resume",
        "analyze_portfolio",
        "transcribe",
        "start_interview",
        "advance_interview",
        "finalize_report",
        "make_practice_plan",
    ]
    session_id: uuid.UUID
    result: JobResource | None
    error: Error | None


class TranscriptionJobPointer(JobPointer):
    question_id: uuid.UUID


class Interview(BaseModel):
    session_id: uuid.UUID
    revision: int = Field(ge=0)
    status: Literal["created", "in_progress", "completed", "cancelled", "failed"]
    question: Question | None = None
    turns: list[InterviewTurn] = Field(default_factory=list)
    stages: list[StageProgress] = Field(default_factory=list)
    progress_percent: int = Field(default=0, ge=0, le=100)
    report_status: Literal["not_requested", "pending", "ready", "failed"] = "not_requested"
    report_job_id: uuid.UUID | None = None
    turn_job: JobPointer | None = None
    transcription_job: TranscriptionJobPointer | None = None
