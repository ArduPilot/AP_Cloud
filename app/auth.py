"""Authentication helpers: upload tokens, sessions, roles and permissions."""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import KV, UploadToken, User, Vehicle, utcnow
from app.security import RateLimiter, csrf_ok, hash_token
from app.services import vehicles

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
auth_failures = RateLimiter(limit=20, window=60)  # failed bearer attempts per IP/min
login_limiter = RateLimiter(limit=20, window=60)


class LoginRequired(Exception):
    pass


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def get_db(request: Request):
    db = request.app.state.session_factory()
    try:
        yield db
    finally:
        db.close()


@dataclass
class Principal:
    token: UploadToken | None = None
    user: User | None = None

    @property
    def uploader(self) -> str:
        return f"token:{self.token.id}" if self.token else f"user:{self.user.id}"


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


def session_user(request: Request, db: Session) -> User | None:
    uid = request.session.get("uid")
    return db.get(User, uid) if uid else None


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    """Bearer upload token, or a signed-in user session. 401 otherwise."""
    ip = client_ip(request)
    value = _bearer(request)
    if value:
        tok = db.scalar(select(UploadToken).where(UploadToken.token_hash == hash_token(value)))
        if tok is None or tok.revoked:
            if not auth_failures.allow(f"bearer:{ip}"):
                raise HTTPException(429, "too many failed attempts")
            raise HTTPException(401, "invalid or revoked upload token")
        tok.last_used_at = utcnow()
        db.commit()
        return Principal(token=tok)
    user = session_user(request, db)
    if user is None:
        raise HTTPException(401, "authentication required")
    if request.method not in SAFE_METHODS and not csrf_ok(request.session, request.headers.get("x-csrf-token")):
        raise HTTPException(403, "missing or invalid CSRF token")
    return Principal(user=user)


def require_uploader(p: Principal = Depends(get_principal)) -> Principal:
    if p.user and p.user.role not in ("admin", "member"):
        raise HTTPException(403, "your role cannot upload")
    return p


def check_vehicle_access(p: Principal, vehicle_name: str, db: Session, create: bool = False) -> Vehicle:
    """The folder's first component names the vehicle; a vehicle-bound token must match theirs.

    A token with no vehicle may upload for any name; with ``create`` an unknown name becomes a
    pending vehicle (a person confirms it on the dashboard)."""
    vehicle = db.scalar(select(Vehicle).where(Vehicle.name == vehicle_name))
    if p.token is not None:
        if p.token.vehicle_id is None:
            if vehicle is None:
                if not create:
                    raise HTTPException(404, "unknown vehicle")
                vehicle = vehicles.get_or_create_pending(db, vehicle_name)
            return vehicle
        if vehicle is None or vehicle.id != p.token.vehicle_id:
            raise HTTPException(403, "folder does not match the token's vehicle")
        return vehicle
    if vehicle is None:
        if create and p.user is not None:  # a member uploading a log for a vehicle we do not have yet
            return vehicles.get_or_create_pending(db, vehicle_name)
        raise HTTPException(404, "unknown vehicle")
    return vehicle


# --- UI session users ---------------------------------------------------------

def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = session_user(request, db)
    if user is None:
        raise LoginRequired()
    return user


def optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    return session_user(request, db)


def role_required(*roles: str):
    def dep(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, "insufficient permissions")
        return user

    return dep


require_admin = role_required("admin")
require_member = role_required("admin", "member")


async def csrf_protect(request: Request) -> None:
    supplied = request.headers.get("x-csrf-token")
    if supplied is None:
        form = await request.form()
        supplied = form.get("csrf")
    if not csrf_ok(request.session, supplied):
        raise HTTPException(403, "invalid CSRF token")


def can_manage_vehicle(user: User, vehicle: Vehicle) -> bool:
    """Extension point for per-vehicle ACLs."""
    return user.role == "admin" or (user.role == "member" and vehicle.owner_id == user.id)


def can_upload(user: User) -> bool:
    return user.role in ("admin", "member")


# --- first-admin setup link -------------------------------------------------------

def new_setup_token(db: Session) -> str | None:
    """If there are no users, (re)generate the one-time setup token and return it."""
    if db.scalar(select(func.count()).select_from(User)):
        kv = db.get(KV, "setup_token_hash")
        if kv:
            db.delete(kv)
            db.commit()
        return None
    token = secrets.token_urlsafe(24)
    h = hashlib.sha256(token.encode()).hexdigest()
    kv = db.get(KV, "setup_token_hash")
    if kv:
        kv.value = h
    else:
        db.add(KV(key="setup_token_hash", value=h))
    db.commit()
    return token


def setup_token_valid(db: Session, token: str) -> bool:
    kv = db.get(KV, "setup_token_hash")
    if not kv or db.scalar(select(func.count()).select_from(User)):
        return False
    return secrets.compare_digest(kv.value, hashlib.sha256(token.encode()).hexdigest())


def setup_session_ok(db: Session, mark) -> bool:
    """Does this session still hold the *current* setup link? Making a new link ends sessions made with the old one."""
    kv = db.get(KV, "setup_token_hash")
    return bool(kv) and isinstance(mark, str) and secrets.compare_digest(kv.value, mark)


def resolve_login(db: Session, *, issuer: str, subject: str, email: str, name: str,
                  email_verified: bool, setup_ok: bool, signup_policy: str) -> User | None:
    """Map an authenticated identity to a User, creating the first admin / invitees. None = denied."""
    user = db.scalar(select(User).where(User.oidc_issuer == issuer, User.oidc_subject == subject))
    if user:
        if email and email_verified and user.email != email:
            user.email = email
        db.commit()
        return user
    email_l = email.lower()
    if email_l and email_verified:
        invited = db.scalar(select(User).where(User.oidc_issuer == "", func.lower(User.email) == email_l))
        if invited:
            invited.oidc_issuer, invited.oidc_subject = issuer, subject
            invited.display_name = invited.display_name or name
            db.commit()
            return invited
    first = db.scalar(select(func.count()).select_from(User)) == 0
    email = email if email_verified else ""  # an address the provider did not verify is not stored
    if first:
        if not setup_ok:
            return None
        user = User(oidc_issuer=issuer, oidc_subject=subject, email=email, display_name=name, role="admin")
    elif signup_policy == "viewer":
        user = User(oidc_issuer=issuer, oidc_subject=subject, email=email, display_name=name, role="viewer")
    else:
        return None
    db.add(user)
    db.commit()
    kv = db.get(KV, "setup_token_hash")
    if first and kv:
        db.delete(kv)
        db.commit()
    return user
