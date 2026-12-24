"""The Flights page: the list, one flight's details below it, the photo gallery and flight sharing."""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import csrf_protect, current_user, get_db
from app.models import File, Flight, Job, User, Vehicle
from app.services import files as filesvc
from app.services import links
from app.services import vehicles as vehiclesvc
from app.routers.ui.common import (share_box, date_filter, pick, panel_html, render)
from app.routers.ui.rows import (FILE_COLUMNS, FLIGHT_COLUMNS, file_query, file_row, flight_query, flight_row)
from app.routers.ui.files import panel_context
router = APIRouter()


@router.get("/flights", response_class=HTMLResponse)
def flights(request: Request, vehicle: str = "", date_from: str = "", date_to: str = "", period: str = "", flight: int = 0,
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = flight_query().order_by(Flight.start_utc.desc().nullslast(), Flight.id.desc())
    vehicle_id = int(vehicle) if vehicle.isdigit() else None  # "" = all vehicles
    if vehicle_id:
        q = q.where(Flight.vehicle_id == vehicle_id)
    period, since, d1, d2_end = date_filter(period, date_from, date_to)
    if since is not None:  # as on the Dashboard: flown in the period, or (no start time) uploaded in it
        q = q.where((Flight.start_utc >= since) | (Flight.created_at >= since))
    if d1:
        q = q.where(Flight.start_utc >= d1)
    if d2_end:
        q = q.where(Flight.start_utc < d2_end)
    rows = db.scalars(q.limit(500)).all()
    if flight and all(f.id != flight for f in rows):  # linked to from elsewhere: show it even if the filters hide it
        extra = db.scalar(flight_query().where(Flight.id == flight))
        if extra is not None:
            rows.insert(0, extra)
    # the grid opens with a flight selected (?flight=ID, else the first row) and its details already below
    chosen = pick(rows, flight)
    return render(request, "flights.html", user=user, flight_rows=[flight_row(f) for f in rows],
                  selected=chosen.id if chosen else None,
                  panel_html=panel_html(request, "_flight_panel.html", user, **flight_panel_context(request, db, user, chosen))
                  if chosen else "",
                  flight_columns=FLIGHT_COLUMNS,
                  vehicles=db.scalars(select(Vehicle).order_by(Vehicle.name)).all(),
                  vehicle_id=vehicle_id, date_from=date_from, date_to=date_to, period=period)


def _file_rows(request: Request, flight: Flight, db: Session) -> list[dict]:
    s = request.app.state.settings
    rows = []
    thumbs = {}
    for f in flight.files:
        if f.meta.get("role") == "thumbnail":
            for pid in f.parent_ids or []:
                thumbs[pid] = f
    logs = [f for f in flight.files if f.kind in ("bin", "tlog") and not f.is_derived]
    for f in sorted(flight.files, key=lambda x: (x.kind, x.path)):
        if f.meta.get("role") == "thumbnail":
            continue
        jobs = db.scalars(select(Job).where(Job.file_id == f.id).order_by(Job.id)).all()
        row = {"file": f, "jobs": jobs, "thumb": thumbs.get(f.id), "links": {}}
        row["links"]["download"] = links.file_path(f)
        row["links"]["viewer"] = links.open_url(s, f, logs[0] if logs else None)
        rows.append(row)
    return rows


def flight_panel_context(request: Request, db: Session, user: User, flight: Flight) -> dict:
    """The details below the Flights grid: the track, and a grid of the flight's files with the first one open."""
    ordered = sorted(flight.files, key=lambda x: (x.created_at, x.id))
    files = [f for f in ordered if f.processor_name is None or (f.kind in ("tlog", "bin") and f.meta.get("role") != "thumbnail")]
    if not files:  # a flight made by splitting a log holds only derived files
        files = [f for f in ordered if f.meta.get("role") != "thumbnail"]
    first = db.scalar(file_query().where(File.id == files[0].id)) if files else None
    return {"flight": flight, "track": flight.track or None, "file_rows": [file_row(f) for f in files],
            "file_columns": FILE_COLUMNS, "selected_file": first.id if first else None,
            "file_panel_html": panel_html(request, "_file_panel.html", **panel_context(request, db, user, first))
            if first else ""}


@router.get("/flights/{flight_id}")
def flight_page(flight_id: int):
    """There is one Flights page: this opens it with the flight selected."""
    return RedirectResponse(f"/flights?flight={flight_id}", status_code=303)


@router.get("/flight-panel/{flight_id}", response_class=HTMLResponse)
def flight_panel(flight_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    flight = db.scalar(flight_query().where(Flight.id == flight_id))
    if flight is None:
        raise HTTPException(404, "flight not found")
    return render(request, "_flight_panel.html", user=user, **flight_panel_context(request, db, user, flight))


@router.get("/flights/{flight_id}/photos", response_class=HTMLResponse)
def gallery(flight_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    flight = db.get(Flight, flight_id)
    if flight is None:
        raise HTTPException(404)
    photos = [r for r in _file_rows(request, flight, db) if r["file"].kind == "photo"]
    return render(request, "gallery.html", user=user, flight=flight, photos=photos,
                  thumb_url=lambda f: links.file_path(f))


@router.post("/flights/{flight_id}/share", response_class=HTMLResponse, dependencies=[Depends(csrf_protect)])
def share_flight(flight_id: int, request: Request, hours: int = Form(168), user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    flight = db.get(Flight, flight_id)
    if flight is None:
        raise HTTPException(404)
    hours = max(1, min(hours, 24 * 365))
    url = links.flight_share_url(request.app.state.settings, flight, hours * 3600)
    return share_box(url, hours)
