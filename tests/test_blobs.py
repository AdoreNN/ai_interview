import asyncio
import os
import uuid
from hashlib import sha256
from io import BytesIO
from stat import S_IMODE
from time import time

import httpx
import pytest
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

from app import worker
from app.db.session import SessionLocal
from app.models.interview_session import InterviewSession
from app.models.job import Job
from app.services.blobs import BlobUpload, PrivateBlobStore, read_upload
from app.services.jobs import enqueue_job
from tests import test_jobs

session_id = test_jobs.session_id

PDF = BlobUpload("application/pdf", b"%PDF-1.7\nSynthetic fixture")
AUDIO = BlobUpload("audio/webm", b"\x1aE\xdf\xa3fixture")


@pytest.mark.parametrize(
    ("job_type", "limit", "upload"),
    [("parse_resume", 5_000_000, PDF), ("transcribe", 10_000_000, AUDIO)],
)
def test_upload_byte_limits_are_inclusive(job_type, limit, upload):
    def file(size):
        return UploadFile(
            BytesIO(upload.content.ljust(size, b"0")),
            filename="../../ignored",
            headers=Headers({"content-type": f"{upload.mime}; charset=binary"}),
        )

    assert len(asyncio.run(read_upload(file(limit), job_type)).content) == limit
    with pytest.raises(HTTPException) as error:
        asyncio.run(read_upload(file(limit + 1), job_type))
    assert error.value.status_code == 413


@pytest.mark.parametrize(
    ("job_type", "mime", "content"),
    [
        ("parse_resume", PDF.mime, b"<html>not a PDF"),
        ("parse_resume", AUDIO.mime, AUDIO.content),
        ("transcribe", AUDIO.mime, b""),
        ("transcribe", PDF.mime, PDF.content),
    ],
)
def test_upload_rejects_mismatched_mime_and_empty_files(job_type, mime, content):
    file = UploadFile(BytesIO(content), headers=Headers({"content-type": mime}))
    with pytest.raises(HTTPException) as error:
        asyncio.run(read_upload(file, job_type))
    assert error.value.status_code == 422


@pytest.fixture
def store(tmp_path, monkeypatch):
    blobs = PrivateBlobStore(tmp_path / "blobs")
    monkeypatch.setattr(worker, "get_blob_store", lambda: blobs)
    return blobs


def stage_job(store, session_id, *, job_type="parse_resume", upload=PDF, max_attempts=2):
    with SessionLocal() as db:
        job = enqueue_job(
            db, session_id=session_id, job_type=job_type, dedupe_key=str(uuid.uuid4()),
            payload={"input": "fixture"}, max_attempts=max_attempts,
        )
        with store.stage(job, upload):
            db.commit()
        return job.id, store.root / job.payload["blob"]["object_key"]


def test_storage_is_private_and_uses_verified_job_input(client, session_id, store):
    job_id, path = stage_job(store, session_id)
    assert S_IMODE(store.root.stat().st_mode) == 0o700
    assert S_IMODE(path.stat().st_mode) == 0o600
    assert client.get(f"/api/v2/jobs/{job_id}").status_code == 401
    assert client.get(f"/api/v2/blobs/{path.name}").status_code == 404

    def process(lease):
        assert store.read(lease) == PDF
        assert lease.payload["blob"] == {
            "object_key": path.name, "mime": PDF.mime,
            "size_bytes": len(PDF.content), "sha256": sha256(PDF.content).hexdigest(),
        }
        path.write_bytes(b"x" * len(PDF.content))
        with pytest.raises(ValueError, match="integrity"):
            store.read(lease)
        path.write_bytes(PDF.content)

        def publish(db):
            assert path.exists()
            db.get_one(InterviewSession, session_id).title = "Committed result"

        return worker.JobOutput({"id": "result"}, publish, lambda *_: True)

    delete = store.delete

    def after_commit(job_id, key):
        with SessionLocal() as db:
            assert db.get_one(Job, job_id).status == "succeeded"
            assert db.get_one(InterviewSession, session_id).title == "Committed result"
        delete(job_id, key)

    store.delete = after_commit
    assert worker.process_one({"parse_resume": process})
    assert not path.exists()
    delete(job_id, path.name)


def test_retry_keeps_audio_and_terminal_failure_deletes_it(session_id, store):
    job_id, path = stage_job(store, session_id, job_type="transcribe", upload=AUDIO)

    def process(lease):
        assert store.read(lease) == AUDIO
        raise httpx.ReadTimeout("Temporary failure")

    handlers = {"transcribe": process}
    assert worker.process_one(handlers)
    assert path.exists()
    with SessionLocal.begin() as db:
        job = db.get_one(Job, job_id)
        assert job.status == "queued"
        job.available_at = test_jobs.EARLIER
    assert worker.process_one(handlers)
    assert not path.exists()
    with SessionLocal() as db:
        assert db.get_one(Job, job_id).status == "failed"


def test_failed_publication_does_not_delete_input(session_id, store):
    job_id, path = stage_job(store, session_id)

    def process(_lease):
        def publish(_db):
            raise RuntimeError("Publication failed")

        return worker.JobOutput({"id": "result"}, publish, lambda *_: True)

    with pytest.raises(RuntimeError, match="Publication failed"):
        worker.process_one({"parse_resume": process})
    with SessionLocal() as db:
        assert db.get_one(Job, job_id).status == "running"
    assert path.exists()


def test_expired_last_lease_deletes_only_after_terminal_commit(session_id, store):
    job_id, path = stage_job(store, session_id, max_attempts=1)
    with SessionLocal.begin() as db:
        job = db.get_one(Job, job_id)
        job.status = "running"
        job.attempts = 1
        job.lease_token = uuid.uuid4()
        job.lease_expires_at = test_jobs.EARLIER

    def unexpected(_lease):
        pytest.fail("The attempt budget is exhausted")

    assert not worker.process_one({"parse_resume": unexpected})
    assert not path.exists()
    with SessionLocal() as db:
        assert db.get_one(Job, job_id).status == "failed"


def test_ttl_removes_orphans_and_missed_deletes_without_losing_live_inputs(session_id, store):
    live, live_path = stage_job(store, session_id)
    terminal, terminal_path = stage_job(store, session_id)
    recent = store.root / f"{uuid.uuid4()}.{uuid.uuid4()}"
    orphan = store.root / f"{uuid.uuid4()}.{uuid.uuid4()}"
    unbound = store.root / f"{live}.{uuid.uuid4()}"
    cutoff = time() - 60
    for path in (orphan, recent, unbound):
        path.write_bytes(PDF.content)
    for path in (orphan, unbound, terminal_path, live_path):
        os.utime(path, (cutoff - 1, cutoff - 1))
    with SessionLocal.begin() as db:
        job = db.get_one(Job, terminal)
        job.status = "succeeded"
        job.result = {"id": "committed"}
    with SessionLocal() as db:
        store.prune(db, cutoff=cutoff)
        assert db.get_one(Job, terminal).result == {"id": "committed"}
    assert set(store.root.iterdir()) == {live_path, recent}


def test_ttl_cannot_remove_a_file_while_its_transaction_is_staged(session_id, store):
    with SessionLocal() as db:
        job = enqueue_job(
            db, session_id=session_id, job_type="parse_resume", dedupe_key="in-flight", payload={},
        )
        with store.stage(job, PDF):
            with SessionLocal() as cleanup_db:
                store.prune(cleanup_db, cutoff=time() + 1)
            path = store.root / job.payload["blob"]["object_key"]
            assert path.exists()
            db.commit()
        with store.stage(job, PDF):
            db.commit()
        assert list(store.root.iterdir()) == [path]
