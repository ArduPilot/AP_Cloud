"""Token hashing, HMAC-signed URLs, CSRF and a small in-memory rate limiter."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque


def new_upload_token() -> str:
    return "apcloud_" + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _mac(secret: str, msg: str) -> str:
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()[:40]


def sign(secret: str, scope: str, ident: int | str, ttl_seconds: int, now: float | None = None) -> dict:
    """Return ``{"exp":..., "sig":...}`` query params for an expiring signed link."""
    exp = int((now if now is not None else time.time()) + ttl_seconds)
    return {"exp": str(exp), "sig": _mac(secret, f"{scope}:{ident}:{exp}")}


def verify(secret: str, scope: str, ident: int | str, exp: str | None, sig: str | None,
           now: float | None = None) -> bool:
    if not exp or not sig:
        return False
    try:
        exp_i = int(exp)
    except ValueError:
        return False
    if exp_i < (now if now is not None else time.time()):
        return False
    return hmac.compare_digest(_mac(secret, f"{scope}:{ident}:{exp_i}").encode(), sig.encode())


def csrf_token(session: dict) -> str:
    tok = session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        session["csrf"] = tok
    return tok


def csrf_ok(session: dict, supplied: str | None) -> bool:
    expected = session.get("csrf")
    return bool(expected and supplied and hmac.compare_digest(expected.encode(), supplied.encode()))


class RateLimiter:
    """Sliding-window limiter keyed by string (e.g. client IP + route)."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self.lock:
            q = self.hits[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            if len(self.hits) > 10000:  # bound memory
                for k in [k for k, v in self.hits.items() if not v][:5000]:
                    del self.hits[k]
            return True
