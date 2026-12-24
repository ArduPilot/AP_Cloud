#!/usr/bin/env python3
# match: *.bin
# produces: flight-summary
# class: light
# timeout: 900
# network: no
"""Summarise an ArduPilot DataFlash .bin: UTC range, duration, distance, bbox, firmware, track."""
import re
import sys

from pymavlink import mavutil

import _lib

FIRMWARE = r"(Ardu\w+|Blimp|AntennaTracker|AP_Periph)"
BOOT_MSGS = 40  # the firmware banner, OS, board + CPU id lines are among the first messages


def main():
    path, meta, out = _lib.load_args()
    log = mavutil.mavlink_connection(path, notimestamps=True)
    pts, first_utc, last_utc = [], None, None
    first_us = last_us = None
    version = firmware = git = autopilot = None
    nmsg = 0
    while True:
        m = log.recv_match(type=["GPS", "MSG", "VER"])
        if m is None:
            break
        t = m.get_type()
        if t == "GPS":
            if getattr(m, "Status", 0) < 3 or (m.Lat == 0 and m.Lng == 0):
                continue
            us = getattr(m, "TimeUS", None)
            if first_us is None:
                first_us = us
            last_us = us
            if getattr(m, "GWk", 0):
                utc = _lib.gps_to_utc(m.GWk, m.GMS)
                first_utc = first_utc or utc
                last_utc = utc
            pts.append((m.Lng, m.Lat, m.Alt))
        elif t == "MSG" and nmsg < BOOT_MSGS:
            nmsg += 1
            if version is None:
                mt = re.match(FIRMWARE + r"\s+V?([\w.\-]+)\s*\(?(\w+)?", str(m.Message))
                if mt:
                    firmware, version, git = mt.group(1), mt.group(2), mt.group(3)
            if autopilot is None:  # e.g. "CubeOrange 0034002B 32385110 31333631"
                autopilot = _lib.parse_fc_string(m.Message)
    sysid = None
    try:
        sysid = int(log.params.get("SYSID_THISMAV")) if log.params.get("SYSID_THISMAV") is not None else None
    except Exception:
        pass
    vtype = _lib.vehicle_class_from_firmware(firmware, log.params) or (firmware or "").lower() or None
    if first_utc and last_utc:
        duration = (last_utc - first_utc).total_seconds()
    elif first_us is not None:
        duration = (last_us - first_us) / 1e6
    else:
        duration = None
    sampled = pts[::5] if len(pts) > 2000 else pts  # GPS is typically 5-10 Hz
    summary = {"duration_s": round(duration, 1) if duration is not None else None,
               "distance_m": round(_lib.path_distance(sampled)) if len(sampled) > 1 else 0,
               "bbox": _lib.bbox(pts), "firmware_version": version, "firmware_git": git,
               "vehicle_type": vtype, "sysid": sysid, "autopilot": autopilot, "source": "bin"}
    result = {"file_metadata": {"start_utc": _lib.iso(first_utc), "end_utc": _lib.iso(last_utc), **summary}}
    if first_utc or pts:
        result["flights"] = [{"start_utc": _lib.iso(first_utc), "end_utc": _lib.iso(last_utc), "summary": summary,
                              "track": _lib.track_geojson(_lib.simplify(sampled)), "attach_input": True}]
    else:
        print("no GPS fix found; no flight created", file=sys.stderr)
    _lib.write_result(out, result)
    print(f"{vtype} {version} duration={summary['duration_s']} points={len(pts)}")


main()
