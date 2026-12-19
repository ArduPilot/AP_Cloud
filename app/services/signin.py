"""Sign-in (OpenID Connect) settings an administrator can change on the Admin page.

The values come from the environment (APCLOUD_OIDC_*) unless an administrator has saved others on the web page, which
then take precedence. They are kept in the ``kv`` table; the client secret is encrypted with a key derived from the
server's signing key (``secret_key``), so a copy of the database alone does not reveal it. It is never shown again
after it is saved."""
from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import KV

ISSUER, CLIENT_ID, SECRET = "oidc.issuer", "oidc.client_id", "oidc.client_secret"
GOOGLE = "https://accounts.google.com"
_TEXT = re.compile(r"^[\x21-\x7e]+$")  # printable ASCII, no spaces


@dataclass(frozen=True)
class SignIn:
    issuer: str
    client_id: str
    client_secret: str
    source: str  # "web page", "environment" or "none"

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)


def _fernet(settings: Settings) -> Fernet:
    key = hashlib.sha256(b"apcloud-oidc-client-secret:" + settings.secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _get(db: Session, key: str) -> str | None:
    row = db.get(KV, key)
    return row.value if row is not None else None


def _put(db: Session, key: str, value: str) -> None:
    row = db.get(KV, key)
    if row is None:
        db.add(KV(key=key, value=value))
    else:
        row.value = value


def current(db: Session, settings: Settings) -> SignIn:
    """The settings in force: the ones saved on the web page, else the environment's."""
    client_id, enc = _get(db, CLIENT_ID), _get(db, SECRET)
    if client_id and enc:
        try:
            secret = _fernet(settings).decrypt(enc.encode()).decode()
        except InvalidToken:  # the signing key changed: the saved secret cannot be read, so it is as if unset
            secret = ""
        if secret:
            return SignIn(_get(db, ISSUER) or GOOGLE, client_id, secret, "web page")
    if settings.oidc_client_id and settings.oidc_client_secret:
        return SignIn(settings.oidc_issuer, settings.oidc_client_id, settings.oidc_client_secret, "environment")
    return SignIn(settings.oidc_issuer, settings.oidc_client_id, settings.oidc_client_secret, "none")


def has_override(db: Session) -> bool:
    return _get(db, CLIENT_ID) is not None


def validate(issuer: str, client_id: str, secret: str) -> str | None:
    """An error message for values that cannot be right, else None."""
    if issuer.lower() != "github" and not re.fullmatch(r"https://[A-Za-z0-9._~:/-]+", issuer):
        return "The provider address must start with https:// (or be 'github')."
    if len(client_id) > 256 or not _TEXT.match(client_id):
        return "The client ID is empty or has spaces or unusual characters. Paste it exactly as Google shows it."
    if len(secret) > 512 or not _TEXT.match(secret):
        return "The client secret is empty or has spaces or unusual characters. Paste it exactly as Google shows it."
    return None


def discovery_ok(issuer: str) -> bool:
    """Does the provider answer at its OpenID Connect discovery address? (Not checked for GitHub.)"""
    if issuer.lower() == "github":
        return True
    try:
        r = httpx.get(issuer.rstrip("/") + "/.well-known/openid-configuration", timeout=8, follow_redirects=False)
        return r.status_code == 200 and "authorization_endpoint" in r.json()
    except (httpx.HTTPError, ValueError):
        return False


def save(db: Session, settings: Settings, issuer: str, client_id: str, secret: str) -> None:
    _put(db, ISSUER, issuer)
    _put(db, CLIENT_ID, client_id)
    _put(db, SECRET, _fernet(settings).encrypt(secret.encode()).decode())
    db.commit()


def clear(db: Session) -> None:
    for key in (ISSUER, CLIENT_ID, SECRET):
        row = db.get(KV, key)
        if row is not None:
            db.delete(row)
    db.commit()
