"""The Upload page."""
from __future__ import annotations


from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_db, require_member
from app.models import User, Vehicle
from app.routers.ui.common import render
from app.routers.ui.rows import UPLOAD_COLUMNS
router = APIRouter()


@router.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request, vehicle: str = "", user: User = Depends(require_member), db: Session = Depends(get_db)):
    chosen = db.scalar(select(Vehicle).where(Vehicle.name == vehicle)) if vehicle else None
    return render(request, "upload.html", user=user, target=chosen.name if chosen else "", columns=UPLOAD_COLUMNS)
