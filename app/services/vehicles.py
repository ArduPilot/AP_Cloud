"""Vehicles: autopilot (CPU id) bookkeeping, pending vehicles and per-vehicle statistics."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import VEHICLE_TYPES, File, Flight, Job, UploadSession, Vehicle, VehicleAutopilot, utcnow
from app.services import files as filesvc


def learn_from_flight(db: Session, vehicle: Vehicle, flight: Flight) -> None:
    """Record the flight's autopilot against the vehicle and fill in the vehicle type if unset."""
    learn_from_summary(db, vehicle, flight.summary or {}, flight.start_utc, flight.end_utc)


def learn_from_summary(db: Session, vehicle: Vehicle, summary: dict, start: datetime | None = None,
                       end: datetime | None = None) -> None:
    """Link the autopilot (CPU id) named in a log summary to ``vehicle`` and learn its type.

    Works for a log without a flight too (a bench log has no GPS fix, but still names its autopilot).
    A vehicle may accumulate several autopilots (the board gets replaced); each CPU id is stored once.
    """
    vtype = summary.get("vehicle_type")
    if vehicle.vehicle_type is None and vtype in VEHICLE_TYPES:
        vehicle.vehicle_type = vtype
    ap = summary.get("autopilot")
    cpu = ap.get("cpu_id") if isinstance(ap, dict) else None
    if not cpu:
        return
    seen = end or start or utcnow()
    row = db.scalar(select(VehicleAutopilot).where(VehicleAutopilot.vehicle_id == vehicle.id,
                                                   VehicleAutopilot.cpu_id == cpu))
    if row is None:
        db.add(VehicleAutopilot(vehicle_id=vehicle.id, cpu_id=cpu, board=str(ap.get("board") or "")[:64],
                                first_seen=start or seen, last_seen=seen))
        db.flush()
        return
    if row.last_seen is None or seen > row.last_seen:
        row.last_seen = seen
    if start and start < row.first_seen:
        row.first_seen = start
    if ap.get("board") and not row.board:
        row.board = str(ap["board"])[:64]


def other_vehicles_with_autopilot(db: Session, vehicle: Vehicle) -> list[Vehicle]:
    """Other vehicles that have used any of this vehicle's autopilots (likely the same physical vehicle)."""
    cpus = [a.cpu_id for a in vehicle.autopilots]
    if not cpus:
        return []
    q = (select(Vehicle).join(VehicleAutopilot, VehicleAutopilot.vehicle_id == Vehicle.id)
         .where(VehicleAutopilot.cpu_id.in_(cpus), Vehicle.id != vehicle.id).distinct().order_by(Vehicle.name))
    return list(db.scalars(q))


def get_or_create_pending(db: Session, name: str) -> Vehicle:
    """The vehicle called ``name``; created as *pending* (awaiting confirmation) when unknown."""
    v = db.scalar(select(Vehicle).where(Vehicle.name == name))
    if v is None:
        v = Vehicle(name=name, status="pending")
        db.add(v)
        db.flush()
    return v


@dataclass
class VehicleStats:
    flights: int = 0
    duration_s: float = 0.0
    distance_m: float = 0.0
    files: int = 0
    last_flight: Flight | None = None
    firmware: str | None = None  # e.g. "plane 4.5.1", from the most recent flight that recorded one
    last_location: tuple[float, float] | None = None  # (lat, lon) of the last point of the last tracked flight


def _end_point(flight: Flight) -> tuple[float, float] | None:
    coords = ((flight.track or {}).get("geometry") or {}).get("coordinates")
    if coords:
        return coords[-1][1], coords[-1][0]
    bbox = (flight.summary or {}).get("bbox")  # W S E N
    if bbox and len(bbox) == 4:
        return (bbox[1] + bbox[3]) / 2, (bbox[0] + bbox[2]) / 2
    return None


def last_position(db: Session, vehicle: Vehicle) -> tuple[float, float, int] | None:
    """(lat, lon, flight id) of the end of the vehicle's most recent flight that has a position."""
    for f in db.scalars(select(Flight).where(Flight.vehicle_id == vehicle.id)
                        .order_by(Flight.start_utc.desc().nullslast(), Flight.id.desc())):
        p = _end_point(f)
        if p:
            return p[0], p[1], f.id
    return None


def vehicle_stats(db: Session, vehicle: Vehicle) -> VehicleStats:
    st = VehicleStats()
    st.files = db.scalar(select(func.count()).select_from(File).where(File.vehicle_id == vehicle.id)) or 0
    flights = db.scalars(select(Flight).where(Flight.vehicle_id == vehicle.id)
                         .order_by(Flight.start_utc.desc().nullslast(), Flight.id.desc())).all()
    st.flights = len(flights)
    for f in flights:
        st.duration_s += (filesvc.num((f.summary or {}).get("duration_s")) or 0)
        st.distance_m += (filesvc.num((f.summary or {}).get("distance_m")) or 0)
    for f in flights:
        ver = (f.summary or {}).get("firmware_version")
        if ver:
            st.firmware = " ".join(x for x in ((f.summary or {}).get("vehicle_type"), ver) if x)
            break
    if flights:
        st.last_flight = flights[0]
        for f in flights:  # the most recent flight that has a position
            st.last_location = _end_point(f)
            if st.last_location:
                break
    return st


def period_start(period: str, now: datetime | None = None) -> datetime | None:
    """Start of a dashboard period, or None for "all" (no date limit)."""
    if period == "all":
        return None
    days = {"day": 1, "week": 7, "month": 30}.get(period, 7)
    return (now or utcnow()) - timedelta(days=days)


def retarget_jobs(db: Session, jobs: list[Job], vehicle_id: int) -> None:
    """Point jobs at another vehicle. Jobs are unique per (vehicle, input, processor): a duplicate is dropped."""
    for j in jobs:
        twin = db.scalar(select(Job).where(Job.vehicle_id == vehicle_id, Job.input_sha256 == j.input_sha256,
                                           Job.processor == j.processor, Job.processor_hash == j.processor_hash,
                                           Job.id != j.id))
        if twin is None:
            j.vehicle_id = vehicle_id
        else:
            db.delete(j)
        db.flush()


def drop_if_empty_pending(db: Session, vehicle: Vehicle | None) -> None:
    """A pending vehicle that no longer holds any file or flight has nothing left to confirm."""
    if vehicle is None or vehicle.status != "pending" or vehicle.tokens:
        return
    if db.scalar(select(func.count()).select_from(File).where(File.vehicle_id == vehicle.id)) or \
            db.scalar(select(func.count()).select_from(Flight).where(Flight.vehicle_id == vehicle.id)) or \
            db.scalar(select(func.count()).select_from(UploadSession).where(UploadSession.vehicle_id == vehicle.id)):
        return
    db.expire(vehicle)
    db.delete(vehicle)
    db.flush()


MATCH_MARGIN_S = 120  # as Settings.flight_match_margin_s


def merge_vehicle(db: Session, src: Vehicle, dst: Vehicle, storage=None) -> None:
    """Move everything of ``src`` (files, flights, jobs, autopilots) into ``dst`` and delete ``src``.

    Logical paths embed the vehicle name, so they are rewritten; a path already taken in ``dst`` keeps both
    files (the moved one gets the usual ``~hash`` suffix). Stored objects do not move."""
    old, new = src.name + "/", dst.name + "/"
    kept: dict[int, int] = {}  # deleted duplicate -> the file that stays
    incoming: list[File] = []
    renamed: dict[str, str] = {}  # derived-output folder of a parent that got a ~hash name -> its new folder
    for f in sorted(db.scalars(select(File).where(File.vehicle_id == src.id)), key=lambda x: len(x.path)):
        path = new + f.path[len(old):] if f.path.startswith(old) else f.path
        for was, now in renamed.items():  # parents sort first: their outputs follow the new name
            if path.startswith(was):
                path = now + path[len(was):]
                break
        same = filesvc.find_stored(db, dst.id, path, f.sha256)  # at path, or already kept under its ~hash name
        if same is not None and same.sha256 == f.sha256:  # the destination already holds this very file
            kept[f.id] = same.id
            if same.path != path and "/" in path:  # its outputs sit under the kept copy's name
                d = path.rsplit("/", 1)[0] + "/.derived/"
                renamed[d + path.rsplit("/", 1)[1] + "/"] = d + same.path.rsplit("/", 1)[1] + "/"
            if f.flight_id is not None and same.flight_id is None:
                same.flight_id = f.flight_id
            if storage is not None:
                db.info.setdefault("purge_after_commit", []).append((storage, f.storage_key))
            db.delete(f)
            db.flush()
            continue
        if filesvc.find_file(db, dst.id, path):
            moved = filesvc.unique_path(db, dst.id, path, f.sha256)
            if "/" in path:
                d = path.rsplit("/", 1)[0] + "/.derived/"
                renamed[d + path.rsplit("/", 1)[1] + "/"] = d + moved.rsplit("/", 1)[1] + "/"
            path = moved
        f.path, f.vehicle_id = path, dst.id
        incoming.append(f)
        db.flush()
    if kept:  # outputs of a dropped duplicate now belong to the kept file
        for g in db.scalars(select(File).where(File.vehicle_id == dst.id, File.parent_ids.is_not(None))):
            if any(i in kept for i in g.parent_ids or []):
                g.parent_ids = [kept.get(i, i) for i in g.parent_ids]
        db.flush()
    retarget_jobs(db, list(db.scalars(select(Job).where(Job.vehicle_id == src.id))), dst.id)
    touched: list[Flight] = []
    for fl in list(db.scalars(select(Flight).where(Flight.vehicle_id == src.id))):
        twin = filesvc.find_overlapping_flight(db, dst.id, fl.start_utc, fl.end_utc) if fl.start_utc else None
        a_cpu = ((fl.summary or {}).get("autopilot") or {}).get("cpu_id")
        b_cpu = (((twin.summary if twin else None) or {}).get("autopilot") or {}).get("cpu_id")
        if twin is not None and not (a_cpu and b_cpu and a_cpu != b_cpu):  # the same flight, already known here
            for f in list(fl.files):
                f.flight_id = twin.id
            if fl.start_utc and (twin.start_utc is None or fl.start_utc < twin.start_utc):
                twin.start_utc = fl.start_utc
            if fl.end_utc and (twin.end_utc is None or fl.end_utc > twin.end_utc):
                twin.end_utc = fl.end_utc
            twin.summary = filesvc.merge_summary(twin.summary or {}, fl.summary or {})
            if fl.track:
                twin.track = fl.track
            db.flush()
            touched.append(twin)
            db.expire(fl)
            db.delete(fl)
        else:
            fl.vehicle_id = dst.id
            db.flush()
            touched.append(fl)
    for fl in touched:  # only now are all the moved flights in place to compete for a photo
        filesvc.attach_unattached(db, fl, MATCH_MARGIN_S)
    for f in incoming:  # media without a flight, or placed by time only, may fit a flight the destination has
        if (f.flight_id is None or f.meta.get("auto_flight")) and not f.is_derived and f.meta.get("start_utc"):
            fl = filesvc.find_overlapping_flight(db, dst.id, f.meta.get("start_utc"),
                                                 f.meta.get("end_utc") or f.meta.get("start_utc"), MATCH_MARGIN_S)
            if fl is not None and fl.id != f.flight_id:
                filesvc.auto_place(db, f, fl.id)
    db.flush()
    have = {a.cpu_id: a for a in dst.autopilots}
    for a in list(src.autopilots):
        keep = have.get(a.cpu_id)
        if keep is None:
            db.add(VehicleAutopilot(vehicle_id=dst.id, cpu_id=a.cpu_id, board=a.board,
                                    first_seen=a.first_seen, last_seen=a.last_seen))
        else:
            keep.first_seen, keep.last_seen = min(keep.first_seen, a.first_seen), max(keep.last_seen, a.last_seen)
    if dst.vehicle_type is None:
        dst.vehicle_type = src.vehicle_type
    db.flush()
    db.expire(src)
    db.delete(src)
    db.flush()


def adopt_if_known(db: Session, vehicle_id: int, storage=None) -> Vehicle | None:
    """A pending vehicle whose autopilot already belongs to exactly one confirmed vehicle *is* that vehicle:
    merge it in. Returns the vehicle it was merged into, or None (left for a person to decide).

    The checks run after taking the write lock, so no other job, upload or confirmation can change what they read."""
    db.commit()  # end any read snapshot first
    db.execute(update(Vehicle).where(Vehicle.id == vehicle_id).values(status=Vehicle.status))  # the write lock
    db.expire_all()
    merged = _adopt(db, vehicle_id, storage)
    if merged is None:
        db.commit()
    return merged


def _adopt(db: Session, vehicle_id: int, storage=None) -> Vehicle | None:
    v = db.get(Vehicle, vehicle_id)
    if v is None or v.status != "pending" or not v.autopilots:
        return None
    if db.scalar(select(func.count()).select_from(Job).where(Job.vehicle_id == v.id, Job.job_class != "heavy",
                                                                  Job.state.in_(("queued", "running")))):
        return None  # more of the folder is still being identified: it may hold another aircraft's logs
    if any(f.meta.get("mixed_aircraft") for f in db.scalars(select(File).where(File.vehicle_id == v.id))):
        return None  # a log of two aircraft cannot be filed under one of them
    if v.tokens or db.scalar(select(func.count()).select_from(UploadSession).where(UploadSession.vehicle_id == v.id)):
        return None  # still receiving an upload; the next processed file tries again
    owners = list(db.scalars(
        select(Vehicle).join(VehicleAutopilot, VehicleAutopilot.vehicle_id == Vehicle.id)
        .where(VehicleAutopilot.cpu_id.in_([a.cpu_id for a in v.autopilots]), Vehicle.status == "active",
               Vehicle.id != v.id).distinct()))
    if len(owners) != 1:
        return None
    owned = {a.cpu_id for a in owners[0].autopilots}
    if any(a.cpu_id not in owned for a in v.autopilots):
        return None  # an autopilot of this folder belongs to nobody known: it may be a different vehicle
    merge_vehicle(db, v, owners[0], storage)
    return owners[0]
