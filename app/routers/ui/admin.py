"""The Admin page: users, any-vehicle upload tokens, processors and storage."""
from __future__ import annotations

from app.i18n import t

import logging
import shutil

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import csrf_protect, get_db, require_admin
from app.models import ROLES, File, Job, UploadToken, User
from app.security import new_upload_token, hash_token
from app.routers.ui.common import (pick, panel_html, hx_trigger, flash, render)
from app.routers.ui.rows import (USER_COLUMNS, user_row)
router = APIRouter()
log = logging.getLogger(__name__)


def user_panel_response(request: Request, user: User, target: User, *, msg: str = "", error: str = "", changed: bool = False):
    resp = render(request, "_user_panel.html", user=user, u=target, roles=ROLES, msg=msg, error=error)
    if changed:  # the grid above shows the new role without a reload
        hx_trigger(resp, rowSaved={"target": "user-panel", "row": user_row(target)})
    return resp


@router.get("/user-panel/{uid}", response_class=HTMLResponse)
def user_panel(uid: int, request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    target = db.get(User, uid)
    if target is None:
        raise HTTPException(404)
    return user_panel_response(request, user, target)


@router.post("/user-panel/{uid}/role", response_class=HTMLResponse, dependencies=[Depends(csrf_protect)])
def user_panel_role(uid: int, request: Request, role: str = Form(...), user: User = Depends(require_admin),
                    db: Session = Depends(get_db)):
    target = db.get(User, uid)
    if target is None or role not in ROLES:
        raise HTTPException(400)
    if target.id == user.id and role != "admin":
        return user_panel_response(request, user, target, error=t("You cannot demote yourself."))
    target.role = role
    db.commit()
    return user_panel_response(request, user, target, msg=t("Saved."), changed=True)


@router.get("/admin", response_class=HTMLResponse)
def admin(request: Request, selected_user: int = 0, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    s = request.app.state.settings
    reg = request.app.state.registry
    reg.scan()
    stats = {}
    for p in reg.processors.values():
        counts = dict(db.execute(select(Job.state, func.count()).where(Job.processor == p.name).group_by(Job.state)).all())
        last = db.scalars(select(Job).where(Job.processor == p.name).order_by(Job.id.desc()).limit(1)).first()
        err = db.scalars(select(Job).where(Job.processor == p.name, Job.state == "failed").order_by(Job.id.desc()).limit(1)).first()
        stats[p.name] = {"counts": counts, "last": last, "error": err}
    by_kind = db.execute(select(File.kind, func.count(), func.coalesce(func.sum(File.size), 0)).group_by(File.kind)).all()
    disk = shutil.disk_usage(s.data_dir) if s.storage_backend == "local" else None
    users = db.scalars(select(User).order_by(User.id)).all()
    first = pick(users, selected_user, key=lambda x: x.email.lower())
    from app.routers.auth_routes import signin_form_context
    return render(request, "admin.html", **signin_form_context(request, db), signin_msg=request.session.pop("signin_msg", ""),
                  signin_error=request.session.pop("signin_error", ""), user=user, user_rows=[user_row(x) for x in users], user_columns=USER_COLUMNS,
                  selected_user=first.id if first else None,
                  user_panel_html=panel_html(request, "_user_panel.html", user, u=first, roles=ROLES, msg="", error="")
                  if first else "", roles=ROLES,
                  any_tokens=db.scalars(select(UploadToken).where(UploadToken.vehicle_id.is_(None))
                                        .order_by(UploadToken.id)).all(),
                  new_token=request.session.pop("new_token", None),
                  procs=reg.processors, disabled=sorted(reg.disabled), stats=stats, by_kind=by_kind, disk=disk,
                  retention={k: s.retention_days(k) for k in ("video", "bin", "tlog", "photo", "artifact")})


@router.post("/admin/users", dependencies=[Depends(csrf_protect)])
def admin_add_user(request: Request, email: str = Form(...), role: str = Form("viewer"),
                   user: User = Depends(require_admin), db: Session = Depends(get_db)):
    email = email.strip()
    if role not in ROLES or "@" not in email:
        flash(request, "Enter a valid email and role.")
    elif db.scalar(select(User).where(func.lower(User.email) == email.lower())):
        flash(request, "That email already has an account.")
    else:
        db.add(User(oidc_issuer="", oidc_subject=f"invited:{email.lower()}", email=email, role=role))
        db.commit()
        flash(request, "{email} can now sign in as {role}.", email=email, role=role)
    return RedirectResponse("/admin", status_code=303)


@router.post("/admin/users/{uid}", dependencies=[Depends(csrf_protect)])
def admin_set_role(uid: int, request: Request, role: str = Form(...), user: User = Depends(require_admin),
                   db: Session = Depends(get_db)):
    target = db.get(User, uid)
    if target is None or role not in ROLES:
        raise HTTPException(400)
    if target.id == user.id and role != "admin":
        flash(request, "You cannot demote yourself.")
    else:
        target.role = role
        db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.post("/admin/tokens", dependencies=[Depends(csrf_protect)])
def admin_new_any_token(request: Request, label: str = Form("any vehicle"), user: User = Depends(require_admin),
                        db: Session = Depends(get_db)):
    """An upload token not tied to one vehicle: uploads for unknown vehicles become pending vehicles."""
    plain = new_upload_token()
    db.add(UploadToken(vehicle_id=None, token_hash=hash_token(plain), label=label.strip()[:200] or "any vehicle"))
    db.commit()
    request.session["new_token"] = plain
    return RedirectResponse("/admin#any-tokens", status_code=303)


@router.post("/admin/tokens/{tid}/revoke", dependencies=[Depends(csrf_protect)])
def admin_revoke_any_token(tid: int, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    t = db.get(UploadToken, tid)
    if t is None or t.vehicle_id is not None:
        raise HTTPException(404)
    t.revoked = True
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.post("/admin/signin", dependencies=[Depends(csrf_protect)])
async def admin_save_signin(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    from app.routers.auth_routes import save_signin
    error = save_signin(request, db, await request.form())
    if error:
        request.session["signin_error"] = error
    else:
        log.warning("sign-in settings changed on the Admin page by %s", user.email)
        request.session["signin_msg"] = t("Saved. New sign-ins use these settings now; people already signed in stay signed in.")
    return RedirectResponse("/admin#signin", status_code=303)


@router.post("/admin/signin/reset", dependencies=[Depends(csrf_protect)])
def admin_reset_signin(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    from app.services import signin
    signin.clear(db)
    log.warning("sign-in settings reset to the environment's by %s", user.email)
    request.session["signin_msg"] = t("Now using the settings from the server's environment again.")
    return RedirectResponse("/admin#signin", status_code=303)
