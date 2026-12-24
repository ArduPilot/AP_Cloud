"""Helpers shared by the shipped processors (not itself a processor: leading underscore)."""
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone

GPS_EPOCH = datetime(1980, 1, 6, tzinfo=timezone.utc)


def gps_leap_seconds(dt):
    """GPS-UTC offset at a (roughly right) date."""
    table = [(datetime(2017, 1, 1, tzinfo=timezone.utc), 18), (datetime(2015, 7, 1, tzinfo=timezone.utc), 17),
             (datetime(2012, 7, 1, tzinfo=timezone.utc), 16), (datetime(2009, 1, 1, tzinfo=timezone.utc), 15)]
    for since, n in table:
        if dt >= since:
            return n
    return 14


def gps_to_utc(week, ms):
    t = GPS_EPOCH + timedelta(weeks=int(week), milliseconds=int(ms))
    return t - timedelta(seconds=gps_leap_seconds(t))


def haversine(lat1, lon1, lat2, lon2):
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def path_distance(points):
    return sum(haversine(a[1], a[0], b[1], b[0]) for a, b in zip(points, points[1:]))


def _perp(p, a, b):
    # planar approximation is fine for simplification
    x, y = p[0], p[1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx == dy == 0:
        return math.hypot(x - a[0], y - a[1])
    t = max(0, min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(x - (a[0] + t * dx), y - (a[1] + t * dy))


def simplify(points, max_points=400):
    """Douglas-Peucker with the tolerance raised until at most max_points remain."""
    if len(points) <= max_points:
        return list(points)
    lo = [p[0] for p in points]
    la = [p[1] for p in points]
    span = max(max(lo) - min(lo), max(la) - min(la)) or 1e-6
    tol = span / 20000
    while True:
        keep = {0, len(points) - 1}
        stack = [(0, len(points) - 1)]
        while stack:
            i, j = stack.pop()
            dmax, idx = 0, None
            for k in range(i + 1, j):
                d = _perp(points[k], points[i], points[j])
                if d > dmax:
                    dmax, idx = d, k
            if idx is not None and dmax > tol:
                keep.add(idx)
                stack += [(i, idx), (idx, j)]
        if len(keep) <= max_points:
            return [points[i] for i in sorted(keep)]
        tol *= 1.6


def track_geojson(points):
    if len(points) < 2:
        return None
    return {"type": "Feature", "properties": {},
            "geometry": {"type": "LineString", "coordinates": [[round(p[0], 6), round(p[1], 6), round(p[2], 1)] for p in points]}}


def bbox(points):
    if not points:
        return None
    lo, la = [p[0] for p in points], [p[1] for p in points]
    return [round(min(lo), 6), round(min(la), 6), round(max(lo), 6), round(max(la), 6)]  # W S E N


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def load_args():
    if len(sys.argv) != 4:
        sys.exit("usage: script <input> <metadata.json> <output_dir>")
    inp, meta_path, out = sys.argv[1:4]
    with open(meta_path) as f:
        return inp, json.load(f), out


def write_result(out_dir, result):
    with open(f"{out_dir}/result.json", "w") as f:
        json.dump(result, f)


# --- autopilot identity ------------------------------------------------------------------------
# ArduPilot logs the board name and the STM32 unique id (three 32-bit words) at boot, e.g.
# "CubeOrange 0034002B 32385110 31333631". That string, as in WebTools/LogFinder, identifies the
# autopilot; the words alone identify the CPU.
_FC_RE = re.compile(r"^(?P<board>\S+(?: \S+)*?)\s+(?P<cpu>[0-9A-Fa-f]{8}(?:\s+[0-9A-Fa-f]{8}){2})\s*$")


def parse_fc_string(text):
    """``{"board", "cpu_id", "fc_string"}`` for a boot line like ``CubeOrange 0034002B 32385110 31333631``."""
    m = _FC_RE.match(str(text or "").strip())
    if not m:
        return None
    cpu = " ".join(m.group("cpu").upper().split())
    return {"board": m.group("board"), "cpu_id": cpu, "fc_string": f"{m.group('board')} {cpu}"}


_MAV_CLASS = {
    "FIXED_WING": "plane", "FLAPPING_WING": "plane", "VTOL_TAILSITTER_DUOROTOR": "plane",
    "VTOL_TAILSITTER_QUADROTOR": "plane", "VTOL_TILTROTOR": "plane", "VTOL_FIXEDROTOR": "plane",
    "VTOL_TAILSITTER": "plane", "VTOL_TILTWING": "plane",
    "QUADROTOR": "copter", "HEXAROTOR": "copter", "OCTOROTOR": "copter", "TRICOPTER": "copter",
    "COAXIAL": "copter", "DODECAROTOR": "copter", "DECAROTOR": "copter", "HELICOPTER": "heli",
    "GROUND_ROVER": "rover", "SURFACE_BOAT": "boat", "SUBMARINE": "sub", "ANTENNA_TRACKER": "tracker",
    "AIRSHIP": "blimp",
}


def vehicle_class_from_mav_type(name):
    """MAV_TYPE name (any case, with or without the MAV_TYPE_ prefix) -> copter/heli/plane/rover/boat/..."""
    key = str(name).upper().replace("MAV_TYPE_", "")
    return _MAV_CLASS.get(key)


def vehicle_class_from_firmware(firmware, params):
    """ArduPilot firmware name + parameters -> copter/heli/plane/rover/boat/sub/blimp/tracker."""
    base = {"ArduPlane": "plane", "ArduCopter": "copter", "ArduRover": "rover", "ArduSub": "sub",
            "Blimp": "blimp", "AntennaTracker": "tracker"}.get(firmware)
    frame = params.get("FRAME_CLASS")
    if base == "copter" and (frame in (6, 11, 13) or any(k.startswith("H_RSC") for k in params)):
        return "heli"
    if base == "rover" and frame == 2:
        return "boat"
    return base
