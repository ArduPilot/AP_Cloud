#!/usr/bin/env python3
# match: *.tlog
# produces: flight-split
# class: light
# timeout: 900
# network: no
"""Split a MAVLink .tlog into flights by arm/disarm. Each flight gets a summary, track and,
when the log holds several flights, its own tlog file."""
import struct
import sys

from pymavlink import mavutil

import _lib

ARMED = mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED


def is_vehicle_heartbeat(m):
    return m.type not in (mavutil.mavlink.MAV_TYPE_GCS, mavutil.mavlink.MAV_TYPE_ONBOARD_CONTROLLER) \
        and m.autopilot != mavutil.mavlink.MAV_AUTOPILOT_INVALID


def main():
    path, meta, out = _lib.load_args()
    log = mavutil.mavlink_connection(path, robust_parsing=True, dialect="ardupilotmega")
    flights, cur, armed = [], None, False
    first_ts = last_ts = None
    sysid = None
    sysids = set()
    vtype = None
    autopilot = None
    while True:
        m = log.recv_match()
        if m is None:
            break
        ts = getattr(m, "_timestamp", None)
        if not ts or ts < 1e9:
            continue
        first_ts = first_ts or ts
        last_ts = ts
        t = m.get_type()
        if t == "STATUSTEXT" and autopilot is None:  # boot banner: "CubeOrange 0034002B 32385110 31333631"
            autopilot = _lib.parse_fc_string(m.text)
        if t == "HEARTBEAT" and is_vehicle_heartbeat(m):
            sysid = m.get_srcSystem()
            sysids.add(sysid)
            name = mavutil.mavlink.enums["MAV_TYPE"][m.type].name if m.type in mavutil.mavlink.enums["MAV_TYPE"] else str(m.type)
            vtype = _lib.vehicle_class_from_mav_type(name) or name.replace("MAV_TYPE_", "").lower()
            now_armed = bool(m.base_mode & ARMED)
            if now_armed and not armed:
                cur = {"start": ts, "end": ts, "pts": [], "msgs": []}
            if cur is not None:
                cur["end"] = ts
            if armed and not now_armed and cur is not None:
                flights.append(cur)
                cur = None
            armed = now_armed
        if cur is not None:
            cur["end"] = ts
            cur["msgs"].append((ts, bytes(m.get_msgbuf())))
            if t == "GLOBAL_POSITION_INT" and (m.lat or m.lon):
                cur["pts"].append((m.lon / 1e7, m.lat / 1e7, m.alt / 1000.0))
    if cur is not None:  # log ended while armed
        flights.append(cur)

    from datetime import datetime, timezone
    if len(sysids) > 1:  # two aircraft on one link: one arm state and banner cannot serve both, so make no flights
        autopilot, flights = None, []
    result_flights = []
    split = len(flights) > 1
    for i, f in enumerate(flights, 1):
        start = datetime.fromtimestamp(f["start"], timezone.utc)
        end = datetime.fromtimestamp(f["end"], timezone.utc)
        pts = f["pts"][::5] if len(f["pts"]) > 2000 else f["pts"]
        summary = {"duration_s": round(f["end"] - f["start"], 1),
                   "distance_m": round(_lib.path_distance(pts)) if len(pts) > 1 else 0,
                   "bbox": _lib.bbox(f["pts"]), "vehicle_type": vtype, "sysid": sysid, "autopilot": autopilot, "source": "tlog"}
        entry = {"start_utc": _lib.iso(start), "end_utc": _lib.iso(end), "summary": summary,
                 "track": _lib.track_geojson(_lib.simplify(pts)), "attach_input": not split}
        if split:
            name = f"flight-{i}.tlog"
            with open(f"{out}/{name}", "wb") as fh:
                for ts, buf in f["msgs"]:
                    fh.write(struct.pack(">Q", int(ts * 1e6)) + buf)
            entry["outputs"] = [name]
        result_flights.append(entry)
        f.pop("msgs")
    meta_out = {"flights_found": len(flights), "sysid": sysid}
    if len(sysids) > 1:
        meta_out["mixed_aircraft"] = True
    if first_ts:
        meta_out["log_start_utc"] = _lib.iso(datetime.fromtimestamp(first_ts, timezone.utc))
        meta_out["log_end_utc"] = _lib.iso(datetime.fromtimestamp(last_ts, timezone.utc))
    if len(flights) == 1:
        meta_out["start_utc"], meta_out["end_utc"] = result_flights[0]["start_utc"], result_flights[0]["end_utc"]
    outmeta = {f"flight-{i}.tlog": {"kind": "tlog", "start_utc": r["start_utc"], "end_utc": r["end_utc"]}
               for i, r in enumerate(result_flights, 1)} if split else {}
    _lib.write_result(out, {"file_metadata": meta_out, "flights": result_flights, "output_metadata": outmeta})
    print(f"{len(flights)} flight(s) found")


main()
