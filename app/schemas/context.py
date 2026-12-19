import uuid
from typing import Annotated, Literal

from pydantic import AnyUrl, BaseModel, ConfigDict, Field

from app.schemas.interview_v2 import Stage


class SuggestedQuestion(BaseModel):
    stage: Stage
    topic: str
    prompt: str = Field(min_length=1, max_length=10_000)


class Resume(BaseModel):
    skills: list[str]
    experience_years: dict[str, Annotated[int, Field(ge=0)]]
    suggested_questions: list[SuggestedQuestion]


class ResumeFragment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fragment_id: uuid.UUID
    page: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=10_000)


class ResumeParseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resume: Resume
    fragments: list[ResumeFragment]


class EvidenceSource(BaseModel):
    evidence_id: uuid.UUID
    source_url: AnyUrl
    title: str = Field(min_length=1, max_length=256)
    excerpt: str = Field(min_length=1, max_length=2000)


class PortfolioSource(BaseModel):
    repository_url: str = Field(pattern=r"^https://")
    status: Literal["ready", "unavailable", "failed"]
    evidence_ids: list[uuid.UUID]
    reason: Literal["not_found", "not_public", "missing_readme", "provider_unavailable"] | None


class Portfolio(BaseModel):
    evidence: list[EvidenceSource] = Field(max_length=20)
    topics: list[str]
    sources: list[PortfolioSource] = Field(min_length=1, max_length=3)
