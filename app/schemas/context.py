import uuid
from typing import Annotated, Literal

from pydantic import AnyUrl, BaseModel, ConfigDict, Field, field_validator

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


RepositoryUrl = Annotated[str, Field(pattern=r"^https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}/?$")]


class PortfolioRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    repository_urls: list[RepositoryUrl] = Field(min_length=1, max_length=3)
    consent: Literal[True]

    @field_validator("consent", mode="before")
    @classmethod
    def require_consent(cls, value: object) -> object:
        if value is not True:
            raise ValueError("Explicit consent is required")
        return value

    @field_validator("repository_urls")
    @classmethod
    def normalize_urls(cls, urls: list[str]) -> list[str]:
        normalized = [url.rstrip("/").lower() for url in urls]
        if len(set(normalized)) != len(urls) or any(url.rsplit("/", 1)[-1] in (".", "..") for url in normalized):
            raise ValueError("Provide distinct GitHub repository URLs")
        return normalized
