import uuid

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from app.api.dependencies import (
    DbSession,
    EmptyBody,
    LockedSession,
    MutationKey,
    V2User,
)
from app.core.errors import error_responses
from app.schemas.interview_v2 import JobResponse
from app.schemas.report import Report
from app.services.interview_state import current_interview, report_status
from app.services.interviews_v2 import mutate_interview
from app.services.reports import report_job, retry_report
from app.services.sessions import get_interview_session

router = APIRouter(prefix="/api/v2/sessions/{session_id}/report", tags=["analysis"])


@router.get(
    "",
    operation_id="getReport",
    response_model=Report,
    response_model_exclude_unset=True,
    responses={202: {"model": JobResponse}, **error_responses(401, 404, 409)},
)
def get_report(session_id: uuid.UUID, db: DbSession, user: V2User) -> Report | JSONResponse:
    session = get_interview_session(db, user, session_id, api_version=2)
    job = report_job(db, current_interview(db, session))
    status = report_status(job)
    if status == "pending":
        return JSONResponse(JobResponse.model_validate(job).model_dump(mode="json"), status_code=202)
    if status == "ready" and job.result is not None:
        return Report.model_validate(job.result["report"])
    raise HTTPException(
        409, "The report must be rebuilt",
        headers={"Link": f'</api/v2/jobs/{job.id}>; rel="related"'},
    )


@router.post(
    "/retry", operation_id="retryReport", status_code=202, responses=error_responses(401, 404, 409, 422),
)
def retry(_: EmptyBody, db: DbSession, session: LockedSession, key: MutationKey) -> JobResponse:
    result = mutate_interview(db, session, "retry_report", key, JobResponse, lambda: retry_report(db, session))
    db.commit()
    return result
