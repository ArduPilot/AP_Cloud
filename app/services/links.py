"""Signed, expiring URLs for files and flights (usable without an account)."""
from __future__ import annotations

from urllib.parse import quote, urlencode

from app.config import Settings
from app.models import File, Flight
from app.security import sign


def file_path(f: File) -> str:
    return f"/f/{f.id}/{quote(f.name)}"


def file_url(settings: Settings, f: File, ttl: int | None = None, inline: bool = False, absolute: bool = True) -> str:
    q = sign(settings.secret_key, "file", f"{f.id}.{f.sha256[:16]}", ttl if ttl is not None else settings.signed_url_ttl_hours * 3600)
    if inline:
        q["inline"] = "1"
    base = settings.base_url.rstrip("/") if absolute else ""
    return f"{base}{file_path(f)}?{urlencode(q)}"


def flight_ident(flight: Flight) -> str:
    """What a flight link signs: the id and when the flight was created, so a link to a deleted flight never
    opens a later flight that reuses its id."""
    made = flight.created_at
    return f"{flight.id}.{int(made.timestamp()) if made else 0}"


def flight_share_url(settings: Settings, flight: Flight, ttl: int | None = None) -> str:
    q = sign(settings.secret_key, "flight", flight_ident(flight), ttl if ttl is not None else settings.signed_url_ttl_hours * 3600)
    return f"{settings.base_url.rstrip('/')}/share/flight/{flight.id}?{urlencode(q)}"


def flight_manifest_url(settings: Settings, flight: Flight, ttl: int = 3600 * 6) -> str:
    q = sign(settings.secret_key, "flight", flight_ident(flight), ttl)
    return f"{settings.base_url.rstrip('/')}/api/v1/flights/{flight.id}/manifest.json?{urlencode(q)}"


def viewer_url(settings: Settings, video: File | None, log: File | None, ttl: int = 3600 * 6,
               public: bool = False) -> str:
    base = settings.public_viewer_url if public else settings.base_url.rstrip("/") + "/viewer/"
    params = []
    if video is not None:
        params.append(("url", file_url(settings, video, ttl, inline=True)))
    if log is not None:
        params.append(("log", file_url(settings, log, ttl)))
    return base + ("?" + urlencode(params) if params else "")


def video_viewable(f: File) -> bool:
    """MPEG-TS (``.ts``) and MP4 recordings open in the video viewer; other video is just downloaded."""
    return f.kind == "video" and f.name.lower().endswith((".ts", ".mp4"))


def open_url(settings: Settings, f: File, log: File | None = None, ttl: int = 3600 * 6) -> str | None:
    """Where the *Open* button of a file goes, or None if it has no viewer."""
    if video_viewable(f):
        return viewer_url(settings, f, log, ttl)  # our own copy: same origin, so no mixed-content or CSP limits
    if f.kind in ("bin", "tlog"):  # the UAV Log Viewer fetches ``?file=<url>`` itself (http://localhost is fine)
        return f"{settings.public_log_viewer_url}?file={quote(file_url(settings, f, ttl), safe='')}"
    return None
