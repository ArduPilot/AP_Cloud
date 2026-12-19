"""Regression tests for the problems found by the code review."""
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from app import i18n
from app.models import File, Flight, Vehicle
from app.security import csrf_ok, verify
from app.services import files as filesvc
from app.services import links
from tests.conftest import Env


def test_non_ascii_signatures_and_csrf_tokens_are_just_refused():
    assert not verify("k", "file", 1, "9999999999", "é" * 40)
    assert not csrf_ok({"csrf": "abc"}, "é")


def test_accept_language_q0_is_a_refusal():
    assert i18n.from_accept("ja;q=0, en") == "en"
    assert i18n.from_accept("ja;q=0.5, en;q=0.1") == "ja"


def test_a_flight_link_does_not_open_a_later_flight_that_reuses_the_id(tmp_path):
    e = Env(tmp_path)
    vid = e.vehicle("Plane1").id if hasattr(e.vehicle("Plane1"), "id") else 1
    with e.sf() as db:
        db.add(Flight(id=42, vehicle_id=db.scalar(select(Vehicle.id)), created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
        db.commit()
        old = links.flight_share_url(e.settings, db.get(Flight, 42), 3600).replace("http://testserver", "")
    anon = e.login(e.user("admin"))
    anon.cookies.clear()
    assert anon.get(old).status_code == 200
    with e.sf() as db:
        db.delete(db.get(Flight, 42))
        db.commit()
        db.add(Flight(id=42, vehicle_id=db.scalar(select(Vehicle.id)), created_at=datetime(2026, 5, 1, tzinfo=timezone.utc)))
        db.commit()
    assert anon.get(old).status_code == 403
    assert anon.get("/api/v1/flights/42/manifest.json").status_code == 401
    assert anon.get("/api/v1/flights/4242/manifest.json").status_code == 401  # a missing flight looks the same


def test_text_metadata_does_not_break_the_pages(tmp_path):
    e = Env(tmp_path)
    h = e.token()
    e.upload(h, "Plane1", "a.bin", b"not really a log", metadata={"distance_m": "1000", "duration_s": "5", "lat": "x", "lon": "y"})
    admin = e.login(e.user("admin"))
    with e.sf() as db:
        f = db.scalar(select(File))
        f.meta = {**f.meta, "distance_m": "1000", "duration_s": "5", "bbox": ["a", "b", "c", "d"]}
        db.add(Flight(vehicle_id=f.vehicle_id, summary={"distance_m": "1000", "duration_s": "5"},
                      start_utc=datetime.now(timezone.utc)))
        db.commit()
    for path in ("/files", "/", "/vehicles", "/flights", "/vehicles/1"):
        assert admin.get(path).status_code == 200, path
    assert admin.get("/files/Plane1").status_code == 200


def test_the_conflict_lookup_treats_a_folder_named_like_a_wildcard_literally(tmp_path):
    e = Env(tmp_path)
    h = e.token()
    sha = hashlib.sha256(b"two").hexdigest()
    e.upload(h, "Plane1", "123456/a.bin", b"one")
    e.upload(h, "Plane1", "123456/a.bin", b"two")   # a conflict: stored as a~hash.bin
    with e.sf() as db:
        vid = db.scalar(select(Vehicle.id))
        assert filesvc.find_stored(db, vid, "Plane1/@@@@@@/a.bin", sha) is None


def test_a_failed_replace_keeps_the_old_bytes(tmp_path):
    e = Env(tmp_path)
    h = e.token()
    e.upload(h, "Plane1", "a.bin", b"original")
    st = e.app.state
    with e.sf() as db:
        f = db.scalar(select(File))
        vehicle, old_key, path = db.get(Vehicle, f.vehicle_id), f.storage_key, f.path
        src = tmp_path / "new.bin"
        src.write_bytes(b"newer")
        filesvc.ingest_path(db, st.storage, st.settings, None, vehicle=vehicle, path=path, src=src, size=5,
                            sha256=hashlib.sha256(b"newer").hexdigest(), uploader="t", replace=True, move=False)
        db.rollback()      # the rest of the job failed
        assert st.storage.exists(old_key)
        f = db.scalar(select(File))
        filesvc.ingest_path(db, st.storage, st.settings, None, vehicle=vehicle, path=path, src=src, size=5,
                            sha256=hashlib.sha256(b"newer").hexdigest(), uploader="t", replace=True, move=False)
        db.commit()        # and when it works the old object goes
        assert not st.storage.exists(old_key)


def test_an_upload_whose_row_cannot_be_made_returns_to_staging(tmp_path, monkeypatch):
    e = Env(tmp_path)
    st = e.app.state
    src = tmp_path / "big.part"
    src.write_bytes(b"data")
    with e.sf() as db:
        e.vehicle("Plane1")
        vehicle = db.scalar(select(Vehicle))
        monkeypatch.setattr(filesvc, "enqueue_jobs", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
        with pytest.raises(RuntimeError):
            filesvc.ingest_path(db, st.storage, st.settings, None, vehicle=vehicle, path="Plane1/a.bin", src=src,
                                size=4, sha256=hashlib.sha256(b"data").hexdigest(), uploader="t")
    assert src.read_bytes() == b"data"


def test_the_flight_with_the_longest_overlap_wins(tmp_path):
    e = Env(tmp_path)
    e.vehicle("Plane1")
    t0 = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    with e.sf() as db:
        vid = db.scalar(select(Vehicle.id))
        db.add_all([Flight(id=1, vehicle_id=vid, start_utc=t0, end_utc=t0 + timedelta(seconds=100)),
                    Flight(id=2, vehicle_id=vid, start_utc=t0 + timedelta(seconds=99), end_utc=t0 + timedelta(seconds=400))])
        db.commit()
        got = filesvc.find_overlapping_flight(db, vid, t0, t0 + timedelta(seconds=100))
        assert got.id == 1


def test_setup_link_command(tmp_path, monkeypatch, capsys):
    from app import cli
    monkeypatch.setenv("APCLOUD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("APCLOUD_BASE_URL", "https://cloud.example.org")
    assert cli.main(["setup-link"]) == 0
    out = capsys.readouterr().out
    assert "https://cloud.example.org/setup/" in out
    from app import auth
    from app.config import Settings
    from app.db import make_engine, make_session_factory
    s = Settings.load()
    token = out.split("/setup/")[1].split()[0]
    with make_session_factory(make_engine(s.database_url))() as db:
        assert auth.setup_token_valid(db, token)


def test_the_first_sign_in_starts_at_the_dashboard_not_the_page_first_asked_for(tmp_path, monkeypatch):
    from app import auth
    from app.routers import auth_routes
    e = Env(tmp_path)

    async def ident(request, cfg):
        return {"issuer": "g", "subject": "me", "email": "me@x.org", "name": "Me", "email_verified": True}
    monkeypatch.setattr(auth_routes, "identity_from_callback", ident)
    object.__setattr__(e.app.state.settings, "oidc_client_id", "id")
    object.__setattr__(e.app.state.settings, "oidc_client_secret", "secret")
    c = e.client
    assert c.get("/flights", follow_redirects=False).headers["location"] == "/login"   # remembers /flights
    with e.sf() as db:
        token = auth.new_setup_token(db)
    c.get(f"/setup/{token}", follow_redirects=False)
    r = c.get("/auth/callback", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
