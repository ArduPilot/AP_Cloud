#!/usr/bin/env python3
"""Regenerate the small synthetic test fixtures in tests/fixtures/.

Real SITL logs are not required: these are minimal files in the real formats
(DataFlash .bin, MAVLink 2 .tlog, MP4, geotagged JPEG) with known contents.
Flight start: 2026-06-01T03:00:00Z. Run: python tests/make_fixtures.py
"""
import math
import struct
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from PIL import ExifTags, Image

OUT = Path(__file__).parent / "fixtures"
START = datetime(2026, 6, 1, 3, 0, 0, tzinfo=timezone.utc)
GPS_EPOCH = datetime(1980, 1, 6, tzinfo=timezone.utc)
LAT0, LON0 = -35.363261, 149.165230
FC_STRING = "CubeOrange 0034002B 32385110 31333631"  # board name + STM32 unique id, as ArduPilot logs it at boot


def fmt(type_, length, name, formats, labels):
    return b"\xa3\x95\x80" + struct.pack("<BB4s16s64s", type_, length, name.encode(), formats.encode(), labels.encode())


def make_bin(path, gps=True):
    buf = bytearray()
    buf += fmt(128, 89, "FMT", "BBnNZ", "Type,Length,Name,Format,Columns")
    buf += fmt(129, 3 + 8 + 64, "MSG", "QZ", "TimeUS,Message")
    buf += fmt(130, 3 + 8 + 16 + 8, "PARM", "QNff", "TimeUS,Name,Value,Default")
    buf += fmt(131, 3 + 47, "GPS", "QBIHBcLLeffffB", "TimeUS,Status,GMS,GWk,NSats,HDop,Lat,Lng,Alt,Spd,GCrs,VZ,Yaw,U")
    for i, text in enumerate(("ArduPlane V4.5.1 (abcd1234)", "ChibiOS: 1a2b3c4d", FC_STRING, "Param space used: 1234/6144")):
        buf += b"\xa3\x95\x81" + struct.pack("<Q64s", 1_000_000 + i, text.encode())
    buf += b"\xa3\x95\x82" + struct.pack("<Q16sff", 1_000_000, b"SYSID_THISMAV", 7.0, 1.0)
    gps_s = (START - GPS_EPOCH).total_seconds() + 18  # GPS time = UTC + 18 s
    for i in range(0, 600):  # 60 s at 10 Hz; first 1 s without a fix
        t = i / 10
        fix = 3 if (t >= 1 and gps) else 0
        ang = t / 60 * 2 * math.pi
        lat, lon = LAT0 + 0.002 * math.sin(ang), LON0 + 0.002 * (1 - math.cos(ang))
        gs = gps_s + t
        week, ms = int(gs // 604800), int((gs % 604800) * 1000)
        buf += b"\xa3\x95\x83" + struct.pack("<QBIHBhiiiffffB", int(2e6 + t * 1e6), fix, ms, week, 12, 90,
                                            int(lat * 1e7), int(lon * 1e7), 58000, 15.0, 90.0, 0.0, 0.0, 0)
    Path(path).write_bytes(bytes(buf))


def make_tlog(path):
    from pymavlink.dialects.v20 import ardupilotmega as mav2
    mav = mav2.MAVLink(None, srcSystem=1, srcComponent=1)
    out = bytearray()
    base = START.timestamp()

    def add(ts, msg):
        out.extend(struct.pack(">Q", int(ts * 1e6)) + bytes(msg.pack(mav)))

    def hb(ts, armed):
        mode = 81 | (128 if armed else 0)
        add(ts, mav.heartbeat_encode(mav2.MAV_TYPE_FIXED_WING, mav2.MAV_AUTOPILOT_ARDUPILOTMEGA, mode, 0, 4, 3))

    add(base, mav.statustext_encode(mav2.MAV_SEVERITY_INFO, FC_STRING.encode()))  # boot banner
    # two flights: 03:00:10-03:00:50 and 03:10:00-03:10:30, with a GCS heartbeat in between
    for start, end in ((10, 50), (600, 630)):
        for t in range(start - 5, end + 5):
            ts = base + t
            armed = start <= t < end
            hb(ts, armed)
            if armed:
                ang = (t - start) / (end - start) * 2 * math.pi
                add(ts, mav.global_position_int_encode(
                    int(t * 1000), int((LAT0 + 0.003 * math.sin(ang)) * 1e7), int((LON0 + 0.003 * (1 - math.cos(ang))) * 1e7),
                    60000, 50000, 0, 0, 0, 0))
        add(base + end + 1, mav.heartbeat_encode(mav2.MAV_TYPE_GCS, mav2.MAV_AUTOPILOT_INVALID, 0, 0, 4, 3))
    Path(path).write_bytes(bytes(out))


def make_mp4(path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-metadata", "creation_time=2026-06-01T03:00:20Z",
                    str(path)], check=True)


def make_jpeg(path):
    img = Image.new("RGB", (64, 48), (200, 80, 40))
    exif = Image.Exif()
    exif[ExifTags.Base.DateTimeOriginal] = "2026:06:01 13:00:30"  # local, would be wrong as UTC
    exif[ExifTags.IFD.GPSInfo] = {
        1: "S", 2: (35.0, 21.0, 47.74), 3: "E", 4: (149.0, 9.0, 54.83), 5: 0, 6: 580.0,
        7: (3.0, 0.0, 30.0), 29: "2026:06:01",  # GPS UTC time 03:00:30
    }
    img.save(path, "JPEG", exif=exif)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    make_bin(OUT / "short.bin")
    make_tlog(OUT / "two_flights.tlog")
    make_mp4(OUT / "tiny.mp4")
    make_jpeg(OUT / "geotagged.jpg")
    for p in sorted(OUT.iterdir()):
        print(p.name, p.stat().st_size)
