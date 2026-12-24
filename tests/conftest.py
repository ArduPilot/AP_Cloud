import base64
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import select

from app.config import Settings
from app.main import create_app
from app.models import UploadToken, User, Vehicle
from app.security import hash_token

FIXTURES = Path(__file__).parent / "fixtures"
SECRET = "test-secret-key"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tus_headers(length: int | None = None) -> dict:
    return {"Tus-Resumable": "1.0.0", **({"Upload-Length": str(length)} if length is not None else {})}


def tus_metadata(items: dict) -> str:
    return ",".join(f"{k} {base64.b64encode(str(v).encode()).decode()}" for k, v in items.items())


class Env:
    def __init__(self, tmp_path, **overrides):
        self.settings = Settings.load({"APCLOUD_DATA_DIR": str(tmp_path / "data")}).with_overrides(
            secret_key=SECRET, base_url="http://testserver", **overrides)
        self.app = create_app(self.settings, create_all=True)
        self.client = TestClient(self.app)
        self.sf = self.app.state.session_factory

    # -- data helpers
    def vehicle(self, name="Plane1", owner=None):
        with self.sf() as db:
            v = db.scalar(select(Vehicle).where(Vehicle.name == name))
            if v is None:
                v = Vehicle(name=name, owner_id=owner)
                db.add(v)
                db.commit()
            return v.id

    def token(self, vehicle="Plane1", plain=None):
        vid = self.vehicle(vehicle)
        plain = plain or f"tok-{vehicle}"
        with self.sf() as db:
            db.add(UploadToken(vehicle_id=vid, label="t", token_hash=hash_token(plain)))
            db.commit()
        return {"Authorization": f"Bearer {plain}"}

    def user(self, role="member", email=None):
        with self.sf() as db:
            u = User(oidc_issuer="test", oidc_subject=f"{role}-{email}", email=email or f"{role}@x.org", role=role)
            db.add(u)
            db.commit()
            return u.id

    def login(self, uid) -> TestClient:
        """A fresh client carrying a valid signed session cookie for user ``uid``."""
        csrf = "csrf-token-for-tests"
        data = base64.b64encode(json.dumps({"uid": uid, "csrf": csrf}).encode())
        c = TestClient(self.app)
        c.cookies.set("apcloud_session", TimestampSigner(SECRET).sign(data).decode())
        c.csrf = csrf
        return c

    def start_upload(self, headers, folder, name, content: bytes = b"x", client=None):
        """Only the tus create request (POST); the response says whether the upload was accepted."""
        return (client or self.client).post("/api/v1/uploads", headers={**headers, **tus_headers(len(content)),
            "Upload-Metadata": tus_metadata({"folder": folder, "filename": name, "sha256": sha(content)})})

    def upload(self, headers, folder, name, content: bytes, metadata=None, chunk=None, client=None):
        """Upload ``content`` with tus (POST create, then PATCH chunks); returns the last response, whose
        ``X-File-Id`` header names the new file."""
        c = client or self.client
        if "/" in name:  # convenience: "sub/dir/name" -> folder + name
            sub, name = name.rsplit("/", 1)
            folder = f"{folder}/{sub}"
        r = c.post("/api/v1/uploads", headers={**headers, **tus_headers(len(content)), "Upload-Metadata": tus_metadata(
            {"folder": folder, "filename": name, "sha256": sha(content), **(metadata or {})})})
        assert r.status_code == 201, r.text
        url, off, chunk = r.headers["location"], 0, chunk or len(content)
        while off < len(content):
            end = min(off + chunk, len(content))
            r = c.patch(url, headers={**headers, **tus_headers(), "Upload-Offset": str(off),
                                      "Content-Type": "application/offset+octet-stream"}, content=content[off:end])
            assert r.status_code == 204, r.text
            off = end
        return r

    def worker(self):
        from app.processors.worker import Worker
        return Worker(self.sf, self.app.state.storage, self.settings, self.app.state.registry)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)
