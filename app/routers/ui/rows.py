"""Grid rows and columns: plain JSON for static/grid.js. One definition per kind of list, reused by every page that shows it."""
from __future__ import annotations

from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models import File, Flight, User, Vehicle
from app.services import files as filesvc
from app.routers.ui.common import image_url, iso


def flight_row(f: Flight) -> dict:
    s = f.summary or {}
    return {"id": f.id, "url": f"/flights?flight={f.id}", "start": iso(f.start_utc), "vehicle": f.vehicle.name,
            "vehicle_url": f"/vehicles/{f.vehicle_id}", "duration": filesvc.num(s.get("duration_s")), "distance": filesvc.num(s.get("distance_m")),
            "board": (s.get("autopilot") or {}).get("board"),
            "firmware": " ".join(x for x in (s.get("vehicle_type"), s.get("firmware_version")) if x) or None,
            "files": len(f.files)}


FLIGHT_COLUMNS = [  # one definition: every list of flights has these columns in this order
    {"title": "Flight", "field": "id", "type": "ref", "prefix": "#", "href": "url", "width": 95},
    {"title": "Date", "field": "start", "type": "datetime", "width": 155},
    {"title": "Vehicle", "field": "vehicle", "type": "link", "href": "vehicle_url"},
    {"title": "Duration", "field": "duration", "type": "duration", "width": 125},
    {"title": "Distance", "field": "distance", "type": "km", "width": 125},
    {"title": "Autopilot", "field": "board"},
    {"title": "Firmware", "field": "firmware"},
    {"title": "Files", "field": "files", "type": "number", "width": 85},
]


def flight_query():
    return select(Flight).options(joinedload(Flight.vehicle), selectinload(Flight.files))


def vehicle_overview(db: Session) -> dict[int, dict]:
    """Per-vehicle flight count, total time/distance, last flight and file count, in a few queries."""
    out: dict[int, dict] = {}
    for vid, start, summary in db.execute(select(Flight.vehicle_id, Flight.start_utc, Flight.summary)):
        o = out.setdefault(vid, {"flights": 0, "duration": 0.0, "distance": 0.0, "last": None, "files": 0, "uploaded": None})
        o["flights"] += 1
        o["duration"] += (filesvc.num((summary or {}).get("duration_s")) or 0)
        o["distance"] += (filesvc.num((summary or {}).get("distance_m")) or 0)
        if start and (o["last"] is None or start > o["last"]):
            o["last"] = start
    for vid, n, last in db.execute(select(File.vehicle_id, func.count(), func.max(File.created_at)).group_by(File.vehicle_id)):
        o = out.setdefault(vid, {"flights": 0, "duration": 0.0, "distance": 0.0, "last": None, "files": 0, "uploaded": None})
        o["files"], o["uploaded"] = n, last
    return out


def vehicle_row(v: Vehicle, o: dict | None) -> dict:
    o = o or {}
    return {"id": v.id, "url": f"/vehicles/{v.id}", "image": image_url(v), "name": v.name,
            "type": v.vehicle_type, "status": v.status, "flights": o.get("flights", 0),
            "duration": o.get("duration") or None, "last": iso(o.get("last")), "files": o.get("files", 0),
            "board": ", ".join(dict.fromkeys(a.board for a in v.autopilots if a.board)) or None}


VEHICLE_COLUMNS = [
    {"title": "", "field": "image", "type": "image", "width": 60},
    {"title": "Name", "field": "name", "type": "link", "href": "url", "minWidth": 140},
    {"title": "Type", "field": "type", "width": 95},
    {"title": "Status", "field": "status", "width": 95},
    {"title": "Flights", "field": "flights", "type": "number", "width": 95},
    {"title": "Flight time", "field": "duration", "type": "duration", "width": 130},
    {"title": "Last flight", "field": "last", "type": "datetime", "width": 165},
    {"title": "Autopilot", "field": "board"},
]


FILE_COLUMNS = [
    {"title": "Filename", "field": "name", "type": "link", "href": "link", "minWidth": 200},
    {"title": "File Type", "field": "kind", "width": 125},
    {"title": "Size", "field": "size", "type": "size", "width": 105},
    {"title": "Flight date", "field": "flight_date", "type": "datetime", "width": 155},
    {"title": "Uploaded", "field": "created", "type": "datetime", "width": 155},
    {"title": "Flight", "field": "flight_id", "type": "ref", "prefix": "#", "href": "flight_url", "width": 95},
]


# the list of every file: also says which vehicle and folder, and can be filtered by typing in the headers
ALL_FILE_COLUMNS = [
    {"title": "Filename", "field": "name", "type": "link", "href": "link", "minWidth": 180},
    {"title": "Vehicle", "field": "vehicle", "type": "link", "href": "vehicle_url", "width": 140},
    {"title": "Folder", "field": "folder", "type": "link", "href": "folder_url", "minWidth": 140},
    *FILE_COLUMNS[1:],
]


def file_row(f: File) -> dict:
    """A file for the grids. *Flight date* is when it was recorded (its flight, else the time in its own
    metadata); *Uploaded* is when the server received it."""
    when = f.flight.start_utc if f.flight is not None and f.flight.start_utc else filesvc.parse_utc(f.meta.get("start_utc"))
    vname = f.vehicle.name
    rel = f.folder[len(vname) + 1:] if f.folder.startswith(vname + "/") else ""
    return {"id": f.id, "url": f"/files?file={f.id}", "name": f.name, "link": f"/f/{f.id}/{quote(f.name)}", "kind": f.kind, "size": f.size,
            "flight_date": iso(when), "created": iso(f.created_at),
            "flight_id": f.flight_id,
            "flight_url": f"/flights?flight={f.flight_id}" if f.flight_id else None,
            "vehicle": vname, "vehicle_url": f"/vehicles/{f.vehicle_id}", "folder": rel or "/",
            "folder_url": f"/files/{quote(vname)}/{quote(rel)}" if rel else f"/files/{quote(vname)}"}


def file_query():
    return select(File).options(joinedload(File.vehicle), joinedload(File.flight))


UPLOAD_COLUMNS = [
    {"title": "Filename", "field": "name", "type": "link", "href": "link", "minWidth": 180},
    {"title": "Vehicle", "field": "vehicle", "type": "link", "href": "vehicle_url", "width": 150},
    {"title": "Folder", "field": "folder", "type": "link", "href": "folder_url", "minWidth": 120},
    {"title": "File Type", "field": "kind", "width": 125},
    {"title": "Size", "field": "size", "type": "size", "width": 105},
    {"title": "Flight date", "field": "flight_date", "type": "datetime", "width": 155},
    {"title": "Flight", "field": "flight_id", "type": "ref", "prefix": "#", "href": "flight_url", "width": 95},
    {"title": "Status", "field": "status", "width": 115},
]


USER_COLUMNS = [
    {"title": "Email", "field": "email", "minWidth": 220},
    {"title": "Name", "field": "name"},
    {"title": "Role", "field": "role", "width": 110},
    {"title": "Sign-in", "field": "provider"},
    {"title": "Added", "field": "created", "type": "datetime", "width": 165},
]


def user_row(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.display_name, "role": u.role, "created": iso(u.created_at),
            "provider": u.oidc_issuer or "invited, not signed in yet"}
