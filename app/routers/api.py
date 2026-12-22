"""Upload API v1 (tus resumable uploads) and read-only JSON endpoints."""
from __future__ import annotations

import hashlib
import logging
import time
import uuid
from datetime import timedelta
from email.utils import format_datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from app import auth
from app.auth import Principal, get_db, get_principal, require_uploader
from app.models import File, Flight, UploadSession, Vehicle, utcnow
from app.security import verify
from app.services import files as filesvc
from app.services import links
from app.services import uploads as up
from app.services import vehicles as vehiclesvc

router = APIRouter(prefix="/api/v1")


TUS_VERSION = "1.0.0"
OFFSET_CONTENT_TYPE = "application/offset+octet-stream"
TUS_EXTENSIONS = "creation,creation-with-upload,expiration,termination,checksum"
TUS_CHECKSUMS = ",".join(up.CHECKSUM_ALGORITHMS)
# Upload-Metadata keys this server reads; every other key is stored with the file as uploader metadata
RESERVED_KEYS = ("filename", "name", "folder", "sha256", "filetype")


def tus_required(request: Request, _: Principal = Depends(require_uploader)) -> None:
    """Credentials are checked first, so a caller without them learns 401/403 before anything about the protocol."""
    if request.headers.get("tus-resumable") != TUS_VERSION:
        raise HTTPException(412, f"this server speaks tus {TUS_VERSION}", headers={"Tus-Version": TUS_VERSION})


def _vehicle_for_path(request: Request, p: Principal, db: Session, folder: str, create: bool = False) -> Vehicle:
    return auth.check_vehicle_access(p, folder.split("/", 1)[0], db, create=create)


def _expires(settings, session: UploadSession) -> str:
    return format_datetime(session.updated_at + timedelta(hours=settings.upload_expiry_hours), usegmt=True)


def _location(settings, upload_id: str) -> str:
    return f"{settings.base_url.rstrip('/')}/api/v1/uploads/{upload_id}"


@router.get("/files/{path:path}")
def stat_file(path: str, request: Request, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """404 if absent; else size+sha256 so the client can skip the upload."""
    if "/" not in path:
        raise HTTPException(400, "path must be folder/name")
    vehicle = _vehicle_for_path(request, p, db, path)
    sha = request.query_params.get("sha256", "").lower() or None
    if sha is not None and not up.SHA256_RE.fullmatch(sha):
        raise HTTPException(400, "sha256 must be 64 hex characters")
    # with ?sha256=, a file of that content stored for this name counts, also under the ~hash name it was given
    f = filesvc.find_stored(db, vehicle.id, path, sha)
    if f is None:
        raise HTTPException(404, "file not found")
    return {"size": f.size, "sha256": f.sha256, "file_id": f.id, "path": f.path}


# --- uploads: the tus 1.0 resumable upload protocol (https://tus.io/protocols/resumable-upload) -----------------------
# creation, creation-with-upload, expiration, termination and checksum (sha256) are supported.
# Upload-Metadata keys: filename (required), folder (defaults to a vehicle token's own vehicle), sha256 (the whole
# file's digest, checked at the end; optional), anything else is kept as the file's uploader metadata.
# The response to the last PATCH carries the new file's id in X-File-Id.

@router.options("/uploads")
def upload_options(request: Request):
    return Response(status_code=204, headers={
        "Tus-Version": TUS_VERSION, "Tus-Extension": TUS_EXTENSIONS, "Tus-Checksum-Algorithm": TUS_CHECKSUMS,
        "Tus-Max-Size": str(request.app.state.settings.max_upload_size)})


@router.post("/uploads", dependencies=[Depends(tus_required)])
async def create_upload(request: Request, p: Principal = Depends(require_uploader), db: Session = Depends(get_db)):
    st = request.app.state
    settings = st.settings
    hdr = request.headers
    length = hdr.get("upload-length", "")
    if not length.isdigit():
        raise HTTPException(400, "Upload-Length is required (deferred length is not supported)")
    size = int(length)
    try:
        md = up.parse_metadata(hdr.get("upload-metadata", ""))
    except ValueError as e:
        raise HTTPException(400, f"bad Upload-Metadata: {e}")
    name = md.get("filename") or md.get("name")
    if not name:
        raise HTTPException(400, "Upload-Metadata needs a filename")
    folder = md.get("folder")
    if not folder and p.token is not None and p.token.vehicle_id is not None:
        folder = db.get(Vehicle, p.token.vehicle_id).name  # a vehicle's token needs no folder
    if not folder:
        raise HTTPException(400, "Upload-Metadata needs a folder (the vehicle name, optionally with subfolders)")
    sha = md.get("sha256", "").lower()
    if sha and not up.SHA256_RE.fullmatch(sha):
        raise HTTPException(400, "sha256 must be 64 hex characters")
    metadata = {k: v for k, v in md.items() if k not in RESERVED_KEYS}
    try:
        path = filesvc.validate_path(folder, name, settings)
    except filesvc.PathError as e:
        raise HTTPException(400, str(e))
    vehicle = _vehicle_for_path(request, p, db, folder, create=True)
    if size > settings.max_upload_size:
        raise HTTPException(413, "file exceeds the configured maximum upload size")
    if path.lower().endswith(tuple(settings.blocked_extensions)):
        raise HTTPException(415, "this file type is not accepted")

    uid = str(uuid.uuid4())
    headers = {"Location": _location(settings, uid)}
    if size == 0:  # nothing to send: store it now
        if sha and sha != hashlib.sha256(b"").hexdigest():
            raise HTTPException(422, "sha256 does not match an empty file")
        tmp = settings.staging_dir / f"{uuid.uuid4()}.part"
        tmp.touch()
        f, _ = filesvc.ingest_path(db, st.storage, settings, st.registry, vehicle=vehicle, path=path, src=tmp,
                                   size=0, sha256=hashlib.sha256(b"").hexdigest(), uploader=p.uploader,
                                   metadata=metadata)
        db.commit()
        return Response(status_code=201, headers={**headers, "Upload-Offset": "0", "X-File-Id": str(f.id)})

    session = UploadSession(id=uid, token_id=p.token.id if p.token else None, user_id=p.user.id if p.user else None,
                            vehicle_id=vehicle.id, path=path, size=size, sha256=sha, meta=metadata, received=0)
    db.add(session)
    db.commit()
    up.part_path(settings, uid).touch()
    offset, f = 0, None
    if hdr.get("content-type", "").split(";")[0].strip().lower() == OFFSET_CONTENT_TYPE:  # creation-with-upload
        offset, f = await _append(request, db, session, p, 0)
    headers["Upload-Offset"] = str(offset)
    if f is not None:
        headers["X-File-Id"] = str(f.id)
    else:
        headers["Upload-Expires"] = _expires(settings, session)
    return Response(status_code=201, headers=headers)


def _load_session(request: Request, db: Session, p: Principal, upload_id: str) -> UploadSession:
    settings = request.app.state.settings
    session = db.get(UploadSession, upload_id)
    if session is None:
        up._hashers.pop(upload_id, None)  # an upload another process removed leaves nothing cached here
        lock = up._locks.get(upload_id)
        if lock is not None and not lock.locked():
            up._locks.pop(upload_id, None)
        raise HTTPException(404, "upload not found or expired")
    if (p.token and session.token_id != p.token.id) or (p.user and session.user_id != p.user.id):
        raise HTTPException(403, "upload belongs to another credential")
    if up.is_expired(session, settings):
        # removed only if it is still expired at the moment of deletion: a write that has just begun keeps it
        if up.expire_session(db, settings, upload_id):
            raise HTTPException(404, "upload not found or expired")
        try:
            db.refresh(session)
        except InvalidRequestError:  # removed by the worker between the two statements
            raise HTTPException(404, "upload not found or expired")
    return session


@router.head("/uploads/{upload_id}", dependencies=[Depends(tus_required)])
def upload_status(upload_id: str, request: Request, p: Principal = Depends(require_uploader),
                  db: Session = Depends(get_db)):
    session = _load_session(request, db, p, upload_id)
    return Response(status_code=200, headers={
        "Upload-Offset": str(session.received), "Upload-Length": str(session.size), "Cache-Control": "no-store",
        "Upload-Expires": _expires(request.app.state.settings, session),
        **({"Upload-Metadata": up.format_metadata(session.path, session.sha256, session.meta)} if session.path else {})})


@router.delete("/uploads/{upload_id}", dependencies=[Depends(tus_required)])
async def terminate_upload(upload_id: str, request: Request, p: Principal = Depends(require_uploader),
                           db: Session = Depends(get_db)):
    session = _load_session(request, db, p, upload_id)
    lock = up.lock_for(upload_id)
    if lock.locked():
        raise HTTPException(423, "a request is writing to this upload; try again when it has finished")
    async with lock:
        try:
            db.refresh(session)
        except InvalidRequestError:
            raise HTTPException(404, "upload not found or expired")
        up.drop_session(db, request.app.state.settings, session)
    return Response(status_code=204)


@router.patch("/uploads/{upload_id}", dependencies=[Depends(tus_required)])
async def patch_upload(upload_id: str, request: Request, p: Principal = Depends(require_uploader),
                       db: Session = Depends(get_db)):
    session = _load_session(request, db, p, upload_id)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != OFFSET_CONTENT_TYPE:
        raise HTTPException(415, f"Content-Type must be {OFFSET_CONTENT_TYPE}")
    offset = request.headers.get("upload-offset", "")
    if not offset.isdigit():
        raise HTTPException(400, "Upload-Offset is required")
    received, f = await _append(request, db, session, p, int(offset))
    headers = {"Upload-Offset": str(received)}
    if f is not None:
        headers["X-File-Id"] = str(f.id)
    else:
        headers["Upload-Expires"] = _expires(request.app.state.settings, session)
    return Response(status_code=204, headers=headers)


async def _append(request: Request, db: Session, session: UploadSession, p: Principal, offset: int):
    """Write the request body at ``offset``; returns ``(new offset, File or None)``. The file is made once the
    last byte is in and the digests agree. Bytes that arrive before a dropped connection are kept."""
    settings = request.app.state.settings
    try:
        want = up.parse_checksum(request.headers.get("upload-checksum", ""))
    except ValueError as e:
        raise HTTPException(400, f"bad Upload-Checksum: {e}")
    lock = up.lock_for(session.id)
    if lock.locked():
        raise HTTPException(423, "another request is already writing to this upload")
    async with lock:
        try:
            db.refresh(session)
        except InvalidRequestError:  # deleted or expired by someone else while this request waited
            raise HTTPException(404, "upload not found or expired")
        # claim the session before touching its file: the expiry sweep, in this process or in the worker, deletes only
        # a session that is still expired, so after this it cannot remove the file from under the write
        if not up.touch_session(db, session.id):
            raise HTTPException(404, "upload not found or expired")
        db.refresh(session)
        part = up.part_path(settings, session.id)
        part.touch(exist_ok=True)
        have = part.stat().st_size
        if have < session.received:  # the staged file lost bytes (disk trouble, a restore): the client must resend them
            session.received = have
            db.commit()
        start = session.received
        if offset != start:
            raise HTTPException(409, f"Upload-Offset must be {start}")
        h = await run_in_threadpool(up.hasher_at, settings, session.id, start)
        chunk_h = hashlib.new(want[0]) if want is not None else None
        room, got, lost = session.size - start, 0, False

        def rollback():
            up._hashers.pop(session.id, None)
            with open(part, "r+b") as out:
                out.truncate(start)

        try:
            with open(part, "r+b") as out:
                out.truncate(start)  # nothing past the stored offset is trusted
                out.seek(start)
                last_touch = time.monotonic()
                async for chunk in request.stream():
                    if time.monotonic() - last_touch > 60:  # a long body must not let the session expire under it
                        if not up.touch_session(db, session.id):
                            raise HTTPException(404, "upload not found or expired")
                        last_touch = time.monotonic()
                    if got + len(chunk) > room:
                        raise HTTPException(413, "more data than Upload-Length")
                    out.write(chunk)
                    h.update(chunk)
                    if chunk_h is not None:
                        chunk_h.update(chunk)
                    got += len(chunk)
        except ClientDisconnect:
            lost = True  # keep what arrived: the client asks for the offset and carries on
        except BaseException:
            rollback()
            raise
        if want is not None and (lost or chunk_h.digest() != want[1]):
            rollback()  # a cut-off chunk cannot be checked against its checksum, so it is not kept
            if lost:
                return start, None
            raise HTTPException(460, "Upload-Checksum mismatch; this chunk was discarded")

        session.received = start + got
        session.updated_at = utcnow()
        up.remember_hasher(session.id, h, session.received)
        if session.received < session.size:
            db.commit()
            return session.received, None

        digest = h.hexdigest()
        if session.sha256 and digest != session.sha256:
            up.drop_session(db, settings, session)
            raise HTTPException(422, "sha256 mismatch; partial upload discarded")
        session.sha256 = digest
        f = await run_in_threadpool(_finalize, request, db, session, p)
        return session.size, f


def _finalize(request: Request, db: Session, session: UploadSession, p: Principal) -> File:
    st = request.app.state
    vehicle = db.get(Vehicle, session.vehicle_id)
    vid = vehicle.id
    part = up.part_path(st.settings, session.id)
    f, created = filesvc.ingest_path(db, st.storage, st.settings, st.registry, vehicle=vehicle, path=session.path,
                                     src=part, size=session.size, sha256=session.sha256, uploader=p.uploader,
                                     metadata=session.meta)
    key, fid, fsha = f.storage_key, f.id, f.sha256
    up._hashers.pop(session.id, None)
    try:
        db.delete(session)
        db.commit()
    except BaseException:
        db.rollback()
        if created:  # the row is gone again: give the bytes back, so the client need not send them again
            filesvc._undo_put(st.storage, key, part, True)
        raise
    # the lock is released by _append, which still holds it; it leaves the registry only now the row is gone
    up._locks.pop(session.id, None)
    try:  # the last file of a pending folder may need no processing: nothing else would retry adoption
        merged = vehiclesvc.adopt_if_known(db, vid, st.storage)
        if merged:
            db.commit()
            if db.get(File, fid) is None:  # adoption dropped it as a duplicate: report the file that stays
                f = db.scalar(select(File).where(File.vehicle_id == merged.id, File.sha256 == fsha).order_by(File.id)) or f
    except Exception:
        db.rollback()
        logging.getLogger(__name__).exception("could not merge pending vehicle %s", vid)
    return f


# --- flights -------------------------------------------------------------------

def flight_manifest(settings, flight: Flight, ttl: int) -> dict:
    files = []
    for f in sorted(flight.files, key=lambda x: x.path):
        files.append({
            "id": f.id, "path": f.path, "kind": f.kind, "size": f.size, "sha256": f.sha256,
            "start_utc": f.meta.get("start_utc"), "end_utc": f.meta.get("end_utc"),
            "derived": f.is_derived, "role": f.meta.get("role"),
            "url": links.file_url(settings, f, ttl),
        })
    return {
        "flight_id": flight.id, "vehicle": flight.vehicle.name,
        "start_utc": flight.start_utc.isoformat() if flight.start_utc else None,
        "end_utc": flight.end_utc.isoformat() if flight.end_utc else None,
        "summary": flight.summary, "files": files,
    }


@router.get("/flights/{flight_id}/manifest.json")
def manifest(flight_id: int, request: Request, exp: str | None = None, sig: str | None = None,
             db: Session = Depends(get_db)):
    st = request.app.state
    flight = db.get(Flight, flight_id)
    signed = flight is not None and verify(st.settings.secret_key, "flight", links.flight_ident(flight), exp, sig)
    if not (signed or auth.session_user(request, db)):
        raise HTTPException(401, "sign in or use a signed link")  # the same answer whether or not the flight exists
    if flight is None:
        raise HTTPException(404, "flight not found")
    ttl = max(1, min(3600 * 6, int(exp) - int(time.time()))) if signed else 3600 * 6
    return flight_manifest(st.settings, flight, ttl)
