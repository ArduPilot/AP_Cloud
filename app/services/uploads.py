"""Resumable upload sessions (tus 1.0)."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import re
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import UploadSession, utcnow

SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# In-process incremental hashers: upload id -> (hasher, bytes hashed). Rebuilt from the
# staged file if missing (e.g. after a restart), so correctness never depends on them.
_hashers: dict[str, tuple] = {}
_locks: dict[str, asyncio.Lock] = {}


def parse_metadata(header: str) -> dict[str, str]:
    """The Upload-Metadata header: comma-separated ``key base64(value)`` pairs (the value may be left out)."""
    out: dict[str, str] = {}
    for item in header.split(","):
        item = item.strip()
        if not item:
            continue
        key, _, value = item.partition(" ")
        if key in out:
            raise ValueError(f"{key} is given twice")
        value = value.strip()
        try:
            out[key] = base64.b64decode(value + "=" * (-len(value) % 4), validate=True).decode() if value else ""
        except (binascii.Error, UnicodeDecodeError):
            raise ValueError(f"the value of {key} is not base64 text")
    return out


CHECKSUM_ALGORITHMS = {"sha1": 20, "sha256": 32}  # tus 1.0 requires every checksum server to take sha1


def parse_checksum(header: str) -> tuple[str, bytes] | None:
    """The Upload-Checksum header (``<algorithm> <base64>``) as (algorithm, expected digest), or None if absent."""
    if not header.strip():
        return None
    algorithm, _, value = header.strip().partition(" ")
    algorithm = algorithm.lower()
    if algorithm not in CHECKSUM_ALGORITHMS:
        raise ValueError(f"unsupported algorithm (use one of: {', '.join(CHECKSUM_ALGORITHMS)})")
    try:
        digest = base64.b64decode(value.strip(), validate=True)
    except binascii.Error:
        raise ValueError("the digest is not base64")
    if len(digest) != CHECKSUM_ALGORITHMS[algorithm]:
        raise ValueError("the digest has the wrong length")
    return algorithm, digest


def format_metadata(path: str, sha256: str, meta: dict) -> str:
    """An Upload-Metadata header for a session, rebuilt from what was stored when it was created."""
    folder, _, name = path.rpartition("/")
    items = {"folder": folder, "filename": name, **({"sha256": sha256} if sha256 else {}), **meta}
    # a key with no value is written as the bare key (a trailing space is not valid in a header value)
    return ",".join(f"{k} {base64.b64encode(str(v).encode()).decode()}" if str(v) else k for k, v in items.items())


def part_path(settings: Settings, upload_id: str) -> Path:
    return settings.staging_dir / f"{upload_id}.part"


def lock_for(upload_id: str) -> asyncio.Lock:
    return _locks.setdefault(upload_id, asyncio.Lock())


def hasher_at(settings: Settings, upload_id: str, offset: int):
    """Return a hasher that has consumed exactly ``offset`` bytes of the staged file."""
    h, n = _hashers.get(upload_id, (None, -1))
    if h is not None and n == offset:
        return h
    h = hashlib.sha256()
    remaining = offset
    with open(part_path(settings, upload_id), "rb") as f:
        while remaining:
            chunk = f.read(min(1 << 20, remaining))
            if not chunk:
                raise ValueError("the staged file is shorter than the stored offset")
            h.update(chunk)
            remaining -= len(chunk)
    return h


def remember_hasher(upload_id: str, h, offset: int) -> None:
    _hashers[upload_id] = (h, offset)


def drop_session(db: Session, settings: Settings, upload: UploadSession) -> None:
    part_path(settings, upload.id).unlink(missing_ok=True)
    _hashers.pop(upload.id, None)
    db.delete(upload)
    db.commit()
    _locks.pop(upload.id, None)  # after the row is gone, so a request that starts now finds no session


def expire_session(db: Session, settings: Settings, upload_id: str) -> bool:
    """Delete one expired session, only if it is still expired when the row is deleted. A write in progress (in this
    process or another, such as the worker) refreshes ``updated_at`` first, so it is never cut from under; True if
    the session was removed."""
    cutoff = utcnow() - timedelta(hours=settings.upload_expiry_hours)
    removed = db.execute(delete(UploadSession).where(UploadSession.id == upload_id,
                                                      UploadSession.updated_at < cutoff)).rowcount
    db.commit()
    if removed:
        part_path(settings, upload_id).unlink(missing_ok=True)
        _hashers.pop(upload_id, None)
        _locks.pop(upload_id, None)
    return bool(removed)


def touch_session(db: Session, upload_id: str) -> bool:
    """Mark a session as in use. False if it is gone (expired or deleted) in the meantime."""
    touched = db.execute(update(UploadSession).where(UploadSession.id == upload_id).values(updated_at=utcnow())).rowcount
    db.commit()
    return bool(touched)


def is_expired(upload: UploadSession, settings: Settings) -> bool:
    return upload.updated_at < utcnow() - timedelta(hours=settings.upload_expiry_hours)


def cleanup_expired(session_factory: sessionmaker, settings: Settings) -> int:
    cutoff = utcnow() - timedelta(hours=settings.upload_expiry_hours)
    n = 0
    with session_factory() as db:
        for upload_id in db.scalars(select(UploadSession.id).where(UploadSession.updated_at < cutoff)).all():
            if expire_session(db, settings, upload_id):
                n += 1
    # staging files with no session: only those untouched for an hour, so one belonging to an upload created a moment
    # ago (its row may have been committed after the list of live ids was read) is never taken
    if settings.staging_dir.is_dir():
        old = [p for p in settings.staging_dir.glob("*.part") if time.time() - p.stat().st_mtime > 3600]
        with session_factory() as db:
            live = {u for u in db.scalars(select(UploadSession.id))}
        for p in old:
            if p.stem not in live:
                p.unlink(missing_ok=True)
    return n
