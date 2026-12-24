"""Editing a file's vehicle, folder and flight."""
from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import File, Flight, Job, Vehicle
from app.services import files as filesvc
from app.services import vehicles as vehiclesvc


class MoveError(ValueError):
    """The requested change cannot be made; the message is shown to the user."""


def descendants(db: Session, root: File) -> list[File]:
    """Files derived (directly or not) from ``root``."""
    candidates = list(db.scalars(select(File).where(File.vehicle_id == root.vehicle_id, File.parent_ids.is_not(None))))
    found: list[File] = []
    frontier = {root.id}
    while frontier:
        nxt = [c for c in candidates if c not in found and frontier & set(c.parent_ids or [])]
        found += nxt
        frontier = {c.id for c in nxt}
    return found


def parse_flight_number(text: str) -> int | None:
    """``"#7"``, ``"7"`` or ``"flight 7"`` -> 7; blank -> None."""
    t = (text or "").strip().lstrip("#").strip()
    if not t or t in ("-", "—", "none"):
        return None
    if not t.isdigit():
        raise MoveError("The flight must be a number such as 7 (or blank for none).")
    return int(t)


def _place(db: Session, f: File, vehicle: Vehicle, path: str, *, strict: bool) -> str:
    clash = filesvc.find_file(db, vehicle.id, path)
    if clash is not None and clash.id != f.id:
        if strict:
            raise MoveError(f"{path} already exists. Rename or move that file first.")
        path = filesvc.unique_path(db, vehicle.id, path, f.sha256)
    f.vehicle_id, f.path = vehicle.id, path
    db.flush()
    return path


def update_file(db: Session, settings: Settings, file: File, vehicle: Vehicle, folder: str,
                flight_id: int | None, new_flight: bool = False) -> None:
    """Give ``file`` a new vehicle, folder (below the vehicle) and/or flight.

    Files derived from it follow it. Moving a file to another vehicle while leaving it in its flight moves the
    whole flight (all its files) too, since a flight belongs to one vehicle. Raises MoveError."""
    folder = (folder or "").strip().strip("/")
    full = f"{vehicle.name}/{folder}" if folder else vehicle.name
    try:
        new_path = filesvc.validate_path(full, file.name, settings)
    except filesvc.PathError as e:
        raise MoveError("That is not a valid folder name.") from e
    old_vehicle, old_flight = db.get(Vehicle, file.vehicle_id), file.flight
    flight = None
    if new_flight or flight_id is not None:
        if flight_id is not None and not 0 < flight_id < 1_000_000_000:
            raise MoveError("The flight number must be a positive number.")
        flight = None if new_flight else db.get(Flight, flight_id)
        if flight is None:  # any number may be used: this makes that flight, for this vehicle
            m = file.meta or {}
            flight = Flight(id=flight_id, vehicle_id=vehicle.id, start_utc=filesvc.parse_utc(m.get("start_utc")),
                            summary={k: m[k] for k in ("vehicle_type", "firmware_version") if isinstance(m.get(k), str)}
                            | {k: filesvc.num(m[k]) for k in ("duration_s", "distance_m") if filesvc.num(m.get(k)) is not None}
                            | ({"autopilot": m["autopilot"]} if isinstance(m.get("autopilot"), dict) else {}))
            db.add(flight)
            db.flush()
            if flight_id is not None and db.get_bind().dialect.name == "postgresql":
                # an explicit id does not advance the sequence; raise it, never lower it
                seq = db.scalar(text("SELECT pg_get_serial_sequence('flights', 'id')"))
                db.execute(text(f"SELECT setval(:s, GREATEST(:m, (SELECT last_value FROM {seq})))"),
                           {"s": seq, "m": flight.id})
            flight_id = flight.id
    changed_vehicle = vehicle.id != file.vehicle_id
    whole_flight = changed_vehicle and old_flight is not None and flight_id == old_flight.id
    # a flight made for a pending (not yet confirmed) vehicle may be claimed by a real one: it comes along
    adopt = (flight is not None and not whole_flight and flight.vehicle_id != vehicle.id
             and flight.vehicle.status == "pending" and vehicle.status != "pending")
    flight_home = flight.vehicle if adopt else None
    if flight is not None and not whole_flight and not adopt and flight.vehicle_id != vehicle.id:
        raise MoveError(f"Flight #{flight.id} belongs to {flight.vehicle.name}, not {vehicle.name}.")

    old_dir, old_name_prefix = file.folder, f"{old_vehicle.name}/"
    kids = descendants(db, file)
    old_derived = f"{old_dir}/.derived/{file.name}/"
    moved: list[File] = [file, *kids]

    if new_path != file.path or changed_vehicle:
        new_derived = f"{full}/.derived/{file.name}/"
        old_flight_id = file.flight_id
        _place(db, file, vehicle, new_path, strict=True)
        for k in kids:
            rel = k.path[len(old_derived):] if k.path.startswith(old_derived) else None
            _place(db, k, vehicle, new_derived + rel if rel is not None else
                   (vehicle.name + "/" + k.path[len(old_name_prefix):]), strict=False)
    else:
        old_flight_id = file.flight_id

    carry = old_flight if whole_flight else (flight if adopt else None)
    if carry is not None:  # the rest of the flight changes vehicle with it (each keeps its folder)
        old_prefix = f"{(flight_home or old_vehicle).name}/"
        mates = [m for m in carry.files if m not in moved]
        for m in list(mates):
            mates += [d for d in descendants(db, m) if d not in mates and d not in moved]
        renamed: dict[str, str] = {}  # derived folder of a mate that got a ~hash name -> its new folder
        mates.sort(key=lambda x: len(x.path))  # a mate comes before its own outputs
        for m in mates:
            rest = m.path[len(old_prefix):] if m.path.startswith(old_prefix) else m.path
            want = f"{vehicle.name}/{rest}"
            for was, now in renamed.items():
                if want.startswith(was):
                    want = now + want[len(was):]
                    break
            got = _place(db, m, vehicle, want, strict=False)
            if got != want and "/" in want:
                d = want.rsplit("/", 1)[0] + "/.derived/"
                renamed[d + want.rsplit("/", 1)[1] + "/"] = d + got.rsplit("/", 1)[1] + "/"
        moved += mates
        carry.vehicle_id = vehicle.id
    if not whole_flight:
        chosen = flight.id if flight else None
        file.flight_id = chosen
        if file.meta.get("auto_flight") and chosen != old_flight_id:  # a person picked another flight
            file.meta = {k: v for k, v in file.meta.items() if k != "auto_flight"}
        for k in kids:
            if k.flight_id == old_flight_id and not k.meta.get("own_flight"):
                k.flight_id = file.flight_id

    for m in moved:  # a file never stays in a flight that belongs to another vehicle
        if m.flight_id is not None:
            fl = db.get(Flight, m.flight_id)
            if fl is not None and fl.vehicle_id != vehicle.id and not (
                    changed_vehicle and all(x.id in {y.id for y in moved} for x in fl.files)):
                m.flight_id = None
    if changed_vehicle:  # flights made from a split log go with their files, unless other files keep them where they are
        moved_ids = {m.id for m in moved}
        for fid in {m.flight_id for m in moved if m.flight_id is not None}:
            fl = db.get(Flight, fid)
            if fl is not None and fl.vehicle_id != vehicle.id and all(x.id in moved_ids for x in fl.files):
                fl.vehicle_id = vehicle.id
                vehiclesvc.learn_from_flight(db, vehicle, fl)  # a split log has no flight of its own to learn from
        db.flush()
    if changed_vehicle or carry is not None:
        ids = [m.id for m in moved]
        vehiclesvc.retarget_jobs(db, list(db.scalars(select(Job).where(Job.file_id.in_(ids)))), vehicle.id)
    db.flush()
    db.expire(file, ["flight"])  # the flight id may have changed
    summary = {**file.meta, **((file.flight.summary if file.flight is not None else None) or {})}
    vehiclesvc.learn_from_summary(db, vehicle, summary, file.flight.start_utc if file.flight is not None else None,
                                  file.flight.end_utc if file.flight is not None else None)
    if changed_vehicle:
        vehiclesvc.drop_if_empty_pending(db, old_vehicle)
    if flight_home is not None and flight_home.id != old_vehicle.id:
        vehiclesvc.drop_if_empty_pending(db, flight_home)
