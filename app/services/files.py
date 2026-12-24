"""Logical paths, file ingestion and job enqueueing. Shared by the upload API and the worker."""
from __future__ import annotations

import hashlib
import re
import logging
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import File, Flight, Job, Vehicle, utcnow
from app.processors.registry import Registry
from app.storage import Storage
from app.storage.base import new_storage_key


class PathError(ValueError):
    pass


KIND_BY_SUFFIX = {
    ".bin": "bin", ".log": "bin", ".tlog": "tlog",
    ".mp4": "video", ".mov": "video", ".ts": "video", ".mkv": "video", ".m4v": "video",
    ".jpg": "photo", ".jpeg": "photo", ".png": "photo", ".dng": "photo", ".tif": "photo", ".tiff": "photo",
    ".ply": "artifact", ".spz": "artifact", ".parquet": "artifact", ".json": "other",
}


def kind_for(name: str) -> str:
    return KIND_BY_SUFFIX.get(PurePosixPath(name).suffix.lower(), "other")


def validate_path(folder: str, name: str, settings: Settings) -> str:
    """Return the logical path ``folder/name`` or raise PathError."""
    if "\\" in folder or "\\" in name or "/" in name or not name.strip() or not folder:
        raise PathError("invalid folder or file name")
    parts = folder.split("/")
    if len(parts) > settings.max_folder_depth:
        raise PathError("folder nesting too deep")
    for part in (*parts, name):
        if part in ("", ".", "..") or part.startswith(".") or part != part.strip():
            raise PathError("invalid folder or file name")
        if any(ord(c) < 32 or ord(c) == 127 for c in part) or len(part.encode()) > 255 or len(part) > 128:
            raise PathError("invalid folder or file name")
    if len(folder) + len(name) + 1 > 1000:
        raise PathError("path too long")
    return "/".join([*parts, name])


def suffix_path(path: str, sha256: str, extra: str | None = None) -> str:
    p = PurePosixPath(path)
    s = f"~{sha256[:8]}" + (f"-{extra}" if extra else "")
    return str(p.with_name(f"{p.stem}{s}{p.suffix}"))


def find_file(db: Session, vehicle_id: int, path: str) -> File | None:
    return db.scalar(select(File).where(File.vehicle_id == vehicle_id, File.path == path))


def find_stored(db: Session, vehicle_id: int, path: str, sha256: str | None) -> File | None:
    """The file stored for an upload of ``path``. Without ``sha256`` that is the file at ``path``. With it, the file
    with that content stored for this upload: at ``path``, or, when different content already held that name, at the
    ``~hash`` name the conflict policy chose (see unique_path). A ``~hash`` name that someone uploaded directly, with
    nothing in the way at ``path``, is not a match."""
    f = find_file(db, vehicle_id, path)
    if sha256 is None or (f is not None and f.sha256 == sha256):
        return f
    if f is None:
        return None  # a conflict name exists only because something else held this one
    exact = suffix_path(path, sha256)
    extra = re.compile("[0-9a-f]{6}".join(re.escape(x) for x in suffix_path(path, sha256, "\x00").split("\x00")))  # NUL never occurs in a path
    for g in db.scalars(select(File).where(File.vehicle_id == vehicle_id, File.sha256 == sha256)):
        if g.path == exact or extra.fullmatch(g.path):
            return g
    return f


def unique_path(db: Session, vehicle_id: int, path: str, sha256: str) -> str:
    """Conflict policy: keep both. New content gets a ``~<hash8>`` suffix."""
    candidate = suffix_path(path, sha256)
    while find_file(db, vehicle_id, candidate):
        candidate = suffix_path(path, sha256, uuid.uuid4().hex[:6])
    return candidate


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def enqueue_jobs(db: Session, file: File, registry: Registry | None, settings: Settings) -> list[Job]:
    """Queue every matching processor. Never runs a processor on its own outputs; depth-limited."""
    if registry is None or file.chain_depth > settings.max_chain_depth or file.meta.get("role") == "thumbnail":
        return []
    jobs = []
    for proc in registry.matching(file.name):
        if file.processor_name == proc.name:
            continue
        exists = db.scalar(select(Job).where(
            Job.vehicle_id == file.vehicle_id, Job.input_sha256 == file.sha256,
            Job.processor == proc.name, Job.processor_hash == proc.hash))
        if exists:
            continue
        job = Job(file_id=file.id, vehicle_id=file.vehicle_id, input_sha256=file.sha256,
                  processor=proc.name, processor_hash=proc.hash, job_class=proc.job_class,
                  depth=file.chain_depth)
        try:
            with db.begin_nested():
                db.add(job)
                db.flush()
        except IntegrityError:
            continue
        jobs.append(job)
    return jobs


def ingest_path(db: Session, storage: Storage, settings: Settings, registry: Registry | None, *,
                vehicle: Vehicle, path: str, src: Path, size: int, sha256: str, uploader: str,
                metadata: dict | None = None, move: bool = True, parent_ids: list | None = None,
                processor_name: str | None = None, processor_hash: str | None = None,
                chain_depth: int = 0, flight_id: int | None = None, kind: str | None = None,
                replace: bool = False) -> tuple[File, bool]:
    """Store ``src`` and create the File row.

    Returns ``(file, created)``.  If ``path`` already holds identical content the
    existing File is returned (no-op).  If it holds different content: with
    ``replace`` the row is updated in place (derived outputs); otherwise both are
    kept and the new file gets a ``~hash`` suffix.
    """
    existing = find_file(db, vehicle.id, path)
    if existing and existing.sha256 == sha256:
        if move:
            Path(src).unlink(missing_ok=True)
        return existing, False
    if existing and not replace:  # the same content may already be kept under a conflict name
        kept = find_stored(db, vehicle.id, path, sha256)
        if kept is not None and kept.sha256 == sha256:
            if move:
                Path(src).unlink(missing_ok=True)
            return kept, False
    if existing and replace:
        old_key = existing.storage_key
        key = new_storage_key()
        storage.put_path(key, src, move=move)
        try:
            existing.storage_key, existing.size, existing.sha256 = key, size, sha256
            existing.meta = metadata or {}
            existing.processor_hash, existing.parent_ids = processor_hash, parent_ids
            if flight_id is not None:
                existing.flight_id = flight_id
            db.flush()
            enqueue_jobs(db, existing, registry, settings)  # whatever consumes this file now sees new content
        except BaseException:
            _undo_put(storage, key, src, move)
            raise
        # the old bytes go only once the new row is committed: a rollback must find them still there
        db.info.setdefault("purge_after_commit", []).append((storage, old_key))
        return existing, True
    if existing:
        path = unique_path(db, vehicle.id, path, sha256)
    key = new_storage_key()
    storage.put_path(key, src, move=move)
    try:
        f = File(vehicle_id=vehicle.id, flight_id=flight_id, path=path, kind=kind or kind_for(path),
                 size=size, sha256=sha256, storage_key=key, uploader=uploader, meta=metadata or {},
                 parent_ids=parent_ids, processor_name=processor_name, processor_hash=processor_hash,
                 chain_depth=chain_depth)
        db.add(f)
        db.flush()
        enqueue_jobs(db, f, registry, settings)
    except BaseException:
        _undo_put(storage, key, src, move)
        raise
    return f, True


def _undo_put(storage: Storage, key: str, src: Path, move: bool) -> None:
    """The row could not be made: take the object back out of storage. A moved upload goes back to where it was
    (so a long upload need not be sent again); anything else is just removed."""
    try:
        local = storage.local_path(key)
        if move and local is not None and not Path(src).exists():
            os.replace(local, src)
        else:
            storage.delete(key)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("could not take %s back out of storage", key)


@event.listens_for(Session, "after_commit")
def _purge_replaced(session) -> None:
    if session.get_nested_transaction() is not None:  # a savepoint was released: the outer transaction can still roll back
        return
    for storage, key in session.info.pop("purge_after_commit", []):
        purge(storage, [key])


@event.listens_for(Session, "after_rollback")
def _forget_replaced(session) -> None:
    session.info.pop("purge_after_commit", None)


def delete_file(db: Session, storage: Storage, file: File) -> list[str]:
    """Delete a file's row and its derived children's. Returns the storage keys to remove with ``purge`` *after the
    commit*, so a failed transaction never leaves rows whose bytes are already gone."""
    keys: list[str] = []
    children = [c for c in db.scalars(select(File).where(File.vehicle_id == file.vehicle_id,
                                                         File.parent_ids.is_not(None)))
                if file.id in (c.parent_ids or [])]
    for c in children:
        keys += delete_file(db, storage, c)
    keys.append(file.storage_key)
    flight_id = file.flight_id
    db.delete(file)
    db.flush()
    if flight_id is not None and not db.scalar(select(func.count()).select_from(File).where(File.flight_id == flight_id)):
        flight = db.get(Flight, flight_id)  # a flight with no file left has nothing to show
        if flight is not None:
            db.delete(flight)
            db.flush()
    return keys


def purge(storage: Storage, keys: list[str]) -> None:
    """Remove stored objects once their rows are really gone (best effort: an orphan is better than a dangling row)."""
    for k in keys:
        try:
            storage.delete(k)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning("could not remove stored object %s", k)


# --- flights ---------------------------------------------------------------

def num(v) -> float | None:
    """A number from metadata that an uploader supplied (so possibly text), or None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if v == v and abs(v) != float("inf") else None


def parse_utc(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, datetime):
        return v
    from datetime import timezone
    s = str(v).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def merge_summary(old: dict, new: dict) -> dict:
    """Merge flight summaries. Values from a .bin (the richest source) win; others only fill gaps."""
    new = {k: v for k, v in new.items() if v is not None}
    if old.get("source") == "bin" and new.get("source") != "bin":
        return {**new, **old}
    return {**old, **new}


def find_overlapping_flight(db: Session, vehicle_id: int, start, end, margin_s: int = 0) -> Flight | None:
    start, end = parse_utc(start), parse_utc(end) or parse_utc(start)
    if not start:
        return None
    m = timedelta(seconds=margin_s)
    q = select(Flight).where(Flight.vehicle_id == vehicle_id, Flight.start_utc.is_not(None),
                             Flight.start_utc <= end + m).order_by(Flight.start_utc)
    best, best_gap = None, None
    for fl in db.scalars(q):
        fe = fl.end_utc or fl.start_utc
        if fe + m >= start:
            gap = (max(start, fl.start_utc) - min(end, fe)).total_seconds()  # negative = overlap: the largest overlap wins
            if best is None or gap < best_gap:
                best, best_gap = fl, gap
    return best


def auto_place(db: Session, f: File, flight_id: int) -> None:
    """Put ``f`` on a flight chosen by matching times. Marked ``auto_flight``, so a better flight may take it later;
    the files derived from it (thumbnails ...) follow."""
    old = f.flight_id
    f.flight_id = flight_id
    f.meta = {**f.meta, "auto_flight": True}
    if old != flight_id and "/" in f.path:
        pre = f.path.rsplit("/", 1)[0] + "/.derived/" + f.name + "/"
        for k in db.scalars(select(File).where(File.vehicle_id == f.vehicle_id, File.path.startswith(pre, autoescape=True))):
            if k.path.startswith(pre) and k.flight_id == old and not k.meta.get("own_flight"):  # LIKE ignores case
                k.flight_id = flight_id


def attach_unattached(db: Session, flight: Flight, margin_s: int) -> None:
    """Attach flightless media of this vehicle whose recorded time range overlaps the flight. A file placed this way
    (``auto_flight``) may later move to a better-matching flight; one placed by a person never does."""
    if not flight.start_utc:
        return
    m = timedelta(seconds=margin_s)
    fe = flight.end_utc or flight.start_utc
    for f in db.scalars(select(File).where(File.vehicle_id == flight.vehicle_id,
                                           File.flight_id.is_(None) | (File.flight_id != flight.id)
                                           & File.meta["auto_flight"].as_boolean(),
                                           File.kind.in_(("video", "photo", "tlog", "bin")))):
        s = parse_utc(f.meta.get("start_utc"))
        e = parse_utc(f.meta.get("end_utc")) or s
        if s and s <= fe + m and e >= flight.start_utc - m:
            best = find_overlapping_flight(db, flight.vehicle_id, s, e, margin_s)
            if best is None or best.id == flight.id:  # back-to-back flights: the closest one claims it
                auto_place(db, f, flight.id)
