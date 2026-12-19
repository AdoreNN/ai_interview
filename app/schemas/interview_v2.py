import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import Error
from grillo_contracts import interview

Stage = interview.Stage
Question = interview.Question
InterviewTurn = interview.InterviewTurn

JobStatus = Literal["queued", "running", "succeeded", "failed"]
JobType = Literal[
    "parse_resume",
    "analyze_portfolio",
    "transcribe",
    "start_interview",
    "advance_interview",
    "finalize_report",
    "make_practice_plan",
]


class UserTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: uuid.UUID
    answer: str = Field(min_length=1, max_length=10_000, pattern=r"\S")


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
    job_type: JobType
    session_id: uuid.UUID
    result: JobResource | None
    error: Error | None


class TranscriptionJobPointer(JobPointer):
    question_id: uuid.UUID


class Transcript(BaseModel):
    transcription_id: uuid.UUID
    question_id: uuid.UUID
    text: str = Field(min_length=1, max_length=10_000)
    language: Literal["ru"] = "ru"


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
