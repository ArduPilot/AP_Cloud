"""OIDC / GitHub login, logout and the one-time first-admin setup link."""
from __future__ import annotations

from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from sqlalchemy import func, select

from app import auth
from app.auth import csrf_protect, get_db
from app.models import User
from app.routers.ui.common import render
from app.security import csrf_ok
from app.services import signin

router = APIRouter()


def get_oauth(request: Request, cfg: signin.SignIn) -> OAuth:
    """Lazily build the Authlib client (discovery happens on first login); rebuilt when the settings change."""
    st = request.app.state
    key = (cfg.issuer, cfg.client_id, cfg.client_secret)
    if getattr(st, "oauth", None) is None or getattr(st, "oauth_key", None) != key:
        oauth = OAuth()
        if cfg.issuer.lower() == "github":
            oauth.register("idp", client_id=cfg.client_id, client_secret=cfg.client_secret,
                           access_token_url="https://github.com/login/oauth/access_token",
                           authorize_url="https://github.com/login/oauth/authorize",
                           api_base_url="https://api.github.com/",
                           client_kwargs={"scope": "read:user user:email"})
        else:
            oauth.register("idp", client_id=cfg.client_id, client_secret=cfg.client_secret,
                           server_metadata_url=cfg.issuer.rstrip("/") + "/.well-known/openid-configuration",
                           client_kwargs={"scope": st.settings.oidc_scopes, "code_challenge_method": "S256"})
        st.oauth, st.oauth_key = oauth, key
    return st.oauth


def _redirect_uri(request: Request) -> str:
    return request.app.state.settings.base_url.rstrip("/") + "/auth/callback"


def signin_form_context(request: Request, db: Session, **extra) -> dict:
    """What the sign-in settings form shows (the same form on the Admin page and on the first-run page)."""
    cfg = signin.current(db, request.app.state.settings)
    return dict(signin=cfg, signin_override=signin.has_override(db), redirect_uri=_redirect_uri(request), **extra)


def save_signin(request: Request, db: Session, form) -> str | None:
    """Validate and save the form; returns an error message, or None when saved. A blank secret keeps the saved one."""
    st = request.app.state
    cur = signin.current(db, st.settings)
    issuer = (form.get("issuer") or "").strip() or signin.GOOGLE
    client_id = (form.get("client_id") or "").strip()
    secret = (form.get("client_secret") or "").strip() or (cur.client_secret if cur.configured else "")
    error = signin.validate(issuer, client_id, secret)
    if error is None and not signin.discovery_ok(issuer):
        error = (f"Could not reach {issuer.rstrip('/')}/.well-known/openid-configuration. Check the address "
                 "(for Google it is https://accounts.google.com) and that this server can reach the internet.")
    if error is None:
        signin.save(db, st.settings, issuer, client_id, secret)
    return error


def first_run(request: Request, db: Session) -> bool:
    """Nobody has signed in yet, and this visitor opened the one-time setup link (printed in the server log),
    so may set sign-in up and become the first administrator. Nobody else may, even on an empty server."""
    if db.scalar(select(func.count()).select_from(User)):
        return False
    return bool(request.session.get("setup_ok"))


@router.get("/setup/sign-in")
def setup_signin_form(request: Request, db: Session = Depends(get_db)):
    if not first_run(request, db):
        raise HTTPException(404, "not found")
    return render(request, "signin_setup.html", **signin_form_context(request, db, error=""))


@router.post("/setup/sign-in", dependencies=[Depends(csrf_protect)])
async def setup_signin_save(request: Request, db: Session = Depends(get_db)):
    if not first_run(request, db):
        raise HTTPException(404, "not found")
    if not auth.login_limiter.allow(f"setup:{auth.client_ip(request)}"):
        raise HTTPException(429, "too many attempts")
    error = save_signin(request, db, await request.form())
    if error:
        return render(request, "signin_setup.html", status_code=400, **signin_form_context(request, db, error=error))
    request.session["setup_ok"] = True  # whoever saved the settings signs in next as the first administrator
    return RedirectResponse("/login", status_code=303)


@router.get("/setup/{token}")
def setup(token: str, request: Request, db: Session = Depends(get_db)):
    if not auth.login_limiter.allow(f"setup:{auth.client_ip(request)}"):
        raise HTTPException(429, "too many attempts")
    if not auth.setup_token_valid(db, token):
        raise HTTPException(404, "setup link is invalid or already used")
    request.session["setup_ok"] = True
    return RedirectResponse("/login", status_code=303)


@router.get("/login")
async def login(request: Request, db: Session = Depends(get_db)):
    st = request.app.state
    if not auth.login_limiter.allow(f"login:{auth.client_ip(request)}"):
        raise HTTPException(429, "too many attempts")
    cfg = signin.current(db, st.settings)
    if not cfg.configured:
        if first_run(request, db):
            return RedirectResponse("/setup/sign-in", status_code=303)
        return HTMLResponse("<h1>Sign-in is not configured</h1><p>Ask an administrator. (If you installed this server: run <code>ap-cloud setup-link</code> "
                            "on it and open the link it prints.)</p>", status_code=503)
    return await get_oauth(request, cfg).idp.authorize_redirect(request, _redirect_uri(request))


async def identity_from_callback(request: Request, cfg: signin.SignIn) -> dict:
    """Return {issuer, subject, email, name, email_verified} from the provider."""
    client = get_oauth(request, cfg).idp
    token = await client.authorize_access_token(request)
    if cfg.issuer.lower() == "github":
        user = (await client.get("user", token=token)).json()
        email, verified = user.get("email") or "", False
        emails = (await client.get("user/emails", token=token)).json()
        if isinstance(emails, list):
            for e in emails:
                if e.get("primary") and e.get("verified"):
                    email, verified = e["email"], True
        return {"issuer": "github", "subject": str(user["id"]), "email": email,
                "name": user.get("name") or user.get("login") or "", "email_verified": verified}
    info = token.get("userinfo") or await client.userinfo(token=token)
    return {"issuer": cfg.issuer, "subject": str(info["sub"]), "email": info.get("email", ""),
            "name": info.get("name", ""), "email_verified": bool(info.get("email_verified", False))}


@router.get("/auth/callback")
async def callback(request: Request, db: Session = Depends(get_db)):
    if not auth.login_limiter.allow(f"cb:{auth.client_ip(request)}"):
        raise HTTPException(429, "too many attempts")
    try:
        ident = await identity_from_callback(request, signin.current(db, request.app.state.settings))
    except Exception:
        raise HTTPException(400, "sign-in failed")
    user = auth.resolve_login(db, **ident, setup_ok=bool(request.session.get("setup_ok")),
                              signup_policy=request.app.state.settings.signup_policy)
    if user is None:
        return HTMLResponse("<h1>Access denied</h1><p>Your account is not registered on this server. "
                            "Ask an administrator to add your email address.</p><p><a href='/'>Back</a></p>",
                            status_code=403)
    nxt = request.session.pop("next", "/")
    if request.session.get("setup_ok"):
        nxt = "/"  # the first sign-in, after setting the server up, starts at the Dashboard
    request.session.clear()  # new session id/CSRF after login
    request.session["uid"] = user.id
    return RedirectResponse(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/", status_code=303)


@router.post("/logout")
async def logout(request: Request):
    form = await request.form()
    if csrf_ok(request.session, form.get("csrf")):
        request.session.clear()
    return RedirectResponse("/", status_code=303)
