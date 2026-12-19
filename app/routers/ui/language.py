"""The language drop-down: remembers the choice in a cookie and returns to the page it was used on."""
from __future__ import annotations

from fastapi import APIRouter, Form
from fastapi.responses import RedirectResponse

from app import i18n

router = APIRouter()


@router.post("/language")
def set_language(lang: str = Form(...), next: str = Form("/")):
    resp = RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/", status_code=303)
    if lang in i18n.LANGUAGES:
        resp.set_cookie(i18n.COOKIE, lang, max_age=365 * 24 * 3600, path="/", samesite="lax")
    return resp
