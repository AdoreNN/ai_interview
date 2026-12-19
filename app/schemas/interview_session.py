import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.interview_session import ExperienceLevel, SessionStatus
from app.schemas.context import Portfolio, Resume
from app.schemas.interview_v2 import JobPointer

LegacySessionStatus = Literal["created", "in_progress", "completed", "cancelled"]


class SessionCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    target_position: str = Field(min_length=1, max_length=160)
    experience_level: ExperienceLevel

    @field_validator("title", "target_position")
    @classmethod
    def trim_non_empty_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value


class SessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    target_position: str
    experience_level: ExperienceLevel
    status: LegacySessionStatus
    has_resume: bool = False
    interview_started: bool = False
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_session(cls, session) -> "SessionResponse":
        result = cls.model_validate(session)
        return result.model_copy(
            update={
                "has_resume": session.resume_context is not None,
                "interview_started": session.interview_state is not None,
            }
        )


class V2SessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, validate_by_name=True)

    session_id: uuid.UUID = Field(validation_alias="id")
    target_position: str
    level: ExperienceLevel = Field(validation_alias="experience_level")
    mode: Literal["standard", "portfolio_defense", "targeted_drill"]
    answer_limit_seconds: int = Field(ge=30, le=600)
    status: SessionStatus
    title: str
    created_at: datetime
    updated_at: datetime
    resume: Resume | None = None
    portfolio: Portfolio | None = None
    resume_job: JobPointer | None = None
    portfolio_job: JobPointer | None = None
    resume_version_id: uuid.UUID | None = None


class V2SessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    target_position: str = Field(min_length=1, max_length=160)
    level: ExperienceLevel
    mode: Literal["standard", "portfolio_defense"]
    answer_limit_seconds: int = Field(strict=True, ge=30, le=600)

    @field_validator("title", "target_position")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        if not value.strip() or "\0" in value:
            raise ValueError("Invalid text")
        return value


class V2SessionsResponse(BaseModel):
    items: list[V2SessionResponse]
    next_cursor: uuid.UUID | None
