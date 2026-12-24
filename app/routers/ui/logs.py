"""The Logs page (administrators): one log at a time, read-only, with a Refresh button and a download."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from sqlalchemy.orm import Session

from app.auth import get_db, require_admin
from app.models import User
from app.routers.ui.common import render
from app.services import logs as logsvc

router = APIRouter()


@router.get("/logs", response_class=HTMLResponse)
def logs_page(request: Request, file: str = "web", user: User = Depends(require_admin), db: Session = Depends(get_db)):
    source = logsvc.pick(file)
    return render(request, "logs.html", user=user, sources=logsvc.SOURCES, source=source,
                  text=logsvc.read(db, request.app.state.settings, source))


@router.get("/logs.txt", response_class=PlainTextResponse)
def logs_text(request: Request, file: str = "web", download: int = 0, user: User = Depends(require_admin),
              db: Session = Depends(get_db)):
    source = logsvc.pick(file)
    headers = {"Content-Disposition": f'attachment; filename="apcloud-{source}.log"'} if download else {}
    return PlainTextResponse(logsvc.read(db, request.app.state.settings, source) + "\n", headers=headers)
