"""The Vehicles page: the list, one vehicle's details below it, its picture and its upload tokens."""
from __future__ import annotations

import io
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi import File as FormFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from PIL import Image, ImageOps
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import auth
from app.auth import csrf_protect, current_user, get_db, require_admin, require_member
from app.models import VEHICLE_STATUSES, VEHICLE_TYPES, File, Flight, UploadSession, UploadToken, User, Vehicle
from app.security import new_upload_token, hash_token
from app.services import support as supportsvc
from app.services import vehicles as vehiclesvc
from app.storage.base import new_storage_key
from app.routers.ui.common import (vehicle_name_error, flash, render, stash_token, take_token, vehicle_or_404)
from app.routers.ui.rows import (FILE_COLUMNS, FLIGHT_COLUMNS, VEHICLE_COLUMNS, file_query, file_row, flight_query, flight_row, vehicle_overview, vehicle_row)
router = APIRouter()


def _type_or_none(value: str) -> str | None:
    return value if value in VEHICLE_TYPES else None


@router.get("/vehicles", response_class=HTMLResponse)
def vehicles(request: Request, status: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
    """``?status=pending`` opens the list with its Status filter set (the Dashboard links here)."""
    status = status if status in VEHICLE_STATUSES else ""
    shown = [x for x in db.scalars(select(Vehicle)).all() if not status or x.status == status]
    first = min(shown, key=lambda x: x.name.lower(), default=None)  # as the grid sorts them
    return _vehicles_page(request, user, db, first, status=status)


@router.get("/vehicles/{vid}", response_class=HTMLResponse)
def vehicle_page(vid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _vehicles_page(request, user, db, vehicle_or_404(db, vid))


def _vehicles_page(request: Request, user: User, db: Session, v: Vehicle | None, status: str = ""):
    """The list of all vehicles above, the selected vehicle's details below."""
    ov = vehicle_overview(db)
    rows = [vehicle_row(x, ov.get(x.id)) for x in db.scalars(select(Vehicle).order_by(Vehicle.name))]
    ctx = {"status": status, "vehicle_rows": rows, "vehicle_columns": VEHICLE_COLUMNS, "v": v,
           "can_create": user.role in ("admin", "member"), "can_manage": False, "merge_targets": []}
    if v is not None and v.status == "pending":
        ctx["merge_targets"] = [x for x in db.scalars(select(Vehicle).where(Vehicle.status == "active")
                                                      .order_by(Vehicle.name)) if auth.can_manage_vehicle(user, x)]
    if v is not None:
        flights_ = db.scalars(flight_query().where(Flight.vehicle_id == v.id)
                              .order_by(Flight.start_utc.desc().nullslast(), Flight.id.desc()).limit(200)).all()
        files_ = db.scalars(file_query().where(File.vehicle_id == v.id, File.processor_name.is_(None))
                            .order_by(File.created_at.desc()).limit(200)).all()
        ctx.update(stats=vehiclesvc.vehicle_stats(db, v), same_as=vehiclesvc.other_vehicles_with_autopilot(db, v),
                   flight_rows=[flight_row(f) for f in flights_],
                   flight_columns=FLIGHT_COLUMNS,
                   file_rows=[file_row(f) for f in files_], file_columns=FILE_COLUMNS,
                   can_manage=auth.can_manage_vehicle(user, v), new_token=take_token(request))
        settings = request.app.state.settings
        ctx["support_on"] = supportsvc.enabled(settings) and v.status == "active"
        ctx["support"] = None
        if v.support is not None:
            phrase = supportsvc.passphrase(settings, v.support) if user.role == "admin" else None
            ctx["support"] = {"host": supportsvc.host(settings), "entry": v.support, "passphrase": phrase, "video_labels": supportsvc.CAMERA_VIDEO_LABELS, "web": supportsvc.web_url(settings),
                              "camera": supportsvc.camera_settings(settings, v.support, phrase) if phrase else None,
                              "viewer": supportsvc.viewer_url(settings, v.support)}
    return render(request, "vehicles.html", user=user, **ctx)


@router.post("/vehicles", dependencies=[Depends(csrf_protect)])
def create_vehicle(request: Request, name: str = Form(...), vehicle_type: str = Form(""),
                   user: User = Depends(require_member), db: Session = Depends(get_db)):
    name = name.strip()
    err = vehicle_name_error(request, name, db)
    if err:
        flash(request, err)
        return RedirectResponse("/vehicles", status_code=303)
    v = Vehicle(name=name, vehicle_type=_type_or_none(vehicle_type), owner_id=user.id)
    db.add(v)
    db.commit()
    return RedirectResponse(f"/vehicles/{v.id}", status_code=303)


def _manage(db: Session, user: User, vid: int) -> Vehicle:
    v = vehicle_or_404(db, vid)
    if not auth.can_manage_vehicle(user, v):
        raise HTTPException(403, "you cannot manage this vehicle")
    return v


def _apply_rename(request: Request, db: Session, v: Vehicle, name: str) -> str | None:
    """Rename ``v`` (logical paths embed the vehicle name). Returns an error message, or None."""
    name = name.strip()
    if name == v.name:
        return None
    err = vehicle_name_error(request, name, db, v)
    if err:
        return err
    old = v.name + "/"
    for f in db.scalars(select(File).where(File.vehicle_id == v.id)):
        if f.path.startswith(old):
            f.path = name + "/" + f.path[len(old):]
    for u in db.scalars(select(UploadSession).where(UploadSession.vehicle_id == v.id)):  # uploads still on their way
        if u.path.startswith(old):
            u.path = name + "/" + u.path[len(old):]
    v.name = name
    return None


def _auto_support(request: Request, db: Session, v: Vehicle) -> None:
    """A confirmed vehicle gets its SupportProxy entry when the server has SupportProxy set up."""
    settings = request.app.state.settings
    if not supportsvc.enabled(settings) or v.support is not None:
        return
    try:
        supportsvc.create(db, settings, v)
        db.commit()
    except supportsvc.SupportError as e:
        db.rollback()
        flash(request, "The SupportProxy link was not created: {e}", e=e)


@router.post("/vehicles/{vid}/support", dependencies=[Depends(csrf_protect)])
def create_support(vid: int, request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    v = vehicle_or_404(db, vid)
    if v.status != "active":
        flash(request, "Create the vehicle first, then its SupportProxy link.")
    else:
        try:
            supportsvc.create(db, request.app.state.settings, v)
            db.commit()
            flash(request, "SupportProxy link created for {name}.", name=v.name)
        except supportsvc.SupportError as e:
            db.rollback()
            flash(request, "The SupportProxy link was not created: {e}", e=e)
    return RedirectResponse(f"/vehicles/{vid}", status_code=303)


@router.post("/vehicles/{vid}/support/delete", dependencies=[Depends(csrf_protect)])
def delete_support(vid: int, request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    v = vehicle_or_404(db, vid)
    try:
        supportsvc.remove(db, request.app.state.settings, v)
        db.commit()
        flash(request, "SupportProxy link removed. A camera still using it will no longer connect.")
    except supportsvc.SupportError as e:
        db.rollback()
        flash(request, "The SupportProxy link was not removed: {e}", e=e)
    return RedirectResponse(f"/vehicles/{vid}", status_code=303)


@router.post("/vehicles/{vid}/confirm", dependencies=[Depends(csrf_protect)])
def confirm_vehicle(vid: int, request: Request, name: str = Form(""), next: str = Form(""),
                    user: User = Depends(require_member), db: Session = Depends(get_db)):
    """A person accepts a vehicle that was created automatically by an upload, optionally naming it."""
    v = vehicle_or_404(db, vid)
    dest = "/" if next == "dashboard" else f"/vehicles/{vid}"
    if v.status != "active":
        if name.strip():
            err = _apply_rename(request, db, v, name)
            if err:
                flash(request, err)
                return RedirectResponse(dest, status_code=303)
        v.status = "active"
        if v.owner_id is None:
            v.owner_id = user.id
        db.commit()
        flash(request, "{name} is now a confirmed vehicle. Use “{name}” as the camera’s Folder setting.", name=v.name)
        _auto_support(request, db, v)
    return RedirectResponse(dest, status_code=303)


@router.post("/vehicles/{vid}/merge", dependencies=[Depends(csrf_protect)])
def merge_pending_vehicle(vid: int, request: Request, into: int = Form(...),
                          user: User = Depends(require_member), db: Session = Depends(get_db)):
    """Move everything in a pending vehicle into an existing one (the logs did not say whose they are)."""
    src = vehicle_or_404(db, vid)
    dst = _manage(db, user, into)
    if src.status != "pending" or src.id == dst.id or dst.status != "active":
        flash(request, "Only a pending vehicle can be merged, into a different confirmed vehicle.")
        return RedirectResponse(f"/vehicles/{vid}", status_code=303)
    if src.tokens:
        flash(request, "{name} has upload tokens; remove them before merging.", name=src.name)
        return RedirectResponse(f"/vehicles/{vid}", status_code=303)
    if db.scalar(select(func.count()).select_from(UploadSession).where(UploadSession.vehicle_id == src.id)):
        flash(request, "{name} is still receiving an upload; try again when it has finished.", name=src.name)
        return RedirectResponse(f"/vehicles/{vid}", status_code=303)
    name = src.name
    vehiclesvc.merge_vehicle(db, src, dst, request.app.state.storage)
    db.commit()
    flash(request, "Moved everything from {name} into {dest}.", name=name, dest=dst.name)
    return RedirectResponse(f"/vehicles/{dst.id}", status_code=303)


MAX_IMAGE_UPLOAD = 10 * 1024 * 1024


MAX_IMAGE_PIXELS = 60_000_000


@router.post("/vehicles/{vid}/image", dependencies=[Depends(csrf_protect)])
def upload_vehicle_image(vid: int, request: Request, image: UploadFile = FormFile(...),
                         user: User = Depends(current_user), db: Session = Depends(get_db)):
    v = _manage(db, user, vid)
    data = image.file.read(MAX_IMAGE_UPLOAD + 1)
    if len(data) > MAX_IMAGE_UPLOAD:
        flash(request, "That picture is larger than 10 MB.")
        return RedirectResponse(f"/vehicles/{vid}", status_code=303)
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_IMAGE_PIXELS:
            raise ValueError("too many pixels")
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception:
        flash(request, "That file is not a picture we can read (use JPEG, PNG, WebP or GIF).")
        return RedirectResponse(f"/vehicles/{vid}", status_code=303)
    img.thumbnail((1280, 1280))
    settings, storage = request.app.state.settings, request.app.state.storage
    tmp = settings.staging_dir / f"{uuid.uuid4()}.jpg"
    img.save(tmp, "JPEG", quality=85)
    key = new_storage_key()
    storage.put_path(key, tmp, move=True)
    old, v.image_key = v.image_key, key
    db.commit()
    if old:
        storage.delete(old)
    return RedirectResponse(f"/vehicles/{vid}", status_code=303)


@router.post("/vehicles/{vid}/image/delete", dependencies=[Depends(csrf_protect)])
def delete_vehicle_image(vid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    v = _manage(db, user, vid)
    old, v.image_key = v.image_key, None
    db.commit()
    if old:
        request.app.state.storage.delete(old)
    return RedirectResponse(f"/vehicles/{vid}", status_code=303)


@router.get("/vehicles/{vid}/image")
def vehicle_image(vid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    v = vehicle_or_404(db, vid)
    if not v.image_key:
        raise HTTPException(404, "no picture")
    with request.app.state.storage.local_copy(v.image_key) as p:
        data = Path(p).read_bytes()
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.post("/vehicles/{vid}/rename", dependencies=[Depends(csrf_protect)])
def rename_vehicle(vid: int, request: Request, name: str = Form(...), notes: str = Form(""),
                   vehicle_type: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    v = _manage(db, user, vid)
    if name.strip() != v.name:
        err = _apply_rename(request, db, v, name)
        if err:
            flash(request, err)
            return RedirectResponse(f"/vehicles/{vid}", status_code=303)
        flash(request, "Renamed. Update the Folder setting on the camera too.")
    v.notes, v.vehicle_type = notes, _type_or_none(vehicle_type)
    db.commit()
    supportsvc.rename(request.app.state.settings, v)
    return RedirectResponse(f"/vehicles/{vid}", status_code=303)


@router.post("/vehicles/{vid}/tokens", dependencies=[Depends(csrf_protect)])
def new_token(vid: int, request: Request, label: str = Form("camera"), user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    v = _manage(db, user, vid)
    plain = new_upload_token()
    db.add(UploadToken(vehicle_id=v.id, token_hash=hash_token(plain), label=label.strip()[:200] or "token"))
    db.commit()
    stash_token(request, plain)  # shown once on the next page view, under the button
    return RedirectResponse(f"/vehicles/{vid}#cloud-upload", status_code=303)


@router.post("/vehicles/{vid}/tokens/{tid}/revoke", dependencies=[Depends(csrf_protect)])
def revoke_token(vid: int, tid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    v = _manage(db, user, vid)
    t = db.get(UploadToken, tid)
    if t is None or t.vehicle_id != v.id:
        raise HTTPException(404)
    t.revoked = True
    db.commit()
    return RedirectResponse(f"/vehicles/{vid}", status_code=303)
