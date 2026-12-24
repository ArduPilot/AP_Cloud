import html
import json
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, select

from app.config import Settings
from app.db import Base, migrate
from app.models import File, Flight, UploadToken, User
from app.storage.s3 import S3Storage
from tests.conftest import FIXTURES, Env


def grid_config(html: str, grid_id: str) -> dict:
    """The options a page hands to its apcloudGrid (see static/grid.js)."""
    import re
    m = re.search(r'apcloudGrid\(document.getElementById\("%s"\), (\{.*\})\);</script>' % re.escape(grid_id), html)
    assert m, f"no grid {grid_id!r} on the page"
    return json.loads(m.group(1))


def grid_rows(html: str, grid_id: str) -> list[dict]:
    return grid_config(html, grid_id)["data"]


def test_migrations_match_models(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    migrate(url, tmp_path)
    migrate(url, tmp_path)  # idempotent
    eng = create_engine(url)
    with eng.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_config_env_toml_precedence(tmp_path):
    (tmp_path / "config.toml").write_text('base_url = "https://files.example.com"\nlight_concurrency = 5\n'
                                          'cors_origins = ["https://a.example"]\n')
    s = Settings.load({"APCLOUD_DATA_DIR": str(tmp_path), "APCLOUD_LIGHT_CONCURRENCY": "3", "APCLOUD_HEAVY_ENABLED": "true"})
    assert s.base_url == "https://files.example.com" and s.light_concurrency == 3 and s.heavy_enabled is True
    assert s.all_cors_origins == ["https://files.example.com", "https://plot.ardupilot.org", "https://a.example"]
    assert s.https and s.database_url.startswith("sqlite:///") and len(s.secret_key) > 30
    assert Settings.load({"APCLOUD_DATA_DIR": str(tmp_path)}).secret_key == s.secret_key  # persisted


def test_s3_storage_with_stub_client(tmp_path):
    calls = []

    class Stub:
        def upload_file(self, path, bucket, key): calls.append(("put", bucket, key, Path(path).read_bytes()))
        def delete_object(self, Bucket, Key): calls.append(("del", Bucket, Key))
        def head_object(self, Bucket, Key): return {"ContentLength": 3}
        def generate_presigned_url(self, op, Params, ExpiresIn): return f"https://s3.example/{Params['Key']}?d={Params['ResponseContentDisposition']}"

    s = Settings.load({"APCLOUD_DATA_DIR": str(tmp_path), "APCLOUD_S3_BUCKET": "bkt", "APCLOUD_S3_PREFIX": "pre"})
    st = S3Storage(s, client=Stub())
    src = tmp_path / "f"
    src.write_bytes(b"abc")
    st.put_path("ab/cd", src)
    st.delete("ab/cd")
    assert calls == [("put", "bkt", "pre/ab/cd", b"abc"), ("del", "bkt", "pre/ab/cd")] and not src.exists()
    assert st.size("ab/cd") == 3 and st.exists("ab/cd")
    assert st.presigned_url("ab/cd", expires=60, filename="a b.bin", content_type="x", inline=False).startswith("https://s3.example/pre/ab/cd")


def test_download_redirects_for_s3_backend(tmp_path):
    e = Env(tmp_path)
    h = e.token()
    e.upload(h, "Plane1", "a.bin", b"abc")
    e.app.state.storage.local_path = lambda key: None
    e.app.state.storage.presigned_url = lambda key, **kw: "https://bucket.example/obj?sig=1"
    with e.sf() as db:
        f = db.scalar(select(File))
    from app.services import links
    r = e.client.get(links.file_url(e.settings, f, 60, absolute=False), follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://bucket.example/obj?sig=1"


def test_ui_pages_and_share_and_manifest(tmp_path):
    e = Env(tmp_path)
    h = e.token()
    e.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    e.upload(h, "Plane1", "d/clip.ts", (FIXTURES / "tiny.mp4").read_bytes())
    e.upload(h, "Plane1", "d/other.mp4", (FIXTURES / "tiny.mp4").read_bytes().replace(b"mp42", b"mp42"))
    e.upload(h, "Plane1", "d/p.jpg", (FIXTURES / "geotagged.jpg").read_bytes())
    e.worker().drain(60)
    admin = e.login(e.user("admin"))
    with e.sf() as db:
        fl = db.scalar(select(Flight))
    for path in ("/", "/flights", f"/flights/{fl.id}", f"/flights?flight={fl.id}", f"/flight-panel/{fl.id}", f"/flights/{fl.id}/photos",
                 "/files", "/files/Plane1", "/files/Plane1/d", "/files/Plane1/d?derived=1", "/upload", "/vehicles",
                 "/vehicles/1", "/admin"):
        r = admin.get(path)
        assert r.status_code == 200, (path, r.status_code)
    assert admin.get(f"/flights/{fl.id}", follow_redirects=False).headers["location"] == f"/flights?flight={fl.id}"
    page = admin.get(f"/flights?flight={fl.id}").text
    assert "Share flight link" in page and grid_config(page, "flights-grid")["selectedId"] == fl.id
    assert '<select name="vehicle"><option value="">all' not in page and "Where the listed" not in page
    with e.sf() as db:
        video = db.scalar(select(File).where(File.path.like("%clip.ts")))
        mp4 = db.scalar(select(File).where(File.path.like("%other.mp4")))
        log = db.scalar(select(File).where(File.kind == "bin"))
    page = admin.get(f"/file-panel/{video.id}").text   # .ts and .mp4 go to the video viewer
    assert ">Open</a>" in page and "/viewer/?url=" in page and "plot.ardupilot.org" not in page   # http server: bundled viewer
    assert "Download" in page and "done" in page
    assert "/viewer/?url=" in admin.get(f"/file-panel/{mp4.id}").text
    page = admin.get(f"/file-panel/{log.id}").text     # logs open in the UAV Log Viewer on plot.ardupilot.org
    assert ">Open</a>" in page and "https://plot.ardupilot.org/?file=http%3A%2F%2Ftestserver%2Ff%2F" in page
    e.app.state.settings = e.settings.with_overrides(base_url="https://files.example.org")   # https base: absolute links use it
    page = admin.get(f"/file-panel/{log.id}").text
    assert "https://plot.ardupilot.org/?file=https%3A%2F%2Ffiles.example.org%2Ff%2F" in page
    assert "https://files.example.org/viewer/?url=https%3A%2F%2Ffiles.example.org" in admin.get(f"/file-panel/{video.id}").text
    e.app.state.settings = e.settings
    assert "clip.ts" in [r["name"] for r in grid_rows(admin.get("/files/Plane1/d").text, "files-grid")]
    assert admin.get("/flights?vehicle=1&date_from=2026-06-01&date_to=2026-06-01").status_code == 200
    # what the filter form sends when "all" and no dates are chosen
    assert admin.get("/flights?vehicle=&date_from=&date_to=").status_code == 200
    old = admin.get("/flights?period=week").text      # the Dashboard's period buttons: July and August 2026 are long ago
    assert "Last 7 days" in old and 'class="btn primary" href="?period=week"' in old
    assert admin.get("/flights?period=bogus").status_code == 200
    assert 'class="btn primary" href="?period=all"' in admin.get("/flights").text
    custom = admin.get("/flights?date_from=2026-06-01").text
    assert 'class="btn primary" href="?period' not in custom and 'name="date_from" value="2026-06-01"' in custom
    assert ">Clear</a>" in custom.replace("</svg>", "") and ">Clear</a>" not in admin.get("/flights?period=week").text      # only while a range is set
    assert admin.get("/flights?vehicle=abc").status_code == 200
    with e.sf() as db:  # a second, shorter flight (and one with no duration at all)
        from datetime import datetime, timezone
        db.add(Flight(vehicle_id=fl.vehicle_id, start_utc=datetime(2026, 7, 1, tzinfo=timezone.utc), summary={"duration_s": 5}))
        db.add(Flight(vehicle_id=fl.vehicle_id, start_utc=datetime(2026, 8, 1, tzinfo=timezone.utc), summary={}))
        db.commit()
    # sorting happens in the browser (Tabulator); the server hands over every row, newest first, with and without a duration
    rows = grid_rows(admin.get("/flights").text, "flights-grid")
    assert [r["duration"] for r in rows][:2] == [None, 5] and len(rows) == 3 and rows[2]["board"] == "CubeOrange"
    assert all(r["url"] == f"/flights?flight={r['id']}" for r in rows)
    # sharing: flight share link works without an account; others are refused
    share = admin.post(f"/flights/{fl.id}/share", data={"csrf": admin.csrf, "hours": 2}).text
    url = html.unescape(share.split('value="')[1].split('"')[0]).replace("http://testserver", "")
    anon = e.login(0)
    anon.cookies.clear()
    r = anon.get(url)
    assert r.status_code == 200 and "clip.ts" in r.text and "/viewer/?url=" in r.text and "plot.ardupilot.org/?file=" in r.text
    assert anon.get(url.replace("sig=", "sig=1")).status_code == 403
    assert anon.get(f"/share/flight/{fl.id}").status_code == 403
    # manifest, via the signed share credentials and via session
    from app.services import links
    murl = links.flight_manifest_url(e.settings, fl).replace("http://testserver", "")
    m = anon.get(murl, headers={"Origin": "https://plot.ardupilot.org"})
    assert m.status_code == 200 and m.headers["access-control-allow-origin"] == "https://plot.ardupilot.org"
    data = m.json()
    kinds = {f["kind"] for f in data["files"]}
    assert {"bin", "video", "photo"} <= kinds and data["vehicle"] == "Plane1" and data["start_utc"]
    vid = next(f for f in data["files"] if f["kind"] == "video")
    assert vid["url"].startswith("http://testserver/f/") and "sig=" in vid["url"]
    assert anon.get(vid["url"].replace("http://testserver", "")).status_code == 200
    assert anon.get(f"/api/v1/flights/{fl.id}/manifest.json").status_code == 401
    # the viewer's static files are served same-origin once installed
    assert anon.get("/viewer/").status_code == 404


def test_viewer_static_mount(tmp_path):
    (tmp_path / "v").mkdir()
    (tmp_path / "v" / "index.html").write_text("<html>viewer</html>")
    e = Env(tmp_path, viewer_dir=str(tmp_path / "v"))
    assert "viewer" in e.client.get("/viewer/").text


def test_websplat_static_mount(tmp_path):
    e = Env(tmp_path)
    missing = e.client.get("/websplat/")
    assert missing.status_code == 404 and "WebSplat not installed" in missing.text
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "index.html").write_text("<html>websplat</html>")
    e = Env(tmp_path, websplat_dir=str(tmp_path / "w"))
    r = e.client.get("/websplat/")
    assert "websplat" in r.text and "x-frame-options" not in r.headers  # its splat viewer runs in an iframe


def test_admin_user_management_and_delete(tmp_path):
    e = Env(tmp_path)
    admin = e.login(e.user("admin"))
    admin.post("/admin/users", data={"csrf": admin.csrf, "email": "new@x.org", "role": "member"})
    from app.models import User
    with e.sf() as db:
        u = db.scalar(select(User).where(User.email == "new@x.org"))
        assert u.role == "member" and u.oidc_issuer == ""
    admin.post(f"/admin/users/{u.id}", data={"csrf": admin.csrf, "role": "viewer"})
    with e.sf() as db:
        assert db.get(User, u.id).role == "viewer"
    # delete removes the object too
    h = e.token()
    e.upload(h, "Plane1", "a.bin", b"abc")
    with e.sf() as db:
        f = db.scalar(select(File))
        key = f.storage_key
    assert e.app.state.storage.exists(key)
    admin.post(f"/files/{f.id}/delete", data={"csrf": admin.csrf})
    assert not e.app.state.storage.exists(key)
    with e.sf() as db:
        assert db.scalar(select(File)) is None


def test_retention_deletes_old_video_only(tmp_path):
    from datetime import timedelta
    from app.models import utcnow
    from app.processors.worker import enforce_retention
    e = Env(tmp_path, retention_video_days=30)
    h = e.token()
    e.upload(h, "Plane1", "old.mp4", b"v")
    e.upload(h, "Plane1", "old.bin", b"b")
    with e.sf() as db:
        for f in db.scalars(select(File)):
            f.created_at = utcnow() - timedelta(days=100)
        db.commit()
    assert enforce_retention(e.sf, e.app.state.storage, e.settings) == 1
    with e.sf() as db:
        assert [f.name for f in db.scalars(select(File))] == ["old.bin"]


def test_admin_users_grid_with_details_panel_and_in_place_role_change(tmp_path):
    e = Env(tmp_path)
    admin_id, member_id = e.user("admin", "boss@x.org"), e.user("member", "m@x.org")
    admin, member = e.login(admin_id), e.login(member_id)
    page = admin.get("/admin").text
    rows = grid_rows(page, "users-grid")
    assert {r["email"] for r in rows} == {"boss@x.org", "m@x.org"}
    assert grid_config(page, "users-grid")["selectedId"] == admin_id and 'id="user-panel"' in page and "boss@x.org" in page.split('id="user-panel"')[1]
    assert member.get(f"/user-panel/{member_id}").status_code == 403
    r = admin.post(f"/user-panel/{member_id}/role", data={"csrf": admin.csrf, "role": "viewer"})
    assert "Saved." in r.text and '"role": "viewer"' in r.headers["HX-Trigger"] and "rowSaved" in r.headers["HX-Trigger"]
    assert "cannot demote yourself" in admin.post(f"/user-panel/{admin_id}/role", data={"csrf": admin.csrf, "role": "viewer"}).text
    assert admin.post(f"/user-panel/{member_id}/role", data={"csrf": admin.csrf, "role": "root"}).status_code == 400
    with e.sf() as db:
        assert db.get(User, member_id).role == "viewer" and db.get(User, admin_id).role == "admin"
