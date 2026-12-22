"""Shared by every page: the Jinja environment, filters, render() and small helpers."""
from __future__ import annotations

import html
import json
import secrets
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__, i18n
from app.icons import icon
from app.models import VEHICLE_TYPES, Vehicle
from app.security import csrf_token
from app.services import files as filesvc
from app.services import vehicles as vehiclesvc


"""Server-rendered pages (Jinja2 + htmx)."""


templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent.parent / "templates"))


def human_size(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def fmt_dt(d) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S UTC") if d else "—"


def fmt_dur(s) -> str:
    if s is None:
        return "—"
    s = int(s)
    return f"{s // 3600}h {s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m {s % 60:02d}s"


templates.env.filters.update(size=human_size, dt=fmt_dt, dur=fmt_dur,
                             tcols=lambda cols: [{**c, "title": i18n.t(c["title"])} if c.get("title") else c for c in cols])


STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "static"


def static_v(path: str) -> str:
    """``/static/<path>?v=<mtime>``: a changed file gets a new URL, so browsers never keep a stale copy."""
    try:
        return f"/static/{path}?v={int((STATIC_DIR / path).stat().st_mtime)}"
    except OSError:
        return f"/static/{path}"


templates.env.globals["static_v"] = static_v
templates.env.globals["version"] = __version__


def render(request: Request, name: str, status_code: int = 200, **ctx):
    ctx.setdefault("user", None)
    ctx.update(request=request, csrf=csrf_token(request.session), settings=request.app.state.settings,
               flash=request.session.pop("flash", None))
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def pick(items, wanted_id: int = 0, key=None):
    """The row a list page opens with selected: the one asked for (``?x=ID``), else the first as the grid sorts them."""
    return next((x for x in items if x.id == wanted_id), min(items, key=key, default=None) if key else next(iter(items), None))


def panel_html(request: Request, template: str, user=None, **ctx) -> str:
    """A details panel rendered to a string, for a page that opens with a row already selected."""
    ctx.setdefault("csrf", csrf_token(request.session))
    ctx.update(request=request, user=user, settings=request.app.state.settings)
    return templates.get_template(template).render(**ctx)


def hx_trigger(resp, **events):
    """Tell the page something changed: htmx raises each event in the browser and static/grid.js listens
    (``fileSaved``, ``fileDeleted``, ``jobsFinished``, ``rowSaved``)."""
    resp.headers["HX-Trigger"] = json.dumps(events)
    return resp


def date_filter(period: str, date_from: str, date_to: str) -> tuple[str, datetime | None, datetime | None, datetime | None]:
    """The period buttons and From / To boxes of the Flights and Files pages: (period, since, start, end).
    A From / To range is its own choice (period "custom"); ``end`` is the first moment after the To day."""
    start, to = filesvc.parse_utc(date_from or None), filesvc.parse_utc(date_to or None)
    if start or to:
        period = "custom"
    elif period not in ("day", "week", "month"):
        period = "all"
    since = vehiclesvc.period_start(period) if period not in ("custom", "all") else None
    return period, since, start, (to + timedelta(days=1)) if to else None


def share_box(url: str, hours: int) -> HTMLResponse:
    """The link of a share button: the address, copied to the clipboard as soon as it appears (static/grid.js), and a Copy button."""
    return HTMLResponse(f'<input readonly size="80" value="{html.escape(url, quote=True)}" data-autocopy onclick="this.select()"> '
                        f'<button type="button" class="btn small" data-copy>{icon("copy")}{i18n.t("Copy")}</button> '
                        f'<small>{i18n.t("valid for {hours} h", hours=hours)}</small>')


def flash(request: Request, msg: str, **values) -> None:
    request.session["flash"] = i18n.t(msg, **values)  # worded in the language of this request


def vehicle_or_404(db: Session, vid: int) -> Vehicle:
    v = db.get(Vehicle, vid)
    if v is None:
        raise HTTPException(404, "vehicle not found")
    return v


def iso(d) -> str | None:
    return d.isoformat() if d else None


def image_url(v: Vehicle) -> str:
    """The vehicle's own picture, or the default for its type."""
    if v.image_key:
        return f"/vehicles/{v.id}/image?v={v.image_key[-8:]}"
    return f"/static/vehicle-types/{v.vehicle_type if v.vehicle_type in VEHICLE_TYPES else 'generic'}.svg"


templates.env.globals.update(image_url=image_url, VEHICLE_TYPES=VEHICLE_TYPES, icon=icon, t=i18n.t, lang=i18n.current, LANGUAGES=i18n.LANGUAGES, js_texts=i18n.js_texts)


def vehicle_name_error(request: Request, name: str, db: Session, current: Vehicle | None = None) -> str | None:
    try:
        filesvc.validate_path(name, "x", request.app.state.settings)
    except filesvc.PathError:
        return i18n.t("Invalid vehicle name.")
    other = db.scalar(select(Vehicle).where(Vehicle.name == name))
    if "/" in name or (other is not None and other is not current):
        return i18n.t("Vehicle name is invalid or already exists.")
    return None


_tokens: dict[str, tuple[float, str]] = {}  # a new upload token waits here, on the server, until the next page shows it once
_tokens_lock = threading.Lock()


def stash_token(request: Request, plain: str) -> None:
    """Keep a new upload token for one page view. The signed session cookie only carries a random key, never the token."""
    now = time.monotonic()
    key = secrets.token_urlsafe(16)
    with _tokens_lock:
        for k in [k for k, (t, _) in _tokens.items() if now - t > 300]:
            del _tokens[k]
        _tokens[key] = (now, plain)
    request.session["new_token"] = key


def take_token(request: Request) -> str | None:
    key = request.session.pop("new_token", None)
    with _tokens_lock:
        entry = _tokens.pop(key, None) if key else None
    return entry[1] if entry and time.monotonic() - entry[0] <= 300 else None
