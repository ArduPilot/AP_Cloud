#!/usr/bin/env python3
# match: *.jpg *.jpeg *.png *.tif *.tiff
# produces: thumbnail
# class: light
# timeout: 120
# network: no
"""Photo -> thumbnail + EXIF time/GPS; attach to the flight that was in the air at that time."""
import sys
from datetime import datetime, timedelta, timezone

from PIL import ExifTags, Image, ImageOps

import _lib

THUMB = 320


def rational(v):
    return float(v)


def dms(v, ref):
    d = rational(v[0]) + rational(v[1]) / 60 + rational(v[2]) / 3600
    return -d if ref in ("S", "W") else d


def main():
    path, meta, out = _lib.load_args()
    Image.MAX_IMAGE_PIXELS = 400_000_000
    img = Image.open(path)
    info = {"width": img.width, "height": img.height}
    exif = img.getexif()
    sub = exif.get_ifd(ExifTags.IFD.Exif)
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    taken = None
    if gps.get(29) and gps.get(7):  # GPSDateStamp + GPSTimeStamp are UTC
        try:
            h, m, s = [rational(x) for x in gps[7]]
            taken = datetime.strptime(gps[29], "%Y:%m:%d").replace(tzinfo=timezone.utc) + \
                timedelta(hours=h, minutes=m, seconds=s)
        except Exception:
            taken = None
    if taken is None:
        raw = sub.get(36867) or exif.get(306)
        off_tag = 36881 if sub.get(36867) else 36880  # each time tag has its own offset tag
        if raw:
            try:
                taken = datetime.strptime(str(raw), "%Y:%m:%d %H:%M:%S")
                off = sub.get(off_tag)  # OffsetTimeOriginal / OffsetTime, e.g. "+10:00"
                if off:
                    sign = -1 if off[0] == "-" else 1
                    hh, mm = off[1:].split(":")
                    taken = (taken - sign * timedelta(hours=int(hh), minutes=int(mm))).replace(tzinfo=timezone.utc)
                else:
                    taken = taken.replace(tzinfo=timezone.utc)  # no zone recorded: assume UTC
                    info["time_assumed_utc"] = True
            except Exception:
                taken = None
    if gps.get(2) and gps.get(4):
        try:
            info["lat"] = round(dms(gps[2], gps.get(1)), 7)
            info["lon"] = round(dms(gps[4], gps.get(3)), 7)
            if gps.get(6) is not None:
                info["alt_m"] = round(rational(gps[6]), 1)
        except Exception:
            pass
    if taken:
        info["start_utc"] = info["end_utc"] = _lib.iso(taken)
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((THUMB, THUMB))
    img.save(f"{out}/thumb.jpg", "JPEG", quality=80)
    result = {"file_metadata": info, "output_metadata": {"thumb.jpg": {"role": "thumbnail", "kind": "artifact"}}}
    if taken:
        result["attach_to_flight"] = {"start_utc": info["start_utc"], "end_utc": info["end_utc"]}
    _lib.write_result(out, result)
    print(f"thumbnail ok, taken={info.get('start_utc')} gps={'lat' in info}")


main()
