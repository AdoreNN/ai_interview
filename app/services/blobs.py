import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from fcntl import LOCK_EX, LOCK_NB, flock
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from stat import S_ISREG

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.job import Job
from app.services.jobs import JobLease

MAX_BYTES = {"parse_resume": 5_000_000, "transcribe": 10_000_000}
MIME_TYPES = {
    "parse_resume": {"application/pdf"},
    "transcribe": {"audio/webm", "audio/ogg", "audio/mp4", "audio/wav"},
}
ORPHAN_TTL_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class BlobUpload:
    mime: str
    content: bytes

    @cached_property
    def sha256(self) -> str:
        return sha256(self.content).hexdigest()


def _validate(job_type: str, upload: BlobUpload) -> None:
    content = upload.content
    if len(content) > MAX_BYTES[job_type]:
        raise HTTPException(413, "File is too large")
    # shortcut: check container headers here, validate streams in the parser.
    signatures = {
        "application/pdf": content.startswith(b"%PDF-"),
        "audio/webm": content.startswith(b"\x1a\x45\xdf\xa3"),
        "audio/ogg": content.startswith(b"OggS\x00"),
        "audio/mp4": len(content) >= 16 and content[4:8] == b"ftyp",
        "audio/wav": content.startswith(b"RIFF") and content[8:12] == b"WAVE",
    }
    if upload.mime not in MIME_TYPES[job_type] or not signatures[upload.mime]:
        raise HTTPException(422, "File does not match an allowed MIME type")


async def read_upload(file: UploadFile, job_type: str) -> BlobUpload:
    mime = (file.content_type or "").split(";", 1)[0].strip().lower()
    upload = BlobUpload(mime, await file.read(MAX_BYTES[job_type] + 1))
    _validate(job_type, upload)
    return upload


def _job_id(object_key: str) -> uuid.UUID:
    job, _, nonce = object_key.partition(".")
    job_id = uuid.UUID(job)
    if object_key != f"{job_id}.{uuid.UUID(nonce)}":
        raise ValueError("Invalid object key")
    return job_id


class PrivateBlobStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    @contextmanager
    def stage(self, job: Job, upload: BlobUpload) -> Iterator[None]:
        """Publish the job transaction inside this block, after staging its input."""
        _validate(job.job_type, upload)
        metadata = {
            "mime": upload.mime,
            "size_bytes": len(upload.content),
            "sha256": upload.sha256,
        }
        existing = job.payload.get("blob")
        if isinstance(existing, dict) and all(existing.get(name) == value for name, value in metadata.items()):
            yield
            return
        if existing is not None or job.id is None or job.status != "queued":
            raise ValueError("This job cannot accept a new file")

        object_key = f"{job.id}.{uuid.uuid4()}"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.root / object_key
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as file:
            # Keep TTL cleanup out until the PostgreSQL transaction is visible.
            flock(file, LOCK_EX)
            file.write(upload.content)
            file.flush()
            os.fsync(file.fileno())
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            job.payload = {**job.payload, "blob": {**metadata, "object_key": object_key}}
            yield

    def read(self, lease: JobLease) -> BlobUpload:
        metadata = lease.payload.get("blob")
        if (
            lease.job_type not in MAX_BYTES or not isinstance(metadata, dict)
            or not isinstance(metadata.get("object_key"), str)
            or _job_id(metadata["object_key"]) != lease.job_id
            or not isinstance(metadata.get("mime"), str)
            or metadata.get("mime") not in MIME_TYPES[lease.job_type]
        ):
            raise ValueError("Invalid job file metadata")
        fd = os.open(self.root / metadata["object_key"], os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as file:
            content = file.read(MAX_BYTES[lease.job_type] + 1)
        upload = BlobUpload(metadata["mime"], content)
        if (
            len(content) > MAX_BYTES[lease.job_type]
            or len(content) != metadata.get("size_bytes")
            or upload.sha256 != metadata.get("sha256")
        ):
            raise ValueError("Job file failed its integrity check")
        return upload

    def delete(self, job_id: uuid.UUID, object_key: str) -> None:
        if _job_id(object_key) != job_id:
            raise ValueError("File belongs to a different job")
        (self.root / object_key).unlink(missing_ok=True)

    def prune(self, db: Session, *, cutoff: float) -> None:
        if not self.root.exists():
            return
        for path in self.root.iterdir():
            try:
                job_id = _job_id(path.name)
            except ValueError:
                continue
            try:
                info = path.stat(follow_symlinks=False)
                if not S_ISREG(info.st_mode) or info.st_mtime >= cutoff:
                    continue
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as file:
                    flock(file, LOCK_EX | LOCK_NB)
                    status = db.scalar(select(Job.status).where(
                        Job.id == job_id,
                        Job.payload["blob"]["object_key"].as_string() == path.name,
                    ))
                    if status not in ("queued", "running"):
                        self.delete(job_id, path.name)
            except (FileNotFoundError, BlockingIOError):
                continue


def get_blob_store() -> PrivateBlobStore:
    return PrivateBlobStore(get_settings().blob_root)
