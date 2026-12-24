"""The Files page: every file, and the details panel for one file (edit, processing, delete)."""
from __future__ import annotations

from app.i18n import t

import html
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app import auth
from app.auth import csrf_protect, current_user, get_db, require_admin, require_member
from app.models import File, Flight, Job, User, Vehicle
from app.processors import runner
from app.security import csrf_token
from app.services import filemove
from app.services import files as filesvc
from app.services import links
from app.services import vehicles as vehiclesvc
from app.routers.ui.common import (share_box, date_filter, panel_html, hx_trigger, vehicle_name_error, flash, render)
from app.routers.ui.rows import (ALL_FILE_COLUMNS, FILE_COLUMNS, file_query, file_row)
router = APIRouter()


@router.post("/files/{file_id}/share", response_class=HTMLResponse, dependencies=[Depends(csrf_protect)])
def share_file(file_id: int, request: Request, hours: int = Form(168), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    f = db.get(File, file_id)
    if f is None:
        raise HTTPException(404)
    hours = max(1, min(hours, 24 * 365))
    url = links.file_url(request.app.state.settings, f, hours * 3600)
    return share_box(url, hours)


@router.post("/jobs/{job_id}/rerun", dependencies=[Depends(csrf_protect)])
def rerun_job(job_id: int, request: Request, user: User = Depends(require_member), db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404)
    jf = db.get(File, job.file_id)
    if jf is not None and jf.vehicle.status != "pending" and not auth.can_manage_vehicle(user, jf.vehicle):
        raise HTTPException(403)
    target = runner.rerun(db, job, request.app.state.registry)
    flash(request, "Job queued again." if target else "That processor no longer exists or is disabled.")
    fl = db.get(File, job.file_id).flight_id
    return RedirectResponse(f"/flights?flight={fl}" if fl else "/files", status_code=303)


@router.post("/files/{file_id}/delete", dependencies=[Depends(csrf_protect)])
def delete_file(file_id: int, request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    f = db.get(File, file_id)
    if f is None:
        raise HTTPException(404)
    fl = f.flight_id
    keys = filesvc.delete_file(db, request.app.state.storage, f)
    db.commit()
    filesvc.purge(request.app.state.storage, keys)
    flash(request, "File deleted.")
    return RedirectResponse(f"/flights?flight={fl}" if fl else "/files", status_code=303)


def file_details(f: File) -> list[tuple[str, object]]:
    """What we know about a file: its own metadata, overlaid with its flight's summary (the richer source)."""
    m = {**f.meta, **((f.flight.summary if f.flight is not None else None) or {})}
    when = f.flight.start_utc if f.flight is not None and f.flight.start_utc else filesvc.parse_utc(m.get("start_utc"))
    loc = None
    bbox = m.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4 and all(filesvc.num(x) is not None for x in bbox):
        loc = ((bbox[1] + bbox[3]) / 2, (bbox[0] + bbox[2]) / 2)
    elif filesvc.num(m.get("lat")) is not None and filesvc.num(m.get("lon")) is not None:
        loc = (m["lat"], m["lon"])
    ap = m.get("autopilot") if isinstance(m.get("autopilot"), dict) else {}
    dist, dur = filesvc.num(m.get("distance_m")), filesvc.num(m.get("duration_s"))
    if not dist and dur is None:
        dist = None  # a log with no GPS track reports 0 m, which means "unknown"
    return [("Type", m.get("vehicle_type")), ("Date", when), ("Total flight time", dur),
            ("Total distance", dist), ("Location", loc),
            ("Autopilot", f"{ap.get('board', '')} {ap.get('cpu_id', '')}".strip() or None),
            ("Firmware", m.get("firmware_version") and
             f"{(m.get('vehicle_type') or '')} {m['firmware_version']}".strip())]


def file_status(f: File) -> str:
    states = {j.state for j in f.jobs}
    if states & {"queued", "running"}:
        return "processing"
    if "failed" in states:
        return "failed"
    return "processed" if states else "—"


def file_or_404(db: Session, file_id: int) -> File:
    f = db.scalar(file_query().where(File.id == file_id))
    if f is None:
        raise HTTPException(404, "file not found")
    return f


def panel_context(request: Request, db: Session, user: User, f: File, *, msg: str = "", error: str = "") -> dict:
    vname = f.vehicle.name
    jobs = db.scalars(select(Job).where(Job.file_id == f.id).order_by(Job.id)).all()
    next_flight = (db.scalar(select(func.max(Flight.id))) or 0) + 1
    st = request.app.state.settings
    log = next((x for x in (f.flight.files if f.flight else []) if x.kind in ("bin", "tlog") and not x.is_derived), None)
    viewer = links.open_url(st, f, log)
    return dict(user=user, f=f, msg=msg, error=error, next_flight=next_flight, csrf=csrf_token(request.session), details=file_details(f), status=file_status(f),
                viewer=viewer,
                vehicles=db.scalars(select(Vehicle).order_by(Vehicle.status, Vehicle.name)).all(), jobs=jobs,
                folder=f.folder[len(vname) + 1:] if f.folder.startswith(vname + "/") else "",
                can_edit=user.role in ("admin", "member"), can_delete=user.role == "admin",
                pending=any(j.state in ("queued", "running") for j in jobs))


def panel_response(request: Request, db: Session, user: User, f: File, *, msg: str = "", error: str = "",
                   row_changed: bool = False):
    resp = render(request, "_file_panel.html", **panel_context(request, db, user, f, msg=msg, error=error))
    if row_changed:  # tell the grid above to show the new vehicle/folder/flight
        hx_trigger(resp, fileSaved={**file_row(f), "status": file_status(f)})
    return resp


@router.get("/file-panel/{file_id}", response_class=HTMLResponse)
def file_panel(file_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return panel_response(request, db, user, file_or_404(db, file_id))


@router.post("/file-panel/{file_id}/save", response_class=HTMLResponse, dependencies=[Depends(csrf_protect)])
def file_panel_save(file_id: int, request: Request, vehicle: str = Form(""), new_vehicle: str = Form(""),
                    folder: str = Form(""), flight: str = Form(""), user: User = Depends(require_member),
                    db: Session = Depends(get_db)):
    f = file_or_404(db, file_id)
    try:
        if vehicle == "new":
            name = new_vehicle.strip()
            err = vehicle_name_error(request, name, db)
            if err:
                raise filemove.MoveError(err)
            target = Vehicle(name=name, owner_id=user.id)
            db.add(target)
            db.flush()
        else:
            target = db.get(Vehicle, int(vehicle)) if vehicle.isdigit() else None
            if target is None:
                raise filemove.MoveError("Choose a vehicle.")
        if target.id != f.vehicle_id:  # moving between vehicles (and maybe a whole flight): both must be the user's to manage
            for v in (f.vehicle, target):
                if v.status != "pending" and not auth.can_manage_vehicle(user, v):
                    raise filemove.MoveError(f"You can only move files between vehicles you manage; {v.name} belongs to someone else.")
        elif f.vehicle.status != "pending" and not auth.can_manage_vehicle(user, f.vehicle):
            raise filemove.MoveError(f"You can only change files of vehicles you manage; {f.vehicle.name} belongs to someone else.")
        if flight.strip().lower() == "new":  # chosen now, so a flight made meanwhile is never joined by mistake
            number = (db.scalar(select(func.max(Flight.id))) or 0) + 1
        else:
            number = filemove.parse_flight_number(flight)
        filemove.update_file(db, request.app.state.settings, f, target, folder, number)
        db.commit()
    except filemove.MoveError as e:
        db.rollback()
        return panel_response(request, db, user, file_or_404(db, file_id), error=t(str(e)))
    db.expire_all()  # the file's vehicle/flight changed: do not render from cached relationships
    return panel_response(request, db, user, file_or_404(db, file_id), msg=t("Saved."), row_changed=True)


def jobs_response(request: Request, db: Session, user: User, f: File, *, finished_poll: bool = False,
                  row_changed: bool = False):
    """Just the processing section of a file's panel (so refreshing it never disturbs a form being edited)."""
    jobs = db.scalars(select(Job).where(Job.file_id == f.id).order_by(Job.id)).all()
    pending = any(j.state in ("queued", "running") for j in jobs)
    resp = render(request, "_file_jobs.html", user=user, f=f, jobs=jobs, pending=pending,
                  can_edit=user.role in ("admin", "member"))
    events = {}
    if row_changed or (finished_poll and not pending):
        events["fileSaved"] = {**file_row(f), "status": file_status(f)}
    if finished_poll and not pending:
        events["jobsFinished"] = {"id": f.id}  # the file may now have a flight, autopilot, vehicle...
    return hx_trigger(resp, **events) if events else resp


@router.get("/file-panel/{file_id}/jobs", response_class=HTMLResponse)
def file_jobs(file_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    db.expire_all()
    return jobs_response(request, db, user, file_or_404(db, file_id), finished_poll=True)


@router.post("/file-panel/{file_id}/rerun/{job_id}", response_class=HTMLResponse, dependencies=[Depends(csrf_protect)])
def file_job_rerun(file_id: int, job_id: int, request: Request, user: User = Depends(require_member),
                   db: Session = Depends(get_db)):
    """Run a processing job again and stay on the page: the section updates itself while it runs."""
    f = file_or_404(db, file_id)
    job = db.get(Job, job_id)
    if job is None or job.file_id != f.id:
        raise HTTPException(404)
    if f.vehicle.status != "pending" and not auth.can_manage_vehicle(user, f.vehicle):
        raise HTTPException(403)
    runner.rerun(db, job, request.app.state.registry)
    db.commit()
    db.expire_all()
    return jobs_response(request, db, user, file_or_404(db, file_id), row_changed=True)


@router.post("/file-panel/{file_id}/delete", response_class=HTMLResponse, dependencies=[Depends(csrf_protect)])
def file_panel_delete(file_id: int, request: Request, sha256: str = Form(""), user: User = Depends(require_admin),
                      db: Session = Depends(get_db)):
    f = file_or_404(db, file_id)
    if sha256 and sha256 != f.sha256:  # the panel is stale: this id now names another file
        return panel_response(request, db, user, f, error=t("That file has changed. Reload the page."))
    name, vehicle, flight_id = f.name, f.vehicle, f.flight_id
    keys = filesvc.delete_file(db, request.app.state.storage, f)
    vehiclesvc.drop_if_empty_pending(db, vehicle)
    flight_gone = flight_id is not None and db.get(Flight, flight_id) is None
    db.commit()
    filesvc.purge(request.app.state.storage, keys)
    resp = HTMLResponse(f'<div class="card"><div class="flash">Deleted {html.escape(name)} and anything derived from it.</div></div>')
    return hx_trigger(resp, fileDeleted={"id": file_id}, **({"flightDeleted": {"id": flight_id}} if flight_gone else {}))


@router.get("/file-rows")
def file_rows(ids: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Grid rows (with processing status) for some files: the Upload page polls this while logs are processed."""
    wanted = [int(x) for x in ids.split(",") if x.strip().isdigit()][:500]
    rows = db.scalars(file_query().options(selectinload(File.jobs)).where(File.id.in_(wanted))).all()
    return [{**file_row(f), "status": file_status(f)} for f in rows]


MAX_ALL_FILES = 5000


def _preselected(request: Request, db: Session, user: User, file_id: int) -> dict:
    """``?file=ID``: open the page with that file highlighted and its details already shown."""
    f = db.scalar(file_query().where(File.id == file_id)) if file_id else None
    if f is None:
        return {"selected": None, "panel_html": ""}
    return {"selected": f.id, "panel_html": panel_html(request, "_file_panel.html", **panel_context(request, db, user, f))}


@router.get("/files", response_class=HTMLResponse)
@router.get("/files/{vehicle_name}", response_class=HTMLResponse)
@router.get("/files/{vehicle_name}/{prefix:path}", response_class=HTMLResponse)
def browser(request: Request, vehicle_name: str = "", prefix: str = "", derived: int = 0, file: int = 0, flight: str = "",
            period: str = "", date_from: str = "", date_to: str = "",
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    period, since, d1, d2_end = date_filter(period, date_from, date_to)

    def in_range(col):
        conds = [c for c in (col >= since if since is not None else None, col >= d1 if d1 else None,
                             col < d2_end if d2_end else None) if c is not None]
        return and_(*conds) if conds else None

    def dated(q):  # a file is shown when its flight date or its upload date is in the range
        if in_range(File.created_at) is None:
            return q
        return q.where(or_(in_range(File.created_at), File.flight.has(in_range(Flight.start_utc))))
    dates = dict(period=period, date_from=date_from, date_to=date_to,
                 keep={k: v for k, v in (("derived", 1 if derived else None), ("flight", flight or None)) if v})
    if not vehicle_name:  # every file of every vehicle, newest first
        q = dated(file_query().order_by(File.created_at.desc(), File.id.desc()))
        if not derived:
            q = q.where(File.processor_name.is_(None))
        if flight == "none":  # ?flight=none: the files still waiting to be given a flight
            q = q.where(File.flight_id.is_(None))
        rows = [file_row(f) for f in db.scalars(q.limit(MAX_ALL_FILES))]
        return render(request, "browser.html", user=user, vehicle=None, rows=rows, columns=ALL_FILE_COLUMNS,
                      prefix="", derived=derived, **dates, **_preselected(request, db, user, file or (rows[0]["id"] if rows else 0)))
    vehicle = db.scalar(select(Vehicle).where(Vehicle.name == vehicle_name))
    if vehicle is None:
        raise HTTPException(404)
    base = f"{vehicle.name}/{prefix.strip('/')}/" if prefix.strip("/") else f"{vehicle.name}/"
    folders, rows = set(), []
    q = dated(file_query().where(File.vehicle_id == vehicle.id, File.path.startswith(base, autoescape=True)).order_by(File.path))
    for f in db.scalars(q):
        rest = f.path[len(base):]
        if "/" in rest:
            top = rest.split("/", 1)[0]
            if top.startswith(".") and not derived:
                continue
            folders.add(top)
        else:
            rows.append(file_row(f))
    sub = prefix.strip("/") + "/" if prefix.strip("/") else ""
    folder_rows = [{"id": f"d:{d}", "name": f"📁 {d}", "link": f"/files/{quote(vehicle.name)}/{quote(sub + d)}",
                    "kind": "folder"} for d in sorted(folders)]  # (no vehicle/date columns here: the vehicle is the page)
    return render(request, "browser.html", user=user, vehicle=vehicle, prefix=prefix.strip("/"),
                  rows=folder_rows + rows, columns=FILE_COLUMNS, derived=derived, **dates,
                  **_preselected(request, db, user, file or (rows[0]["id"] if rows else 0)))
