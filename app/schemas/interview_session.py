from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.interview_session import ExperienceLevel, SessionStatus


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
    status: SessionStatus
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
    model_config = ConfigDict(from_attributes=True)

    session_id: uuid.UUID = Field(validation_alias="id")
    target_position: str
    level: ExperienceLevel = Field(validation_alias="experience_level")
    mode: Literal["standard", "portfolio_defense", "targeted_drill"]
    answer_limit_seconds: int = Field(ge=30, le=600)
    status: SessionStatus
    title: str
    created_at: datetime
    updated_at: datetime
    resume: None = None
    portfolio: None = None
    resume_job: None = None
    portfolio_job: None = None
    resume_version_id: None = None
