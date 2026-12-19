from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.agents.schemas.turn import StageEvidenceSource
from app.models.interview_session import ExperienceLevel
from grillo_contracts.analyst import Report, quotes_match
from grillo_contracts.interview import CodeEvidence, StageHistoryTurn


class ReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    target_position: str
    level: ExperienceLevel
    mode: Literal["standard", "portfolio_defense", "targeted_drill"]
    turns: list[StageHistoryTurn]
    evidence: list[StageEvidenceSource]
    code_evidence: CodeEvidence | None = None

    def matches(self, report: Report) -> bool:
        return (
            self.session_id == report.session_id
            and self.code_evidence == report.code_evidence
            and quotes_match(self.turns, (quote for axis in report.axes for quote in axis.evidence))
        )
