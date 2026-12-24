"""Vehicles: autopilot CPU ids, pending vehicles, the dashboard, pictures and the vehicles page."""
import io
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image
from sqlalchemy import create_engine, func, select, text

from app.models import VEHICLE_TYPES, File, Flight, Job, UploadToken, Vehicle, VehicleAutopilot, utcnow
from app.security import hash_token
from app.services import vehicles as vehiclesvc
from tests.conftest import FIXTURES, Env
from tests.test_misc import grid_config, grid_rows

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "processors"))
import _lib  # noqa: E402

CPU = "0034002B 32385110 31333631"


def png(size=(64, 48), colour=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, "PNG")
    return buf.getvalue()


def any_token(env: Env, plain="tok-any") -> dict:
    with env.sf() as db:
        db.add(UploadToken(vehicle_id=None, label="any", token_hash=hash_token(plain)))
        db.commit()
    return {"Authorization": f"Bearer {plain}"}


# --- autopilot identity -----------------------------------------------------------------------------

def test_parse_fc_string_like_logfinder():
    ap = _lib.parse_fc_string("CubeOrange 003d002b 32385110 31333631")
    assert ap == {"board": "CubeOrange", "cpu_id": "003D002B 32385110 31333631",
                  "fc_string": "CubeOrange 003D002B 32385110 31333631"}
    assert _lib.parse_fc_string("Pixhawk1-1M 0034002B 32385110 31333631")["board"] == "Pixhawk1-1M"
    for junk in ("ChibiOS: 1a2b3c4d", "Param space used: 1234/6144", "ArduPlane V4.5.1 (abcd1234)", "", None,
                 "CubeOrange 0034002B 32385110"):  # needs the full 96-bit id
        assert _lib.parse_fc_string(junk) is None


def test_vehicle_class_from_firmware_and_mav_type():
    assert _lib.vehicle_class_from_firmware("ArduCopter", {"FRAME_CLASS": 1}) == "copter"
    assert _lib.vehicle_class_from_firmware("ArduCopter", {"FRAME_CLASS": 6}) == "heli"
    assert _lib.vehicle_class_from_firmware("ArduRover", {"FRAME_CLASS": 2}) == "boat"
    assert _lib.vehicle_class_from_firmware("ArduRover", {}) == "rover"
    assert _lib.vehicle_class_from_firmware("ArduPlane", {}) == "plane"
    assert _lib.vehicle_class_from_mav_type("MAV_TYPE_QUADROTOR") == "copter"
    assert _lib.vehicle_class_from_mav_type("helicopter") == "heli"
    assert _lib.vehicle_class_from_mav_type("SURFACE_BOAT") == "boat"


def test_flight_learns_autopilot_and_type_from_bin_and_tlog(env):
    h = env.token()
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.upload(h, "Plane1", "d/m.tlog", (FIXTURES / "two_flights.tlog").read_bytes())
    env.worker().drain(60)
    with env.sf() as db:
        v = db.scalar(select(Vehicle))
        assert v.vehicle_type == "plane" and v.status == "active"
        assert [(a.board, a.cpu_id) for a in v.autopilots] == [("CubeOrange", CPU)]  # one CPU id, however many logs
        assert all(f.summary["autopilot"]["cpu_id"] == CPU for f in db.scalars(select(Flight)))
        assert v.autopilots[0].first_seen <= v.autopilots[0].last_seen


def test_vehicle_can_have_several_autopilots_and_flags_shared_ones(env):
    a, b = env.vehicle("Plane1"), env.vehicle("Plane2")
    t0 = datetime(2026, 6, 1, tzinfo=timezone.utc)

    def fly(vid, cpu, day):
        f = Flight(vehicle_id=vid, start_utc=t0 + timedelta(days=day), end_utc=t0 + timedelta(days=day, minutes=5),
                   summary={"vehicle_type": "plane", "autopilot": {"board": "CubeOrange", "cpu_id": cpu}})
        with env.sf() as db:
            db.add(f)
            db.flush()
            vehiclesvc.learn_from_flight(db, db.get(Vehicle, vid), f)
            db.commit()

    fly(a, CPU, 0)
    fly(a, CPU, 3)                       # same autopilot again: still one row, last_seen moves on
    fly(a, "11111111 22222222 33333333", 10)   # the autopilot was replaced
    fly(b, CPU, 20)                      # the old autopilot turns up on another vehicle
    with env.sf() as db:
        va, vb = db.get(Vehicle, a), db.get(Vehicle, b)
        assert [x.cpu_id for x in va.autopilots] == [CPU, "11111111 22222222 33333333"]
        assert va.autopilots[0].last_seen == t0 + timedelta(days=3, minutes=5)
        assert [v.name for v in vehiclesvc.other_vehicles_with_autopilot(db, va)] == ["Plane2"]
        assert [v.name for v in vehiclesvc.other_vehicles_with_autopilot(db, vb)] == ["Plane1"]
        stats = vehiclesvc.vehicle_stats(db, va)
        assert stats.flights == 3 and stats.last_flight.start_utc == t0 + timedelta(days=10)


def test_vehicle_stats_last_location_and_totals(env):
    vid = env.vehicle("Plane1")
    with env.sf() as db:
        track = {"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[10.0, 20.0, 5], [11.5, 21.5, 5]]}}
        db.add(Flight(vehicle_id=vid, start_utc=datetime(2026, 6, 2, tzinfo=timezone.utc), track=track,
                      summary={"duration_s": 60, "distance_m": 1000}))
        db.add(Flight(vehicle_id=vid, start_utc=datetime(2026, 6, 3, tzinfo=timezone.utc),  # newest, no position at all
                      summary={"duration_s": 30, "distance_m": 500}))
        db.commit()
        s = vehiclesvc.vehicle_stats(db, db.get(Vehicle, vid))
    assert (s.flights, s.duration_s, s.distance_m) == (2, 90, 1500)
    assert s.last_location == (21.5, 11.5)  # lat, lon of the last point of the latest flight that has one


# --- pending vehicles ---------------------------------------------------------------------------------

def test_any_vehicle_token_creates_pending_vehicle_but_bound_token_cannot(env):
    body = b"hello"
    env.upload(any_token(env), "NewPlane", "a.txt", body)
    with env.sf() as db:
        v = db.scalar(select(Vehicle).where(Vehicle.name == "NewPlane"))
        assert v is not None and v.status == "pending"
    # a vehicle-bound token still may only use its own vehicle, and cannot create others
    bound = env.token("Plane1")
    assert env.start_upload(bound, "Other", "a.txt", b"hello").status_code == 403
    with env.sf() as db:
        assert db.scalar(select(Vehicle).where(Vehicle.name == "Other")) is None


def test_stat_does_not_create_vehicles(env):
    assert env.client.get("/api/v1/files/Ghost/a.txt", headers=any_token(env)).status_code == 404
    with env.sf() as db:
        assert db.scalar(select(Vehicle).where(Vehicle.name == "Ghost")) is None


def test_confirm_pending_vehicle(env):
    env.upload(any_token(env), "NewPlane", "a.txt", b"hello")
    with env.sf() as db:
        vid = db.scalar(select(Vehicle.id).where(Vehicle.name == "NewPlane"))
    viewer = env.login(env.user("viewer"))
    assert viewer.post(f"/vehicles/{vid}/confirm", data={"csrf": viewer.csrf}).status_code == 403
    member = env.login(env.user("member"))
    assert member.post(f"/vehicles/{vid}/confirm", data={"csrf": member.csrf, "next": "dashboard"},
                       follow_redirects=False).headers["location"] == "/"
    with env.sf() as db:
        v = db.get(Vehicle, vid)
        assert v.status == "active" and v.owner_id is not None


def test_merge_pending_into_existing(env):
    h = any_token(env)
    env.upload(h, "Real", "a.txt", b"one")
    env.upload(h, "Unknown-1", "b.txt", b"two")
    member = env.login(env.user("admin"))  # a member may only merge into vehicles they own
    with env.sf() as db:
        real, unk = (db.scalar(select(Vehicle.id).where(Vehicle.name == n)) for n in ("Real", "Unknown-1"))
        db.get(Vehicle, real).status = "active"
        db.commit()
    viewer = env.login(env.user("viewer"))
    assert viewer.post(f"/vehicles/{unk}/merge", data={"csrf": viewer.csrf, "into": real}).status_code == 403
    r = member.post(f"/vehicles/{unk}/merge", data={"csrf": member.csrf, "into": real}, follow_redirects=False)
    assert r.headers["location"] == f"/vehicles/{real}"
    with env.sf() as db:
        assert db.get(Vehicle, unk) is None
        assert sorted(db.scalars(select(File.path).where(File.vehicle_id == real))) == ["Real/a.txt", "Real/b.txt"]


def test_merge_drops_a_file_the_owner_already_has(env):
    h = any_token(env)
    env.upload(h, "Real", "a.txt", b"one")
    env.upload(h, "Unknown-1", "a.txt", b"one")
    env.upload(h, "Unknown-1", "c.txt", b"three")
    member = env.login(env.user("admin"))
    with env.sf() as db:
        real, unk = (db.scalar(select(Vehicle.id).where(Vehicle.name == n)) for n in ("Real", "Unknown-1"))
        db.get(Vehicle, real).status = "active"
        db.commit()
    r = member.post(f"/vehicles/{unk}/merge", data={"csrf": member.csrf, "into": real}, follow_redirects=False)
    assert r.status_code == 303
    with env.sf() as db:
        assert db.get(Vehicle, unk) is None
        assert sorted(db.scalars(select(File.path).where(File.vehicle_id == real))) == ["Real/a.txt", "Real/c.txt"]


def test_stale_delete_does_not_remove_another_file(env):
    env.upload(any_token(env), "Plane1", "a.txt", b"one")
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        fid = db.scalar(select(File.id).where(File.path == "Plane1/a.txt"))
    r = admin.post(f"/file-panel/{fid}/delete", data={"csrf": admin.csrf, "sha256": "0" * 64})
    assert "That file has changed" in r.text
    with env.sf() as db:
        assert db.get(File, fid) is not None


def test_deleting_the_last_file_of_a_flight_removes_the_flight(env):
    env.upload(any_token(env), "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    with env.sf() as db:
        fid = db.scalar(select(File.id).where(File.path.like("%1.BIN")))
        assert db.scalar(select(func.count()).select_from(Flight)) == 1
    admin = env.login(env.user("admin"))
    assert admin.post(f"/files/{fid}/delete", data={"csrf": admin.csrf}).status_code in (200, 303)
    with env.sf() as db:
        assert db.scalar(select(func.count()).select_from(Flight)) == 0


# --- dashboard ------------------------------------------------------------------------------------------

def test_dashboard_overview_and_attention_area(env):
    h = env.token()
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.upload(any_token(env), "Brand-New", "x.bin", (FIXTURES / "short.bin").read_bytes().replace(b"0034002B", b"00AA00BB"))
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    # the fixtures fly in June 2026; make "now" be that week so they count as recent
    with env.sf() as db:
        for f in db.scalars(select(Flight)):
            f.start_utc = utcnow() - timedelta(hours=2)
            f.end_utc = f.start_utc + timedelta(seconds=60)
        db.commit()
    page = admin.get("/").text
    assert "Dashboard" in page and "Needs attention" in page and "1 pending vehicle</a>" in page
    assert 'href="/vehicles?status=pending"' in page and "Create vehicle" not in page   # created on the Vehicles page
    vpage = admin.get("/vehicles?status=pending").text
    assert grid_config(vpage, "vehicles-grid")["filterValues"] == {"status": "pending"} and "<h2>Brand-New" in vpage
    assert grid_config(admin.get("/vehicles?status=junk").text, "vehicles-grid")["filterValues"] is None
    rows = grid_rows(page, "dash-flights")
    assert len(rows) >= 2 and {r["vehicle"] for r in rows} == {"Plane1", "Brand-New"}
    for period in ("day", "week", "month", "junk"):
        assert admin.get(f"/?period={period}").status_code == 200
    # flights that were flown and received 20 days ago drop out of the short windows but not the 30-day one
    with env.sf() as db:
        for f in db.scalars(select(Flight)):
            f.start_utc = f.created_at = utcnow() - timedelta(days=20)
        db.commit()
    for period, expected in (("day", 0), ("week", 0), ("month", 2)):
        page = admin.get(f"/?period={period}").text
        assert len(grid_rows(page, "dash-flights")) == expected, period
        assert len(grid_rows(page, "dash-vehicles")) == expected, period


def test_dashboard_all_clear_and_empty(env):
    admin = env.login(env.user("admin"))
    page = admin.get("/").text
    assert "Needs attention" not in page and grid_rows(page, "dash-flights") == []


# --- pictures ------------------------------------------------------------------------------------------------

def test_default_pictures_exist_for_every_type():
    static = Path(__file__).resolve().parent.parent / "app" / "static" / "vehicle-types"
    for t in (*VEHICLE_TYPES, "generic"):
        assert (static / f"{t}.svg").read_text().startswith("<svg"), t


def test_vehicle_picture_upload_serve_replace_remove(env):
    owner = env.user("member", "owner@x.org")
    vid = env.vehicle("Heli1", owner=owner)
    with env.sf() as db:
        db.get(Vehicle, vid).vehicle_type = "heli"
        db.commit()
    c = env.login(owner)
    page = c.get(f"/vehicles/{vid}").text
    assert "/static/vehicle-types/heli.svg" in page and "Upload picture" in page
    assert c.get(f"/vehicles/{vid}/image").status_code == 404

    big = png((3000, 2000))
    r = c.post(f"/vehicles/{vid}/image", data={"csrf": c.csrf}, files={"image": ("me.png", big, "image/png")},
               follow_redirects=False)
    assert r.status_code == 303
    page = c.get(f"/vehicles/{vid}").text
    assert f"/vehicles/{vid}/image?v=" in page and "/static/vehicle-types/heli.svg" not in page.split("vehicle-pic")[0][-200:]
    img = c.get(f"/vehicles/{vid}/image")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    im = Image.open(io.BytesIO(img.content))
    assert im.format == "JPEG" and max(im.size) == 1280  # re-encoded and downscaled
    with env.sf() as db:
        first_key = db.get(Vehicle, vid).image_key
    assert env.app.state.storage.exists(first_key)

    c.post(f"/vehicles/{vid}/image", data={"csrf": c.csrf}, files={"image": ("b.png", png(), "image/png")})
    with env.sf() as db:
        second_key = db.get(Vehicle, vid).image_key
    assert second_key != first_key and not env.app.state.storage.exists(first_key)  # the old object is not leaked

    c.post(f"/vehicles/{vid}/image/delete", data={"csrf": c.csrf})
    with env.sf() as db:
        assert db.get(Vehicle, vid).image_key is None
    assert not env.app.state.storage.exists(second_key)
    assert "/static/vehicle-types/heli.svg" in c.get(f"/vehicles/{vid}").text


def test_vehicle_picture_rejects_junk_and_other_members(env):
    owner = env.user("member", "owner@x.org")
    vid = env.vehicle("Plane1", owner=owner)
    c = env.login(owner)
    for name, data in (("x.png", b"not an image at all"), ("x.png", b"")):
        r = c.post(f"/vehicles/{vid}/image", data={"csrf": c.csrf}, files={"image": (name, data, "image/png")},
                   follow_redirects=True)
        assert "not a picture we can read" in r.text
    with env.sf() as db:
        assert db.get(Vehicle, vid).image_key is None
    other = env.login(env.user("member", "other@x.org"))
    assert other.post(f"/vehicles/{vid}/image", data={"csrf": other.csrf},
                      files={"image": ("a.png", png(), "image/png")}).status_code == 403
    assert c.post(f"/vehicles/{vid}/image", data={"csrf": "wrong"},
                  files={"image": ("a.png", png(), "image/png")}).status_code == 403
    viewer = env.login(env.user("viewer"))
    assert viewer.get(f"/vehicles/{vid}/image").status_code == 404  # readable by any signed-in user once set


# --- the vehicles page ----------------------------------------------------------------------------------------

def test_vehicles_page_lists_all_and_shows_selected_details(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.upload(h, "Plane1", "d/p.jpg", (FIXTURES / "geotagged.jpg").read_bytes())
    for n in range(12):
        env.vehicle(f"Extra{n}")
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    page = admin.get("/vehicles").text
    rows = grid_rows(page, "vehicles-grid")
    assert len(rows) == 13 and "<h2>Extra0" in page  # the first vehicle is shown
    assert grid_config(page, "vehicles-grid")["pageSize"] == 10
    plane = next(r for r in rows if r["name"] == "Plane1")
    assert plane["flights"] == 1 and plane["board"] == "CubeOrange" and plane["type"] == "plane"
    assert plane["image"] == "/static/vehicle-types/plane.svg" and plane["url"] == f"/vehicles/{plane['id']}"

    page = admin.get(plane["url"]).text
    assert f'"selectedId": {plane["id"]}' in page          # the row is highlighted in the list above
    assert CPU in page and "Total flight time" in page and "Last location" in page and "openstreetmap.org" in page
    flights = grid_rows(page, "vehicle-flights")
    files = grid_rows(page, "vehicle-files")
    assert len(flights) == 1 and flights[0]["id"] == 1
    assert sorted(r["name"] for r in files) == ["1.BIN", "p.jpg"]  # originals only, not derived files
    assert f"/flights?vehicle={plane['id']}" in page and "/files/Plane1" in page and "/upload?vehicle=Plane1" in page
    assert "Firmware" in page and "plane 4.5.1" in page and "last seen" in page
    assert "date_from=2026-06-01&amp;date_to=2026-06-01" in page          # last seen links to that day's flights
    assert "<h3>Settings" not in page and "<h3>Picture" not in page and "Update vehicle picture" in page
    assert page.index("<dt>Name</dt>") < page.index("<dt>Type</dt>") < page.index("<dt>Notes</dt>")  # edited in place, not below
    assert page.index(">Files</a>") < page.index("Cloud Upload Settings")
    assert "AP_CameraGimbal Cloud Upload" not in page and "default plane picture" not in page
    assert page.index("Cloud Upload Settings") < page.index("Token label")  # tokens live in the same box
    assert 'id="add-vehicle"' in page and "hidden" in page.split('id="add-vehicle"')[1].split(">")[0]
    assert env.login(env.user("admin", "a2@x.org")).get("/vehicles/%d" % env.vehicle("Extra0")).text.count("unknown") >= 1
    assert admin.get("/vehicles/999").status_code == 404


def test_upload_page_has_browse_and_upload_on_top_and_a_results_grid(env):
    env.vehicle("Plane1")
    m = env.login(env.user("member"))
    page = m.get("/upload").text
    assert 'id="files"' in page and 'id="go"' in page and 'id="upload-grid"' in page and 'id="file-panel"' in page
    assert page.index('id="go"') < page.index('id="upload-grid"')          # Browse/Upload first, results after
    assert "You choose the vehicle afterwards" in page and "<select" not in page.split('id="results"')[0].replace('<select name="lang"', "")
    assert "Files go into the vehicle <strong>Plane1</strong>" in m.get("/upload?vehicle=Plane1").text
    assert "You choose the vehicle afterwards" in m.get("/upload?vehicle=Nope").text


def test_create_vehicle_with_type_and_rename_keeps_type_editable(env):
    admin = env.login(env.user("admin"))
    admin.post("/vehicles", data={"name": "Boat1", "vehicle_type": "boat", "csrf": admin.csrf})
    with env.sf() as db:
        v = db.scalar(select(Vehicle).where(Vehicle.name == "Boat1"))
        assert v.vehicle_type == "boat" and v.status == "active"
        vid = v.id
    admin.post(f"/vehicles/{vid}/rename", data={"name": "Boat2", "vehicle_type": "nonsense", "notes": "n", "csrf": admin.csrf})
    with env.sf() as db:
        v = db.get(Vehicle, vid)
        assert (v.name, v.vehicle_type, v.notes) == ("Boat2", None, "n")  # unknown types are ignored


def test_flight_page_shows_autopilot(env):
    h = env.token()
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        fid = db.scalar(select(Flight.id))
    page = admin.get(f"/flights/{fid}").text
    assert "CubeOrange" in page and CPU in page and "sysid" not in page


# --- upgrading an existing database -------------------------------------------------------------------------------

def test_upgrade_from_first_schema_keeps_vehicles_and_tokens(tmp_path):
    from alembic import command
    from alembic.config import Config
    import app.db as appdb
    url = f"sqlite:///{tmp_path / 'old.db'}"
    pkg = Path(appdb.__file__).resolve().parent
    cfg = Config(str(pkg / "alembic.ini"))
    cfg.set_main_option("script_location", str(pkg / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "0001")
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("insert into vehicles (id, name, sysid, notes, created_at) values (1, 'Old1', 7, '', '2026-01-01')"))
        c.execute(text("insert into upload_tokens (id, vehicle_id, token_hash, label, created_at, revoked) "
                       "values (1, 1, 'h', 'cam', '2026-01-01', 0)"))
    appdb.migrate(url)
    with eng.connect() as c:
        row = c.execute(text("select name, status, vehicle_type, image_key from vehicles")).one()
        assert tuple(row) == ("Old1", "active", None, None)
        assert c.execute(text("select vehicle_id from upload_tokens")).scalar() == 1
        assert "sysid" not in [r[1] for r in c.execute(text("pragma table_info(vehicles)"))]
        c.execute(text("select count(*) from vehicle_autopilots")).scalar()


# --- unknown vehicles: merge by autopilot, or create from the log --------------------------------------------

def member_upload(env, c, folder, name, data):
    return env.upload({"X-CSRF-Token": c.csrf}, folder, name, data, client=c)


def test_pending_vehicle_is_merged_into_the_vehicle_that_owns_its_autopilot(env):
    env.upload(env.token("Plane1"), "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    m = env.login(env.user("member"))
    data = (FIXTURES / "short.bin").read_bytes() + b"\0"  # a different file, same autopilot
    member_upload(env, m, "Unknown-20261209-101500/d", "again.bin", data)
    with env.sf() as db:
        assert db.scalar(select(Vehicle).where(Vehicle.name == "Unknown-20261209-101500")).status == "pending"
    env.worker().drain(60)
    with env.sf() as db:
        assert db.scalar(select(Vehicle).where(Vehicle.name.like("Unknown%"))) is None  # folded into Plane1
        plane = db.scalar(select(Vehicle).where(Vehicle.name == "Plane1"))
        paths = sorted(f.path for f in db.scalars(select(File).where(File.vehicle_id == plane.id, File.processor_name.is_(None))))
        assert paths == ["Plane1/d/1.BIN", "Plane1/d/again.bin"]
        assert all(f.vehicle_id == plane.id for f in db.scalars(select(File)))
        assert len({a.cpu_id for a in plane.autopilots}) == 1
        assert db.scalar(select(func.count()).select_from(Job).where(Job.vehicle_id != plane.id)) == 0
        assert {f.vehicle_id for f in db.scalars(select(Flight))} == {plane.id}
        assert all(f.path.startswith("Plane1/") for f in db.scalars(select(File)))  # derived files too


def test_unknown_upload_with_new_autopilot_waits_to_be_created_from_the_log(env):
    m = env.login(env.user("member"))
    data = (FIXTURES / "short.bin").read_bytes().replace(b"0034002B", b"00AA00BB")
    member_upload(env, m, "Unknown-20261209-101500", "log.bin", data)
    env.worker().drain(60)
    with env.sf() as db:
        v = db.scalar(select(Vehicle).where(Vehicle.name == "Unknown-20261209-101500"))
        assert v.status == "pending" and v.vehicle_type == "plane" and v.autopilots[0].cpu_id.startswith("00AA00BB")
        vid = v.id
    assert "Unknown-20261209-101500" in m.get("/").text
    r = m.post(f"/vehicles/{vid}/confirm", data={"csrf": m.csrf, "name": "Bad/Name", "next": "dashboard"}, follow_redirects=True)
    assert "invalid" in r.text.lower()
    m.post(f"/vehicles/{vid}/confirm", data={"csrf": m.csrf, "name": "My Plane", "next": "dashboard"})
    with env.sf() as db:
        v = db.get(Vehicle, vid)
        assert (v.name, v.status) == ("My Plane", "active")
        assert all(f.path.startswith("My Plane/") for f in db.scalars(select(File)))  # derived files followed the rename


def test_two_known_owners_leave_the_pending_vehicle_for_a_person(env):
    a, b = env.vehicle("A"), env.vehicle("B")
    with env.sf() as db:
        for vid in (a, b):
            db.add(VehicleAutopilot(vehicle_id=vid, cpu_id="00AA00BB 32385110 31333631", board="CubeOrange"))
        db.commit()
    m = env.login(env.user("member"))
    data = (FIXTURES / "short.bin").read_bytes().replace(b"0034002B", b"00AA00BB")
    member_upload(env, m, "Unknown-1", "log.bin", data)
    env.worker().drain(60)
    with env.sf() as db:
        assert db.scalar(select(Vehicle).where(Vehicle.name == "Unknown-1")).status == "pending"
    assert "1 pending vehicle" in m.get("/").text
    with env.sf() as db:
        pid = db.scalar(select(Vehicle.id).where(Vehicle.name == "Unknown-1"))
    assert "also flown" in m.get(f"/vehicles/{pid}").text


def test_files_page_lists_every_file_with_vehicle_folder_and_both_dates(env):
    h = env.token()
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.upload(env.token("Plane2"), "Plane2", "x/notes.txt", b"hi")
    env.upload(h, "Plane1", "d/p.jpg", (FIXTURES / "geotagged.jpg").read_bytes())
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    page = admin.get("/files").text
    cfg = grid_config(page, "files-all")
    assert [c["title"] for c in cfg["columns"]] == ["Filename", "Vehicle", "Folder", "File Type", "Size", "Flight date",
                                                    "Uploaded", "Flight"]
    rows = {r["name"]: r for r in cfg["data"]}
    assert set(rows) == {"1.BIN", "notes.txt", "p.jpg"}                    # originals only until "show derived"
    b = rows["1.BIN"]
    assert b["vehicle"] == "Plane1" and b["vehicle_url"].startswith("/vehicles/") and b["folder"] == "d"
    assert b["folder_url"] == "/files/Plane1/d" and b["flight_date"].startswith("2026-06-01T03:00")  # recorded time
    assert b["created"] > b["flight_date"] and b["flight_url"].startswith("/flights?flight=")
    assert rows["notes.txt"]["flight_date"] is None
    assert len(grid_rows(admin.get("/files?derived=1").text, "files-all")) > 3  # plus the thumbnail
    sub = grid_config(admin.get("/files/Plane1/d").text, "files-grid")
    assert [c["title"] for c in sub["columns"]][:2] == ["Filename", "File Type"] and "Flight date" in [c["title"] for c in sub["columns"]]


def test_every_flights_grid_has_the_same_columns_and_filters_are_on_the_full_pages(env):
    h = env.token()
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    titles = lambda page, gid: [c["title"] for c in grid_config(page, gid)["columns"]]
    flights = titles(admin.get("/flights").text, "flights-grid")
    assert flights[:3] == ["Flight", "Date", "Vehicle"]
    assert titles(admin.get("/?period=all").text, "dash-flights") == flights
    assert titles(admin.get("/vehicles/1").text, "vehicle-flights") == flights
    assert titles(admin.get("/?period=all").text, "dash-vehicles") == titles(admin.get("/vehicles").text, "vehicles-grid")
    for page, gid in (("/flights", "flights-grid"), ("/files", "files-all"), ("/files/Plane1/d", "files-grid"),
                      ("/vehicles", "vehicles-grid")):
        assert grid_config(admin.get(page).text, gid)["filters"] is True, page
    assert not grid_config(admin.get("/").text, "dash-flights")["filters"]
    # the "all time" period has no date limit
    with env.sf() as db:
        for f in db.scalars(select(Flight)):
            f.start_utc = f.created_at = utcnow() - timedelta(days=400)
        db.commit()
    assert grid_rows(admin.get("/?period=month").text, "dash-flights") == []
    page = admin.get("/?period=all").text
    assert len(grid_rows(page, "dash-flights")) == 1 and "All time" in page
    assert grid_config(admin.get("/flights").text, "flights-grid")["columns"][0]["type"] == "ref"


# --- viewing and editing a file's vehicle, folder and flight -------------------------------------------------------

def no_gps_bin(tmp_path, cpu_from=b"0034002B", cpu_to=b"00CC00DD") -> bytes:
    from tests.make_fixtures import make_bin
    make_bin(tmp_path / "bench.bin", gps=False)
    return (tmp_path / "bench.bin").read_bytes().replace(cpu_from, cpu_to)


def uploaded_ids(env, c, folder, name, data):
    member_upload(env, c, folder, name, data)
    env.worker().drain(60)
    with env.sf() as db:
        return db.scalar(select(File.id).where(File.path == f"{folder}/{name}"))


def post_meta(c, fid, **form):
    return c.post(f"/file-panel/{fid}/save", data={"csrf": c.csrf, **form})


def test_a_log_without_a_gps_fix_still_names_its_autopilot_and_can_be_made_into_a_vehicle(env, tmp_path):
    m = env.login(env.user("member"))
    fid = uploaded_ids(env, m, "Unknown-20261209-101500", "BARO.bin", no_gps_bin(tmp_path))
    with env.sf() as db:
        f = db.get(File, fid)
        assert f.flight_id is None and db.scalar(select(func.count()).select_from(Flight)) == 0   # no flight, as before
        v = db.get(Vehicle, f.vehicle_id)
        assert v.status == "pending" and v.vehicle_type == "plane" and v.autopilots[0].cpu_id.startswith("00CC00DD")
    panel = m.get(f"/file-panel/{fid}").text
    assert "No flight was created" in panel and "CubeOrange" in panel and "4.5.1" in panel and "bench or indoor" in panel
    assert 'hx-post="/file-panel/%d/save"' % fid in panel and "(new vehicle…)" in panel
    r = post_meta(m, fid, vehicle="new", new_vehicle="Bench Quad", folder="2026-12-09", flight="")
    assert "Saved." in r.text
    import json as _json
    row = _json.loads(r.headers["HX-Trigger"])["fileSaved"]
    assert row["vehicle"] == "Bench Quad" and row["folder"] == "2026-12-09" and row["id"] == fid
    with env.sf() as db:
        f = db.get(File, fid)
        v = db.get(Vehicle, f.vehicle_id)
        assert (f.path, v.name, v.status, v.owner_id is not None) == ("Bench Quad/2026-12-09/BARO.bin", "Bench Quad", "active", True)
        assert [a.cpu_id[:8] for a in v.autopilots] == ["00CC00DD"]
        assert db.scalar(select(Vehicle).where(Vehicle.name.like("Unknown%"))) is None   # the emptied pending vehicle is gone
        assert all(j.vehicle_id == v.id for j in db.scalars(select(Job)))


def test_moving_a_file_in_a_flight_moves_the_whole_flight_and_derived_files(env):
    h = env.token("Plane1")
    for name, fx in (("1.BIN", "short.bin"), ("clip.mp4", "tiny.mp4"), ("p.jpg", "geotagged.jpg")):
        env.upload(h, "Plane1", f"d/{name}", (FIXTURES / fx).read_bytes())
    env.worker().drain(60)
    env.vehicle("Plane2")
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        fid = db.scalar(select(File.id).where(File.path == "Plane1/d/1.BIN"))
        p2 = db.scalar(select(Vehicle.id).where(Vehicle.name == "Plane2"))
        flight_id = db.get(File, fid).flight_id
        assert db.scalar(select(func.count()).select_from(File).where(File.path.like("%/.derived/%"))) >= 1
    r = post_meta(admin, fid, vehicle=str(p2), folder="moved", flight=f"#{flight_id}")
    assert "Saved." in r.text
    with env.sf() as db:
        paths = {f.path for f in db.scalars(select(File))}
        assert "Plane2/moved/1.BIN" in paths                       # the edited file takes the new folder
        assert "Plane2/d/clip.mp4" in paths and "Plane2/d/p.jpg" in paths   # its flight mates keep theirs
        assert all(p.startswith("Plane2/") for p in paths)          # derived files included
        assert db.get(Flight, flight_id).vehicle_id == p2
        assert {f.vehicle_id for f in db.scalars(select(File))} == {p2} and {j.vehicle_id for j in db.scalars(select(Job))} == {p2}
        thumbs = [f for f in db.scalars(select(File)) if f.is_derived]
        assert thumbs and all(f.vehicle_id == p2 for f in thumbs)


def test_edit_only_the_folder_or_the_flight_of_one_file(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.upload(h, "Plane1", "d/p.jpg", (FIXTURES / "geotagged.jpg").read_bytes())
    env.upload(h, "Plane1", "d/notes.txt", b"hello")
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        vid = db.scalar(select(Vehicle.id))
        notes = db.scalar(select(File.id).where(File.path == "Plane1/d/notes.txt"))
        photo = db.scalar(select(File.id).where(File.path == "Plane1/d/p.jpg"))
        flight_id = db.get(File, photo).flight_id
        assert db.get(File, notes).flight_id is None
    assert "Saved." in post_meta(admin, notes, vehicle=str(vid), folder="d", flight=str(flight_id)).text   # plain number works
    assert "Saved." in post_meta(admin, photo, vehicle=str(vid), folder="d", flight="").text               # detach
    with env.sf() as db:
        assert db.get(File, notes).flight_id == flight_id and db.get(File, photo).flight_id is None
        assert any(f.path.startswith("Plane1/d/.derived/p.jpg/") and f.flight_id is None for f in db.scalars(select(File))) \
            or not any(f.path.startswith("Plane1/d/.derived/p.jpg/") for f in db.scalars(select(File)))
    assert "Saved." in post_meta(admin, notes, vehicle=str(vid), folder="a/b", flight=str(flight_id)).text
    with env.sf() as db:
        assert db.get(File, notes).path == "Plane1/a/b/notes.txt"
    # the "files with no flight" are exactly the ones with a blank Flight in the grid
    rows = grid_rows(admin.get("/files").text, "files-all")
    assert {r["name"] for r in rows if r["flight_id"] is None} == {"p.jpg"}


def test_file_edit_errors_change_nothing(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.upload(h, "Plane1", "e/1.BIN", (FIXTURES / "short.bin").read_bytes() + b"1")
    env.upload(env.token("Plane2"), "Plane2", "d/x.txt", b"x")
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        a = db.scalar(select(File.id).where(File.path == "Plane1/d/1.BIN"))
        x = db.scalar(select(File.id).where(File.path == "Plane2/d/x.txt"))
        p1, p2 = (db.scalar(select(Vehicle.id).where(Vehicle.name == n)) for n in ("Plane1", "Plane2"))
        other_flight = db.get(File, db.scalar(select(File.id).where(File.path == "Plane1/e/1.BIN"))).flight_id
        before = {f.id: (f.path, f.vehicle_id, f.flight_id) for f in db.scalars(select(File))}
    cases = [
        (a, dict(vehicle=str(p1), folder="e", flight=""), "already exists"),            # name clash
        (a, dict(vehicle=str(p1), folder="../x", flight=""), "valid folder"),
        (a, dict(vehicle=str(p1), folder="d", flight="abc"), "must be a number"),
        (a, dict(vehicle=str(p1), folder="d", flight="0"), "positive number"),
        (x, dict(vehicle=str(p2), folder="d", flight=str(other_flight)), "belongs to Plane1"),
        (a, dict(vehicle="new", new_vehicle="Bad/Name", folder="d", flight=""), "invalid"),
        (a, dict(vehicle="new", new_vehicle="Plane1", folder="d", flight=""), "already exists"),
        (a, dict(vehicle="", folder="d", flight=""), "Choose a vehicle"),
    ]
    for fid, form, expect in cases:
        r = post_meta(admin, fid, **form)
        assert expect in r.text and "HX-Trigger" not in r.headers, (form, r.text[:300])
    with env.sf() as db:
        assert before == {f.id: (f.path, f.vehicle_id, f.flight_id) for f in db.scalars(select(File))}
        assert db.scalar(select(func.count()).select_from(Vehicle)) == 2   # no stray "Bad/Name" or duplicate vehicle


def test_file_panel_permissions_and_row_feed(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    with env.sf() as db:
        fid = db.scalar(select(File.id))
        vid = db.scalar(select(Vehicle.id))
    viewer = env.login(env.user("viewer"))
    page = viewer.get(f"/file-panel/{fid}").text
    assert "1.bin" in page.lower() and "/save" not in page and "CubeOrange" in page   # viewers can look, not edit
    assert post_meta(viewer, fid, vehicle=str(vid), folder="d", flight="").status_code == 403
    member = env.login(env.user("member"))
    assert member.post(f"/file-panel/{fid}/save", data={"vehicle": str(vid), "folder": "z", "flight": ""}).status_code == 403  # no CSRF
    anon = env.login(0)
    anon.cookies.clear()
    assert anon.get(f"/file-panel/{fid}", follow_redirects=False).status_code in (303, 401)
    assert member.get("/file-panel/99999").status_code == 404
    rows = member.get(f"/file-rows?ids={fid},junk,99999").json()
    assert [(r["id"], r["status"], r["vehicle"]) for r in rows] == [(fid, "processed", "Plane1")]
    # the Files page can open with a file already selected
    page = member.get(f"/files?file={fid}").text
    assert 'hx-post="/file-panel/%d/save"' % fid in page and 'data-id="%d"' % fid in page   # shown without waiting for JS
    assert 'name="csrf" value="csrf-token-for-tests"' in page and "Re-run" in page
    cfg = grid_config(page, "files-all")
    assert cfg["selectedId"] == fid and cfg["panel"]["url"] == "/file-panel/{id}"


# --- the file panel: processing in place, delete, keyboard-friendly rows ------------------------------------------------

def test_processing_section_is_always_shown_with_name_state_and_inplace_rerun(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        fid = db.scalar(select(File.id))
    page = admin.get(f"/file-panel/{fid}").text
    assert "<details" not in page and "<h4>Processing</h4>" in page          # not hidden any more
    assert page.index("bin_summary") < page.index("queued")                  # label first, then the state
    assert 'hx-trigger="load delay:2s"' in page                              # queued: the section refreshes itself
    assert "Re-run" not in page                                              # nothing to re-run until it has run
    r = admin.get(f"/file-panel/{fid}/jobs")
    assert "HX-Trigger" not in r.headers                                     # still queued: no events yet
    env.worker().drain(60)
    page = admin.get(f"/file-panel/{fid}").text
    assert 'hx-trigger="load delay:2s"' not in page and "Re-run" in page and "processed" in page
    r = admin.get(f"/file-panel/{fid}/jobs")
    import json as _json
    ev = _json.loads(r.headers["HX-Trigger"])
    assert ev["jobsFinished"] == {"id": fid} and ev["fileSaved"]["status"] == "processed"   # tells the page to refresh
    with env.sf() as db:
        jid = db.scalar(select(Job.id).where(Job.file_id == fid))
    r = admin.post(f"/file-panel/{fid}/rerun/{jid}", data={"csrf": admin.csrf}, follow_redirects=False)
    assert r.status_code == 200 and "queued" in r.text and 'id="jobs-%d"' % fid in r.text   # stays in place, no redirect
    assert "<html" not in r.text and _json.loads(r.headers["HX-Trigger"])["fileSaved"]["status"] == "processing"
    assert admin.post(f"/file-panel/{fid}/rerun/{jid + 99}", data={"csrf": admin.csrf}).status_code == 404
    viewer = env.login(env.user("viewer"))
    assert viewer.post(f"/file-panel/{fid}/rerun/{jid}", data={"csrf": viewer.csrf}).status_code == 403
    assert "Re-run" not in viewer.get(f"/file-panel/{fid}/jobs").text


def test_delete_button_in_the_file_panel_is_admin_only_and_removes_derived_files(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/p.jpg", (FIXTURES / "geotagged.jpg").read_bytes())
    env.worker().drain(60)
    with env.sf() as db:
        fid = db.scalar(select(File.id).where(File.path == "Plane1/d/p.jpg"))
        assert db.scalar(select(func.count()).select_from(File)) == 2        # the photo and its thumbnail
        key = db.get(File, fid).storage_key
    member, admin = env.login(env.user("member")), env.login(env.user("admin"))
    assert "/delete" not in member.get(f"/file-panel/{fid}").text
    assert member.post(f"/file-panel/{fid}/delete", data={"csrf": member.csrf}).status_code == 403
    assert "/delete" in admin.get(f"/file-panel/{fid}").text and "hx-confirm" in admin.get(f"/file-panel/{fid}").text
    assert admin.post(f"/file-panel/{fid}/delete", data={"csrf": "wrong"}).status_code == 403
    r = admin.post(f"/file-panel/{fid}/delete", data={"csrf": admin.csrf})
    import json as _json
    assert "Deleted p.jpg" in r.text and _json.loads(r.headers["HX-Trigger"])["fileDeleted"] == {"id": fid}
    with env.sf() as db:
        assert db.scalar(select(func.count()).select_from(File)) == 0   # the photo and its thumbnail
        assert db.scalar(select(func.count()).select_from(Job)) == 0    # and their processing records
    assert not env.app.state.storage.exists(key)
    assert admin.get(f"/file-panel/{fid}").status_code == 404


def test_grid_script_supports_arrow_keys_and_in_place_events():
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "grid.js").read_text()
    for needle in ("ArrowDown", "ArrowUp", "getRows(\"active\")", "setPageToRow", "fileDeleted", "jobsFinished", "fileSaved",
                   "input, select, textarea"):       # arrow keys never steal typing in a filter box or a menu
        assert needle in js, needle


def test_list_pages_open_with_the_first_row_selected_and_dashboard_has_files(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    page = admin.get("/flights").text
    fid = grid_rows(page, "flights-grid")[0]["id"]
    assert grid_config(page, "flights-grid")["selectedId"] == fid
    assert 'id="flight-panel"' in page and "Plane1" in page.split('id="flight-panel"')[1].split("<h3>Where")[0]
    assert admin.get(f"/flight-panel/{fid}").status_code == 200
    files = admin.get("/files").text
    assert grid_config(files, "files-all")["selectedId"] == grid_rows(files, "files-all")[0]["id"]
    assert "metaform" in files
    assert grid_rows(admin.get("/?period=all").text, "dash-files")


def test_file_panel_edits_vehicle_folder_and_flight_in_place_with_links(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    text = admin.get("/file-panel/1").text
    assert text.index("<dt>File Type</dt>") < text.index("<dt>Vehicle</dt>") < text.index("<dt>Folder</dt>") < text.index("<dt>Flight</dt>") < text.index("<dt>Type</dt>")
    assert 'class="badge">bin' not in text and "Open flight #" not in text
    assert 'href="/vehicles/1">Plane1' in text and 'href="/files/Plane1/d"' in text and 'href="/flights?flight=1">Flight #1' in text
    assert text.count('class="metaform edit"') == 3 and text.index("Delete</button>") < text.index("<dl")
    viewer = env.login(env.user("viewer", "v@x.org")).get("/file-panel/1").text
    assert "metaform" not in viewer and 'href="/vehicles/1"' in viewer


def test_a_file_can_be_given_a_flight_number_that_does_not_exist_yet(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.upload(h, "Plane1", "d/p.jpg", (FIXTURES / "geotagged.jpg").read_bytes())
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        photo = db.scalar(select(File).where(File.path == "Plane1/d/p.jpg"))
        fid, vid = photo.id, photo.vehicle_id
    assert "New flight #" in admin.get(f"/file-panel/{fid}").text
    r = admin.post(f"/file-panel/{fid}/save", data={"csrf": admin.csrf, "vehicle": str(vid), "folder": "d", "flight": "#42"})
    assert "Saved." in r.text and "Flight #42" in r.text
    with env.sf() as db:
        fl = db.get(Flight, 42)
        assert fl is not None and fl.vehicle_id == vid and db.get(File, fid).flight_id == 42
    r = admin.post(f"/file-panel/{fid}/save", data={"csrf": admin.csrf, "vehicle": str(vid), "folder": "d", "flight": "new"})
    assert "Saved." in r.text
    with env.sf() as db:
        nf = db.get(File, fid).flight_id
        assert nf is not None and nf > 42 and db.get(Flight, nf).vehicle_id == vid
    # the dashboard and vehicle pages open the Files page on that file
    assert grid_rows(admin.get("/?period=all").text, "dash-files")[0]["url"].startswith("/files?file=")
    cfg = grid_config(admin.get(f"/vehicles/{vid}").text, "vehicle-files")
    assert cfg["pageSize"] == 10 and cfg["filters"] is True


def test_dashboard_lists_files_that_still_need_a_flight(env):
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/notes.txt", b"hello")
    env.worker().drain(60)
    admin = env.login(env.user("admin"))
    page = admin.get("/").text
    assert "1 file needs a flight assigned" in page and "Nothing needs attention" not in page
    rows = grid_rows(admin.get("/files?flight=none").text, "files-all")
    assert [r["name"] for r in rows] == ["notes.txt"]
    with env.sf() as db:
        fid = db.scalar(select(File.id))
    admin.post(f"/file-panel/{fid}/save", data={"csrf": admin.csrf, "vehicle": "1", "folder": "d", "flight": "5"})
    assert "needs a flight" not in admin.get("/").text and "need a flight" not in admin.get("/").text


# --- review fixes -----------------------------------------------------------------------------------------------

def test_signed_file_links_are_bound_to_the_content(env):
    from app.services import links
    env.upload(env.token("Plane1"), "Plane1", "d/notes.txt", b"one")
    with env.sf() as db:
        f = db.scalar(select(File))
        url = links.file_url(env.settings, f, absolute=False)
        f.sha256 = "0" * 64  # as if the id were reused by a different file
        db.commit()
    anon = env.login(0)
    anon.cookies.clear()
    assert anon.get(url).status_code == 401


def test_a_member_cannot_move_files_between_vehicles_owned_by_others(env):
    owner, other = env.user("member", "o@x.org"), env.user("member", "m2@x.org")
    mine, theirs = env.vehicle("Mine", owner=other), env.vehicle("Theirs", owner=owner)
    env.upload(env.token("Theirs"), "Theirs", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    m = env.login(other)
    r = m.post("/file-panel/1/save", data={"csrf": m.csrf, "vehicle": str(mine), "folder": "d", "flight": "#1"})
    assert "belongs to someone else" in r.text
    with env.sf() as db:
        assert db.get(File, 1).vehicle_id == theirs


def test_deleting_removes_objects_only_after_the_commit(env):
    from app.services import files as filesvc
    env.upload(env.token("Plane1"), "Plane1", "d/notes.txt", b"one")
    with env.sf() as db:
        f = db.scalar(select(File))
        key = f.storage_key
        keys = filesvc.delete_file(db, env.app.state.storage, f)
        db.rollback()  # the transaction failed: the row is back, so the bytes must still be there
        assert keys == [key] and env.app.state.storage.exists(key)


# --- SupportProxy links -----------------------------------------------------------------------------

def _support_env(env, tmp_path, monkeypatch):
    import sys
    monkeypatch.setenv("FAKE_KEYDB", str(tmp_path / "keys.json"))
    fake = Path(__file__).parent / "fake_keydb.py"
    env.app.state.settings = env.app.state.settings.with_overrides(
        support_keydb_cmd=f"{sys.executable} {fake}", support_host="proxy.example.org")
    return tmp_path / "keys.json"


def test_support_link_created_shown_and_removed(env, tmp_path, monkeypatch):
    import json
    keys = _support_env(env, tmp_path, monkeypatch)
    h = any_token(env)
    env.upload(h, "Plane1", "a.txt", b"x")
    env.upload(h, "Plane2", "a.txt", b"x")
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        ids = [db.scalar(select(Vehicle.id).where(Vehicle.name == n)) for n in ("Plane1", "Plane2")]
    for vid in ids:  # confirming a vehicle makes its link
        admin.post(f"/vehicles/{vid}/confirm", data={"csrf": admin.csrf})
    entries = json.loads(keys.read_text())
    assert sorted(e["port1"] for e in entries.values()) == ["10101", "10102"]
    assert sorted(entries) == ["11101", "11102"] and entries["11101"]["video"] == ["40101"]
    assert entries["11102"]["video"] == ["40102"] and set(entries["11101"]["flags"]) == {"video", "bidi_sign"}
    page = admin.get(f"/vehicles/{ids[0]}").text
    phrase = entries["11101"]["pass"]
    assert "Proxy host" in page and "passphrase" in page and "Video 1 port" in page and "Video 2 port" not in page
    assert "https://proxy.example.org:8443/" in page and "Open support proxy" in page
    assert "proxy.example.org" in page and phrase in page and 'mavlink_port = 10101' in page
    member = env.login(env.user("member"))
    assert phrase not in member.get(f"/vehicles/{ids[0]}").text   # only administrators see the passphrase
    assert member.post(f"/vehicles/{ids[0]}/support/delete", data={"csrf": member.csrf}).status_code == 403
    admin.post(f"/vehicles/{ids[0]}/support/delete", data={"csrf": admin.csrf})
    assert list(json.loads(keys.read_text())) == ["11102"]
    admin.post(f"/vehicles/{ids[0]}/support", data={"csrf": admin.csrf})   # the button makes a new one: the freed ports
    assert sorted(json.loads(keys.read_text())) == ["11101", "11102"]


def test_live_table_shows_vehicles_online_in_the_last_minute(env, tmp_path, monkeypatch):
    import json
    from app.services import support
    keys = _support_env(env, tmp_path, monkeypatch)
    support._last_seen.clear()
    env.upload(any_token(env), "Plane1", "a.txt", b"x")
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        vid = db.scalar(select(Vehicle.id).where(Vehicle.name == "Plane1"))
    admin.post(f"/vehicles/{vid}/confirm", data={"csrf": admin.csrf})
    phrase = json.loads(keys.read_text())["11101"]["pass"]
    assert admin.get("/live-panel").text.strip() == ""            # never seen: no table
    keys.with_name(keys.name + ".online").write_text('["11101"]')
    page = admin.get("/live-panel").text
    assert "Plane1" in page and "Online" in page and phrase in page and "11101" in page and "Watch live" in page
    assert 'href="https://proxy.example.org:8443/video/"' in page and "Open in viewer" not in page   # no viewer installed
    assert phrase not in env.login(env.user("member")).get("/live-panel").text      # administrators only
    assert "openstreetmap.org" not in page                        # Plane1 has no flights, so no position yet
    keys.with_name(keys.name + ".online").write_text("[]")
    assert "Offline" in admin.get("/live-panel").text             # gone, but seen a moment ago
    support._last_seen[11101] -= 120
    assert admin.get("/live-panel").text.strip() == ""            # more than a minute: off the table
    assert 'hx-get="/live-panel"' in admin.get("/").text


def test_support_link_is_off_without_a_keydb_command(env):
    env.upload(any_token(env), "Plane1", "a.txt", b"x")
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        vid = db.scalar(select(Vehicle.id).where(Vehicle.name == "Plane1"))
    admin.post(f"/vehicles/{vid}/confirm", data={"csrf": admin.csrf})
    assert "Support link" not in admin.get(f"/vehicles/{vid}").text


def test_support_cert_problem_is_shown_to_administrators(env, tmp_path):
    import json
    from datetime import date
    from app.services import support
    status = tmp_path / "cert.json"
    s = env.app.state.settings.with_overrides(support_cert_status=str(status))
    assert support.cert_problem(env.app.state.settings) is None                          # off unless configured
    assert "not run" in support.cert_problem(s)                                           # no result yet
    ok = {"ok": True, "checked": "2026-12-19T04:00:00Z", "message": "already up to date", "expires": "2027-03-17"}
    status.write_text(json.dumps(ok))
    assert support.cert_problem(s, today=date(2026, 12, 19)) is None
    assert "expires in 10 days" in support.cert_problem(s, today=date(2027, 3, 7))
    status.write_text(json.dumps({**ok, "ok": False, "message": "Caddy has no certificate"}))
    msg = support.cert_problem(s, today=date(2026, 12, 19))
    assert "failed on 2026-12-19" in msg and "Caddy has no certificate" in msg and "supportproxy-cert-sync" in msg
    env.app.state.settings = s
    assert "Caddy has no certificate" in env.login(env.user("admin")).get("/").text
    assert "Caddy has no certificate" not in env.login(env.user("member")).get("/").text


def test_live_table_opens_the_viewer_on_the_video_port(env, tmp_path, monkeypatch):
    from app.services import support
    keys = _support_env(env, tmp_path, monkeypatch)
    support._last_seen.clear()
    env.app.state.settings = env.app.state.settings.with_overrides(viewer_dir=str(tmp_path))
    env.upload(any_token(env), "Plane1", "a.txt", b"x")
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        vid = db.scalar(select(Vehicle.id).where(Vehicle.name == "Plane1"))
    admin.post(f"/vehicles/{vid}/confirm", data={"csrf": admin.csrf})
    keys.with_name(keys.name + ".online").write_text('["11101"]')
    page = admin.get("/live-panel").text
    assert "/viewer/?live=wss://proxy.example.org:40101/" in page and "Open in viewer" in page


def test_files_page_date_filters_match_upload_or_flight_date(env):
    env.upload(any_token(env), "Plane1", "fresh.txt", b"x")
    admin = env.login(env.user("admin"))
    assert "fresh.txt" in admin.get("/files?period=day").text and 'class="btn primary" href="?period=day"' in admin.get("/files?period=day").text
    assert "fresh.txt" in admin.get("/files").text and "fresh.txt" in admin.get("/files/Plane1?period=week").text
    assert "fresh.txt" not in admin.get("/files?date_from=2099-01-01").text      # uploaded now: not in 2099
    assert "fresh.txt" not in admin.get("/files/Plane1?date_from=2099-01-01").text
    assert "fresh.txt" in admin.get("/files?date_from=2000-01-01&date_to=2099-01-01").text
    assert 'name="derived" value="1"' in admin.get("/files?derived=1").text         # the filter keeps the other choices


def test_a_flight_of_a_pending_vehicle_comes_along_when_a_real_vehicle_claims_it(env):
    env.upload(any_token(env), "Unknown-1", "d/1.BIN", (FIXTURES / "short.bin").read_bytes())
    env.worker().drain(60)
    h = env.token("Plane1")
    env.upload(h, "Plane1", "d/notes.txt", b"hello")
    admin = env.login(env.user("admin"))
    with env.sf() as db:
        log = db.scalar(select(File).where(File.path == "Unknown-1/d/1.BIN"))
        flight_id, pending = log.flight_id, log.vehicle_id
        assert db.get(Vehicle, pending).status == "pending" and flight_id
        notes = db.scalar(select(File.id).where(File.path == "Plane1/d/notes.txt"))
        plane1 = db.scalar(select(Vehicle.id).where(Vehicle.name == "Plane1"))
    r = post_meta(admin, notes, vehicle=str(plane1), folder="d", flight=str(flight_id))
    assert "Saved." in r.text, r.text[:300]
    with env.sf() as db:
        paths = {f.path for f in db.scalars(select(File))}
        assert "Plane1/d/1.BIN" in paths and not any(p.startswith("Unknown-1/") for p in paths)
        assert db.get(Flight, flight_id).vehicle_id == plane1
        assert db.get(Vehicle, pending) is None                      # nothing left to confirm
        assert {f.flight_id for f in db.scalars(select(File)) if f.path.endswith(("1.BIN", "notes.txt"))} == {flight_id}


def test_moving_a_pending_split_log_links_its_autopilot_to_the_new_vehicle(env):
    env.upload(any_token(env), "Unknown-1", "d/m.tlog", (FIXTURES / "two_flights.tlog").read_bytes())
    uid = env.user("admin")
    target = env.vehicle("Plane9", owner=uid)
    env.worker().drain(60)
    admin = env.login(uid)
    with env.sf() as db:
        tl = db.scalar(select(File).where(File.path == "Unknown-1/d/m.tlog"))
        fid = tl.id
    r = admin.post(f"/file-panel/{fid}/save", data={"csrf": admin.csrf, "vehicle": str(target), "folder": "d", "flight": ""})
    assert "Saved." in r.text
    with env.sf() as db:
        assert [a.cpu_id for a in db.get(Vehicle, target).autopilots] == [CPU]
