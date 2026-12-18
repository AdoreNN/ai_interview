import uuid
from typing import get_args

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.api.dependencies import DbSession, V2User
from app.core.errors import error_responses
from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.schemas.interview_v2 import JobResponse, JobType

router = APIRouter(prefix="/api/v2/jobs", tags=["jobs"])


@router.get("/{job_id}", operation_id="getJob", responses=error_responses(401, 404))
def get_job(job_id: uuid.UUID, db: DbSession, user: V2User) -> JobResponse:
    job = db.scalar(
        select(Job)
        .join(InterviewSession)
        .where(
            Job.id == job_id,
            InterviewSession.user_id == user.id,
            InterviewSession.api_version == 2,
            Job.job_type.in_(get_args(JobType)),
        )
    )
    if job is None:
        raise HTTPException(404, "Job not found")
    return JobResponse.model_validate(job)
