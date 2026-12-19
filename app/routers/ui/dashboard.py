"""The Dashboard: what happened lately and what needs a person."""
from __future__ import annotations


from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app import auth
from app.auth import get_db
from app.models import File, Flight, Job, User, Vehicle
from app.services import files as filesvc
from app.services import vehicles as vehiclesvc
from app.routers.ui.common import render
from app.services import signin
from app.services import support as supportsvc
from app.routers.ui.rows import (ALL_FILE_COLUMNS, FLIGHT_COLUMNS, VEHICLE_COLUMNS, file_row, flight_query, flight_row, vehicle_row)
router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def home(request: Request, period: str = "all", db: Session = Depends(get_db)):
    user = auth.session_user(request, db)
    if user is None:
        from app.routers.auth_routes import first_run
        if first_run(request, db):  # a new server: the first page is the one that sets sign-in up
            return RedirectResponse("/setup/sign-in", status_code=303)
        return render(request, "login.html", configured=signin.current(db, request.app.state.settings).configured)
    return dashboard(request, period, user, db)


@router.get("/live-panel", response_class=HTMLResponse)
def live_panel(request: Request, user: User = Depends(auth.current_user), db: Session = Depends(get_db)):
    """The Live table at the top of the Dashboard: vehicles connected to SupportProxy in the last minute. Refreshed by htmx."""
    settings = request.app.state.settings
    rows = []
    for r in supportsvc.live(db, settings):
        r["position"] = vehiclesvc.last_position(db, r["vehicle"])
        r["passphrase"] = supportsvc.passphrase(settings, r["entry"]) if user.role == "admin" else None
        r["viewer"] = supportsvc.viewer_url(settings, r["entry"])
        rows.append(r)
    return render(request, "_live.html", user=user, rows=rows, host=supportsvc.host(settings), web=supportsvc.web_url(settings))


def dashboard(request: Request, period: str, user: User, db: Session):
    """What has happened lately: flights, uploads and anything a person needs to look at."""
    if period not in ("day", "week", "month", "all"):
        period = "all"
    since = vehiclesvc.period_start(period)  # None = all time
    q = flight_query()
    if since is not None:
        q = q.where((Flight.start_utc >= since) | (Flight.created_at >= since))
    flights = db.scalars(q.order_by(Flight.start_utc.desc().nullslast(), Flight.id.desc()).limit(5000)).all()
    flown = [f for f in flights if f.start_utc and (since is None or f.start_utc >= since)]
    uploads = select(func.count()).select_from(File).where(File.processor_name.is_(None))
    failed = select(func.count()).select_from(Job).where(Job.state == "failed")
    if since is not None:
        uploads, failed = uploads.where(File.created_at >= since), failed.where(Job.finished_at >= since)
    tiles = {
        "flights": len(flown),
        "duration": sum((filesvc.num((f.summary or {}).get("duration_s")) or 0) for f in flown),
        "distance": sum((filesvc.num((f.summary or {}).get("distance_m")) or 0) for f in flown),
        "vehicles": len({f.vehicle_id for f in flown}),
        "uploads": db.scalar(uploads) or 0,
        "queued": db.scalar(select(func.count()).select_from(Job).where(Job.state.in_(("queued", "running")))) or 0,
    }
    # vehicles flown in the period, with the same columns as the Vehicles page
    per_vehicle: dict[int, dict] = {}
    for f in flown:
        o = per_vehicle.setdefault(f.vehicle_id, {"flights": 0, "duration": 0.0, "distance": 0.0, "last": None, "files": 0})
        o["flights"] += 1
        o["duration"] += (filesvc.num((f.summary or {}).get("duration_s")) or 0)
        o["distance"] += (filesvc.num((f.summary or {}).get("distance_m")) or 0)
        o["last"] = max(o["last"], f.start_utc) if o["last"] else f.start_utc
    vehicles_flown = [vehicle_row(f.vehicle, per_vehicle[f.vehicle_id]) for f in
                      {f.vehicle_id: f for f in flown}.values()]
    # things that need a person
    pending = []
    for v in db.scalars(select(Vehicle).where(Vehicle.status == "pending").order_by(Vehicle.created_at.desc())):
        pending.append({"v": v, "flights": db.scalar(select(func.count()).select_from(Flight).where(Flight.vehicle_id == v.id)),
                        "same_as": vehiclesvc.other_vehicles_with_autopilot(db, v)})
    new_autopilots = []
    for v in db.scalars(select(Vehicle).where(Vehicle.status == "active")):
        if len(v.autopilots) > 1:
            new_autopilots += [{"v": v, "ap": a} for a in v.autopilots[1:] if since is None or a.first_seen >= since]
    new_files = select(File).options(joinedload(File.vehicle), joinedload(File.flight)).where(File.processor_name.is_(None))
    if since is not None:
        new_files = new_files.where(File.created_at >= since)
    files_ = db.scalars(new_files.order_by(File.created_at.desc(), File.id.desc()).limit(500)).all()
    no_flight = db.scalar(select(func.count()).select_from(File).where(File.processor_name.is_(None), File.flight_id.is_(None))) or 0
    return render(request, "dashboard.html", user=user, period=period, tiles=tiles, pending=pending, no_flight=no_flight,
                  file_rows=[file_row(f) for f in files_], file_columns=ALL_FILE_COLUMNS,
                  new_autopilots=new_autopilots, failed_jobs=db.scalar(failed) or 0,
                  flight_rows=[flight_row(f) for f in flights], flight_columns=FLIGHT_COLUMNS,
                  vehicle_rows=vehicles_flown, vehicle_columns=VEHICLE_COLUMNS,
                  can_confirm=user.role in ("admin", "member"),
                  cert_problem=supportsvc.cert_problem(request.app.state.settings) if user.role == "admin" else None)
