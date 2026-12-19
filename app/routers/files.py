"""File downloads: signed links or a signed-in session. CORS is handled by middleware."""
from __future__ import annotations

import mimetypes
import time
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app import auth
from app.auth import get_db
from app.models import File
from app.security import verify

router = APIRouter()

INLINE_OK = ("image/jpeg", "image/png", "image/webp", "image/gif")


def content_type(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def may_inline(ct: str) -> bool:
    return ct in INLINE_OK or ct.startswith(("video/", "audio/"))


@router.api_route("/f/{file_id}/{name:path}", methods=["GET", "HEAD"])
@router.api_route("/f/{file_id}", methods=["GET", "HEAD"])
def download(file_id: int, request: Request, name: str = "", exp: str | None = None, sig: str | None = None,
             inline: int = 0, db: Session = Depends(get_db)):
    st = request.app.state
    f = db.get(File, file_id)
    # the signature names the content too, so a link to a deleted file never opens a later file that reuses its id
    signed = f is not None and verify(st.settings.secret_key, "file", f"{file_id}.{f.sha256[:16]}", exp, sig)
    if f is None or not (signed or auth.session_user(request, db)):
        # same answer for "missing" and "forbidden": do not reveal ids
        raise HTTPException(404 if auth.session_user(request, db) else 401, "not found or not authorised")
    ct = content_type(f.name)
    use_inline = bool(inline) and may_inline(ct)
    disp = ("inline" if use_inline else "attachment") + f"; filename*=UTF-8''{quote(f.name)}"
    headers = {"Content-Disposition": disp, "X-Content-Type-Options": "nosniff",
               "Cache-Control": "private, max-age=300", "Accept-Ranges": "bytes"}
    if not use_inline:
        ct = "application/octet-stream" if not ct.startswith(("video/", "audio/", "image/")) else ct
    storage = st.storage
    local = storage.local_path(f.storage_key)
    if local is None:
        expires = max(60, min(3600, int(exp) - int(time.time()))) if signed else 3600  # not past the signed link
        url = storage.presigned_url(f.storage_key, expires=expires, filename=f.name, content_type=ct,
                                    inline=use_inline)
        return RedirectResponse(url, status_code=302)
    if st.settings.accel_redirect:
        # Caddy serves the object itself (with Range support) after reading these headers.
        headers["X-Accel-Redirect"] = f"{st.settings.accel_prefix}/{f.storage_key}"
        headers["Content-Type"] = ct
        return Response(status_code=200, headers=headers)
    return FileResponse(local, media_type=ct, headers=headers)
