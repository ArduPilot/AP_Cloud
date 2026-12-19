"""The public flight page behind a signed link (no account needed)."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.auth import get_db
from app.models import Flight
from app.routers.api import flight_manifest
from app.security import verify
from app.services import links
from app.routers.ui.common import render
router = APIRouter()


@router.get("/share/flight/{flight_id}", response_class=HTMLResponse)
def shared_flight(flight_id: int, request: Request, exp: str | None = None, sig: str | None = None,
                  db: Session = Depends(get_db)):
    s = request.app.state.settings
    flight = db.get(Flight, flight_id)
    if flight is None or not verify(s.secret_key, "flight", links.flight_ident(flight), exp, sig):
        raise HTTPException(403, "this link is invalid or has expired")
    ttl = max(60, min(3600 * 6, int(exp) - int(time.time())))  # links made here never outlive the shared link
    m = flight_manifest(s, flight, ttl)
    logs = [f for f in flight.files if f.kind in ("bin", "tlog") and not f.is_derived]
    items = []
    for f in sorted(flight.files, key=lambda x: x.path):
        if f.meta.get("role") == "thumbnail":
            continue
        items.append({"file": f, "url": links.file_url(s, f, ttl),
                      "viewer": links.open_url(s, f, logs[0] if logs else None, ttl)})
    return render(request, "share.html", flight=flight, items=items,
                  track=flight.track or None, manifest=m)
