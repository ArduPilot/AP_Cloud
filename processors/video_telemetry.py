#!/usr/bin/env python3
# match: *.mp4 *.mov *.ts *.mkv *.m4v
# produces: video-info
# class: light
# timeout: 600
# network: no
"""Video -> ffprobe metadata, thumbnail, and the recorded flight (UTC range and GPS track).

AP_CameraGimbal writes its telemetry into the video as one JSON object per frame
(``{"schema":"apcg.telemetry.v1","utc_us":...,"position":{"lat_e7":...}}``): in the H.264 SEI of both
.mp4 and .ts. The first and last ``utc_us`` give the real start and end of the recording and the
positions give the track, which is attached to the flight that overlaps it (or makes a new one).
A .ts file has no whole JSON to scan, so its MISB ST0601 KLV stream is read instead. Files without telemetry only get the container metadata and a thumbnail.
"""
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import _lib


def container(path):
    """The demuxer to force, from the file's first bytes. ffmpeg would otherwise guess from the content, and some
    formats (playlists, concat lists) make it open other files that the service can read: only plain containers pass."""
    with open(path, "rb") as f:
        head = f.read(400)
    if head[4:8] == b"ftyp" or head[4:8] in (b"moov", b"mdat", b"free", b"wide"):
        return "mov"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if len(head) > 376 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
        return "mpegts"
    if len(head) > 188 and head[0] == 0x47 and head[188] == 0x47:
        return "mpegts"
    if head[:4] == b"RIFF" and head[8:11] == b"AVI":
        return "avi"
    sys.exit("not a recognised MP4, MOV, MKV, TS or AVI video file")


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-f", container(path), "-print_format", "json", "-show_format", "-show_streams", path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode:
        sys.exit(f"ffprobe failed: {r.stderr[-500:]}")
    return json.loads(r.stdout)


def parse_time(s):
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


MARK = b'{"schema":"apcg.telemetry.v1"'
DEC = json.JSONDecoder()


def read_telemetry(path):
    """Yield the telemetry objects embedded in the file, in order. A cheap scan: no demuxing."""
    tail = b""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(8 << 20)
            if not chunk:
                return
            buf = tail + chunk
            keep = buf.rfind(MARK) if len(chunk) == 8 << 20 else -1
            end = keep if keep > 0 else len(buf)  # an object cut by the chunk end is read next time
            pos = 0
            while True:
                i = buf.find(MARK, pos, end)
                if i < 0:
                    break
                try:
                    obj, n = DEC.raw_decode(buf[i:i + 4000].decode("utf-8", "replace"))
                    yield obj
                except ValueError:
                    n = len(MARK)
                pos = i + max(1, n)
            tail = buf[end:] if keep > 0 else b""


KLV_UL = bytes.fromhex("060e2b34020b01010e01030101000000")  # MISB ST0601 universal label


def _ber(b, p):
    n = b[p]
    p += 1
    if n & 0x80:
        k = n & 0x7F
        n, p = int.from_bytes(b[p:p + k], "big"), p + k
    return n, p


def read_klv(path):
    """Yield {"utc_us", "position"} for each ST0601 packet in the file's data stream (MPEG-TS)."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", container(path), "-i", path, "-map", "0:d:0", "-c", "copy", "-f", "data", "-"],
                       capture_output=True, timeout=600)
    d, pos = r.stdout, 0
    while True:
        i = d.find(KLV_UL, pos)
        if i < 0:
            return
        try:
            n, p = _ber(d, i + 16)
            body, pos, q, t = d[p:p + n], p + n, 0, {}
            while q < len(body):
                tag = body[q]
                ln, q = _ber(body, q + 1)
                t[tag] = body[q:q + ln]
                q += ln
        except IndexError:
            return
        if 2 not in t:
            continue
        o = {"utc_us": int.from_bytes(t[2], "big")}
        if 13 in t and 14 in t and len(t[13]) == 4 and len(t[14]) == 4:
            alt = int.from_bytes(t[15], "big") * 19900 / 65535 - 900 if len(t.get(15, b"")) == 2 else 0
            o["position"] = {"lat_e7": round(int.from_bytes(t[13], "big", signed=True) * 90 / 2147483647 * 1e7),
                             "lon_e7": round(int.from_bytes(t[14], "big", signed=True) * 180 / 2147483647 * 1e7),
                             "alt_amsl_m": alt}
        yield o


def telemetry_flight(path):
    """(first_utc, last_utc, points[lon, lat, alt], source) from the embedded telemetry; points ~1 per second."""
    first = last = None
    pts, last_pt_us = [], None
    records = list(read_telemetry(path))
    source = "apcg-json"
    if not records:
        try:
            records, source = list(read_klv(path)), "misb-klv"
        except Exception as e:  # no data stream, or ffmpeg trouble: container info only
            print("KLV not read:", e, file=sys.stderr)
    for o in records:
        us = o.get("utc_us")
        if not isinstance(us, int) or us < 946684800 * 10**6:
            continue
        first = us if first is None else min(first, us)
        last = us if last is None else max(last, us)
        pos = o.get("position") or {}
        lat, lon = pos.get("lat_e7"), pos.get("lon_e7")
        if lat is None or lon is None or (lat == 0 and lon == 0):
            continue
        if last_pt_us is None or us - last_pt_us >= 10**6:
            last_pt_us = us
            pts.append((lon / 1e7, lat / 1e7, float(pos.get("alt_amsl_m") or 0)))
    to_dt = lambda us: datetime.fromtimestamp(us / 1e6, timezone.utc) if us is not None else None
    return to_dt(first), to_dt(last), pts, source


def main():
    path, meta, out = _lib.load_args()
    info = probe(path)
    fmt = info.get("format", {})
    vs = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    try:
        duration = float(fmt.get("duration") or vs.get("duration"))
    except (TypeError, ValueError):
        duration = None
    um = meta.get("uploader_metadata") or {}
    tstart, tend, pts, tsource = telemetry_flight(path)
    start = tstart or parse_time(um.get("recording_start_utc")) or parse_time((fmt.get("tags") or {}).get("creation_time"))
    end = tend or parse_time(um.get("recording_end_utc")) or (start + timedelta(seconds=duration) if start and duration else start)
    fm = {"duration_s": round(duration, 2) if duration else None, "width": vs.get("width"),
          "height": vs.get("height"), "codec": vs.get("codec_name"), "container": fmt.get("format_name"),
          "has_data_stream": any(s.get("codec_type") == "data" for s in info.get("streams", [])),
          "telemetry_extraction": tsource if tstart else "none"}
    if start:
        fm["start_utc"], fm["end_utc"] = _lib.iso(start), _lib.iso(end)
    at = min(1.0, (duration or 1) / 2)
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(at), "-f", container(path), "-i", path, "-frames:v", "1",
                        "-vf", "scale=320:-2", f"{out}/thumb.jpg"], capture_output=True, text=True, timeout=120)
    if r.returncode:
        print("thumbnail failed:", r.stderr[-300:], file=sys.stderr)
    result = {"file_metadata": fm, "output_metadata": {"thumb.jpg": {"role": "thumbnail", "kind": "artifact"}}}
    if tstart:
        sampled = pts[::5] if len(pts) > 2000 else pts
        summary = {"duration_s": round((tend - tstart).total_seconds(), 1), "source": "video",
                   "distance_m": round(_lib.path_distance(sampled)) if len(sampled) > 1 else 0,
                   "bbox": _lib.bbox(pts)}
        result["flights"] = [{"start_utc": fm["start_utc"], "end_utc": fm["end_utc"], "summary": summary,
                              "track": _lib.track_geojson(_lib.simplify(sampled)) if len(pts) > 1 else None,
                              "attach_input": True}]
    elif start:
        result["attach_to_flight"] = {"start_utc": fm["start_utc"], "end_utc": fm["end_utc"]}
    _lib.write_result(out, result)
    print(f"video {fm['width']}x{fm['height']} {fm['duration_s']}s start={fm.get('start_utc')}")


main()
