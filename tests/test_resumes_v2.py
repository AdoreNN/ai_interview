import uuid
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import func, select

from app import worker
from app.db.session import SessionLocal
from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.services.blobs import MAX_BYTES
from grillo_service_auth import require_service
from tests.test_auth_v2 import FIXTURES, check_error
from tests.test_interviews_v2 import START_KEY, post
from tests.test_interviews_v2 import owner as owner  # noqa: PLC0414
from tests.test_interviews_v2 import session_id as session_id  # noqa: PLC0414
from tests.test_jobs import EARLIER
from tests.test_sessions_v2 import sign_up

PDF = b"%PDF-1.7\nSynthetic resume"
KEY = "test-resume-upload"


@pytest.fixture
def blob_root(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.blobs.get_settings", lambda: SimpleNamespace(blob_root=tmp_path))
    return tmp_path


def upload(client, sid, headers, *, key=KEY, content=PDF, mime="application/pdf", **fields):
    return client.post(
        f"/api/v2/sessions/{sid}/resume", headers={**headers, "Idempotency-Key": key},
        files={"file": ("private filename.pdf", content, mime)}, data=fields,
    )


@pytest.fixture
def accepted_resume(client, owner, session_id, blob_root):
    retain_text = str(FIXTURES["candidate-pdf"]["retain_text"]).lower()
    queued = upload(client, session_id, owner, retain_text=retain_text)
    assert queued.status_code == 202, queued.text
    original = queued.json()
    assert original == {**FIXTURES["uploadResume-queued"], "job_id": original["job_id"], "session_id": str(session_id)}
    assert upload(client, session_id, owner, retain_text=retain_text).json() == original
    check_error(upload(client, session_id, owner), 409, "conflict")
    check_error(upload(client, session_id, owner, content=PDF + b" another", retain_text=retain_text), 409, "conflict")
    check_error(post(client, owner, session_id, "start", START_KEY), 409, "conflict")
    assert len(list(blob_root.iterdir())) == 1
    return original, retain_text


def test_upload_publishes_only_latest_resume_and_deletes_files_after_commit(
    client, owner, session_id, blob_root, monkeypatch, accepted_resume,
):
    original, retain_text = accepted_resume
    url = f"/api/v2/sessions/{session_id}"
    new = {}
    deleted = []
    delete = worker._delete_blob

    def delete_after_commit(job_id, payload):
        assert (blob_root / payload["blob"]["object_key"]).is_file()
        with SessionLocal() as db:
            deleted.append(db.get_one(Job, job_id).status)
            if deleted[-1] == "succeeded":
                assert db.get_one(InterviewSession, session_id).resume_context["resume_version_id"] == str(job_id)
        delete(job_id, payload)

    def parse(endpoint, *, headers, files, timeout):
        scheme, token = headers["Authorization"].split(" ", 1)
        require_service("context")(HTTPAuthorizationCredentials(scheme=scheme, credentials=token))
        assert endpoint.endswith("/internal/v2/resumes/parse") and timeout > 0
        assert set(files) == set(FIXTURES["resume-multipart-fields"])
        result = deepcopy(FIXTURES["resume-parse"])
        if not new:
            running = client.get(url, headers=owner).json()
            assert running.keys() == FIXTURES["context-recovery"].keys()
            assert running["resume_job"] == {"job_id": original["job_id"], "status": "running"}
            assert running["resume"] is running["resume_version_id"] is None
            assert files["file"] == ("resume.pdf", PDF, "application/pdf")
            newer = upload(client, session_id, owner, key="latest-resume", content=PDF + b" newer")
            assert newer.status_code == 202
            new.update(newer.json())
            assert worker.process_one()
            result["resume"]["skills"] = ["Obsolete"]
        else:
            assert files["file"] == ("resume.pdf", PDF + b" newer", "application/pdf")
        return httpx.Response(200, json=result, request=httpx.Request("POST", endpoint))

    monkeypatch.setattr(worker, "_delete_blob", delete_after_commit)
    monkeypatch.setattr("app.services.resume_parser.httpx.post", parse)
    assert worker.process_one()
    assert deleted == ["succeeded", "failed"]
    assert not list(blob_root.iterdir())
    ready = client.get(url, headers=owner).json()
    expected = FIXTURES["resume-parse"]["resume"]
    assert ready["resume"] == expected and ready["resume_version_id"] == new["job_id"]
    assert ready["resume_job"] == {"job_id": new["job_id"], "status": "succeeded"}
    done = client.get(f"/api/v2/jobs/{new['job_id']}", headers=owner).json()
    assert done == {
        **new, "status": "succeeded",
        "result": {"resource_type": "session", "resource_id": str(session_id), "href": url},
    }
    obsolete = client.get(f"/api/v2/jobs/{original['job_id']}", headers=owner).json()
    assert obsolete["status"] == "failed" and obsolete["error"]["code"] == "conflict"
    assert post(client, owner, session_id, "start", START_KEY).status_code == 202
    check_error(upload(client, session_id, owner, key="after-start"), 409, "conflict")
    assert upload(client, session_id, owner, retain_text=retain_text).json() == original
    with SessionLocal() as db:
        state = db.get_one(InterviewSession, session_id).resume_context
        assert state["resume_upload_version"] == 2
        start = db.scalar(select(Job).where(Job.job_type == "start_interview"))
        assert start.payload["context"] == {"resume": expected}


def test_upload_rejects_unauthorized_and_invalid_multipart(client, owner, session_id, blob_root):
    other = sign_up(client, "resume-outsider@example.com")
    check_error(upload(client, session_id, {}), 401, "unauthenticated")
    check_error(upload(client, session_id, other), 404, "not_found")
    check_error(upload(client, session_id, owner, key="short"), 422, "invalid_request")
    check_error(upload(client, session_id, owner, mime="text/plain"), 422, "invalid_request")
    check_error(upload(client, session_id, owner, content=b"not PDF"), 422, "invalid_request")
    check_error(upload(client, session_id, owner, retain_text="yes"), 422, "invalid_request")
    check_error(upload(client, session_id, owner, unexpected="value"), 422, "invalid_request")
    too_large = PDF.ljust(MAX_BYTES["parse_resume"] + 1, b" ")
    check_error(upload(client, session_id, owner, content=too_large), 413, "invalid_request")
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Job)) == 0
        assert db.get_one(InterviewSession, session_id).resume_context is None
    assert not list(blob_root.iterdir())


def test_resume_parser_failure_retries_without_losing_pdf(client, owner, session_id, blob_root, monkeypatch):
    queued = upload(client, session_id, owner).json()
    job_url = f"/api/v2/jobs/{queued['job_id']}"
    codes = iter([503, 422])

    def parse(endpoint, **_):
        return httpx.Response(next(codes), json={"detail": "private parser input"}, request=httpx.Request("POST", endpoint))

    monkeypatch.setattr("app.services.resume_parser.httpx.post", parse)
    assert worker.process_one()
    assert len(list(blob_root.iterdir())) == 1
    assert client.get(job_url, headers=owner).json() == queued
    with SessionLocal.begin() as db:
        db.get_one(Job, uuid.UUID(queued["job_id"])).available_at = EARLIER
    assert worker.process_one()
    assert not list(blob_root.iterdir())
    failed = client.get(job_url, headers=owner).json()
    assert failed["status"] == "failed" and failed["error"]["code"] == "invalid_request"
    assert "private parser input" not in failed["error"]["message"]
    state = client.get(f"/api/v2/sessions/{session_id}", headers=owner).json()
    assert state["resume_job"] == {"job_id": queued["job_id"], "status": "failed"}
    assert state["resume"] is state["resume_version_id"] is None
