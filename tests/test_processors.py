import json
import stat
import textwrap
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import File, Flight, Job
from app.processors import runner
from app.processors.registry import Registry, parse_header
from app.services import files as filesvc
from tests.conftest import FIXTURES, Env, sha

SHIPPED = Path(__file__).parent.parent / "processors"


def write_proc(d: Path, name: str, body: str, header: str = "# match: *.txt\n") -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text("#!/usr/bin/env python3\n" + header + textwrap.dedent(body))
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


def test_header_parsing_and_matching(tmp_path):
    shipped = tmp_path / "shipped"
    write_proc(shipped, "p.py", "pass\n", "# match: *.bin *.TLOG\n# produces: thing\n# class: heavy\n# timeout: 33\n# network: yes\n")
    reg = Registry(shipped, tmp_path / "user")
    p = reg.processors["p"]
    assert (p.produces, p.job_class, p.timeout, p.network) == ("thing", "heavy", 33, True)
    assert p.matches("Flight.BIN") and p.matches("x.tlog") and not p.matches("x.mp4")
    assert parse_header("#!/bin/sh\n# match: *.a\nnot a header\n") == {"match": "*.a"}
    assert [x.name for x in reg.matching("a.bin")] == ["p"] and reg.matching("a.jpg") == []


def test_user_processor_overrides_and_empty_file_disables(tmp_path):
    shipped, user = tmp_path / "s", tmp_path / "u"
    write_proc(shipped, "a.py", "print(1)\n", "# match: *.bin\n")
    write_proc(shipped, "b.py", "print(1)\n", "# match: *.bin\n")
    write_proc(user, "a.py", "print(2)\n", "# match: *.tlog\n")
    (user / "b.py").write_text("")
    reg = Registry(shipped, user)
    assert reg.processors["a"].source == "user" and reg.processors["a"].match == ("*.tlog",)
    assert "b" not in reg.processors and "b" in reg.disabled


def test_shipped_processors_are_discovered():
    reg = Registry(SHIPPED, "/nonexistent")
    assert set(reg.processors) == {"bin_summary", "tlog_split", "photo_thumbnail", "video_telemetry"}
    assert "_lib" not in reg.processors


def make_env(tmp_path, body: str, header="# match: *.txt\n", name="p.py", **overrides):
    shipped = tmp_path / "shipped"
    write_proc(shipped, name, body, header)
    e = Env(tmp_path, shipped_processors_dir=str(shipped), **overrides)
    return e


def jobs(e):
    with e.sf() as db:
        return db.scalars(select(Job).order_by(Job.id)).all()


def test_runner_success_and_failure_logs(tmp_path):
    e = make_env(tmp_path, """
        import sys, shutil
        inp, meta, out = sys.argv[1:]
        print("hello", inp.rsplit("/", 1)[-1], json_ok := True)
        import json
        m = json.load(open(meta))
        assert m["vehicle"]["name"] == "Plane1" and m["file"]["path"].endswith(".txt")
        open(out + "/copy.dat", "wb").write(open(inp, "rb").read())
        if open(inp).read() == "boom":
            print("exploding", file=sys.stderr); sys.exit(3)
    """)
    h = e.token()
    e.upload(h, "Plane1", "note.txt", b"ok")
    e.upload(h, "Plane1", "bad.txt", b"boom")
    e.worker().drain()
    by = {j.file_id: j for j in jobs(e)}
    states = sorted((j.state, j.exit_code) for j in by.values())
    assert states == [("done", 0), ("failed", 3)]
    failed = next(j for j in jobs(e) if j.state == "failed")
    assert "exploding" in failed.log
    with e.sf() as db:
        derived = db.scalars(select(File).where(File.processor_name == "p")).all()
        assert [d.path for d in derived] == ["Plane1/.derived/note.txt/copy.dat"]
        d = derived[0]
        assert d.parent_ids and d.processor_hash and d.uploader == "processor:p" and d.chain_depth == 1
        assert d.sha256 == sha(b"ok")


def test_timeout_is_enforced(tmp_path):
    e = make_env(tmp_path, "import time\ntime.sleep(60)\n", "# match: *.txt\n# timeout: 1\n")
    e.upload(e.token(), "Plane1", "a.txt", b"x")
    e.worker().drain(30)
    j = jobs(e)[0]
    assert j.state == "failed" and j.exit_code == -9 and "timeout" in j.log


def test_no_repeated_work_and_stale_on_hash_change(tmp_path):
    e = make_env(tmp_path, "print('v1')\n")
    h = e.token()
    e.upload(h, "Plane1", "a.txt", b"same")
    e.worker().drain()
    assert [j.state for j in jobs(e)] == ["done"]
    # same content under another name, same vehicle: identical (sha, processor hash) -> no second job
    e.upload(h, "Plane1", "copy.txt", b"same")
    e.worker().drain()
    assert len(jobs(e)) == 1
    # change the script: the old job becomes stale, and a rerun uses the new version
    p = tmp_path / "shipped" / "p.py"
    p.write_text(p.read_text().replace("v1", "v2"))
    e.app.state.registry.scan()
    with e.sf() as db:
        assert runner.mark_stale(db, e.app.state.registry) == 1
        job = db.scalar(select(Job))
        assert job.state == "stale"
        runner.rerun(db, job, e.app.state.registry)
        assert job.state == "queued" and job.processor_hash == e.app.state.registry.processors["p"].hash
    e.worker().drain()
    j = jobs(e)[0]
    assert j.state == "done" and "v2" in j.log


def test_processor_never_runs_on_its_own_outputs_and_chain_depth_limit(tmp_path):
    # emits another .txt: would loop forever without the guards
    e = make_env(tmp_path, """
        import sys
        inp, meta, out = sys.argv[1:]
        open(out + "/more.txt", "w").write(open(inp).read() + "+")
    """)
    e.upload(e.token(), "Plane1", "a.txt", b"x")
    e.worker().drain()
    with e.sf() as db:
        assert len(db.scalars(select(File)).all()) == 2
        assert len(db.scalars(select(Job)).all()) == 1

    # two different processors that feed each other: bounded by max_chain_depth
    tmp2 = tmp_path / "t2"
    shipped = tmp2 / "shipped"
    body = 'import sys\nopen(sys.argv[3] + "/%s", "w").write(open(sys.argv[1]).read() + "!")\n'
    write_proc(shipped, "ping.py", body % "x.pong", "# match: *.ping\n")
    write_proc(shipped, "pong.py", body % "x.ping", "# match: *.pong\n")
    e2 = Env(tmp2, shipped_processors_dir=str(shipped), max_chain_depth=3)
    e2.upload(e2.token(), "Plane1", "start.ping", b"s")
    e2.worker().drain()
    with e2.sf() as db:
        depths = sorted(f.chain_depth for f in db.scalars(select(File)))
        assert depths == [0, 1, 2, 3, 4] or depths == [0, 1, 2, 3]
        assert max(depths) <= 4


def test_heavy_jobs_only_run_when_enabled(tmp_path):
    hdr = "# match: *.txt\n# class: heavy\n"
    e = make_env(tmp_path, "print('heavy')\n", hdr)
    e.upload(e.token(), "Plane1", "a.txt", b"x")
    w = e.worker()
    assert w.tick() == 0 and jobs(e)[0].state == "queued"
    e2 = make_env(tmp_path / "x", "print('heavy')\n", hdr, heavy_enabled=True)
    e2.upload(e2.token(), "Plane1", "a.txt", b"x")
    e2.worker().drain()
    assert jobs(e2)[0].state == "done"


def test_user_scripts_dir_is_not_writable_by_uploads(env):
    """Upload tokens can only add files to vehicle folders, never to /data/processors."""
    h = env.token()
    assert env.start_upload(h, "../processors", "x.py").status_code == 400
    assert env.start_upload(h, "processors", "x.py").status_code == 403


# --- the shipped processors, end to end ---------------------------------------

@pytest.fixture
def real(tmp_path):
    return Env(tmp_path)  # default shipped dir


def test_full_pipeline_with_shipped_processors(real):
    e = real
    h = e.token()
    e.upload(h, "Plane1", "2026-06-01/00000001.BIN", (FIXTURES / "short.bin").read_bytes())
    e.upload(h, "Plane1", "2026-06-01/cam.tlog", (FIXTURES / "two_flights.tlog").read_bytes())
    e.upload(h, "Plane1", "2026-06-01/clip.mp4", (FIXTURES / "tiny.mp4").read_bytes())
    e.upload(h, "Plane1", "2026-06-01/IMG_0001.jpg", (FIXTURES / "geotagged.jpg").read_bytes())
    e.worker().drain(120)
    with e.sf() as db:
        bad = [(j.processor, j.log) for j in db.scalars(select(Job)) if j.state != "done"]
        assert not bad, bad
        flights = db.scalars(select(Flight).order_by(Flight.start_utc)).all()
        # bin flight (03:00:01-03:01:00) merged with tlog flight 1 (03:00:10-03:00:50); tlog flight 2 is separate
        assert len(flights) == 2
        f1, f2 = flights
        assert f1.summary["firmware_version"] == "4.5.1" and f1.summary["vehicle_type"] == "plane"
        assert f1.summary["sysid"] == 7 and 55 < f1.summary["duration_s"] < 62 and f1.summary["distance_m"] > 500
        assert f1.track["geometry"]["type"] == "LineString" and f1.summary["bbox"]
        assert f1.start_utc.isoformat().startswith("2026-06-01T03:00:01")
        assert f2.start_utc.isoformat().startswith("2026-06-01T03:10:00")
        by_path = {f.path: f for f in db.scalars(select(File))}
        assert by_path["Plane1/2026-06-01/00000001.BIN"].flight_id == f1.id
        assert by_path["Plane1/2026-06-01/clip.mp4"].flight_id == f1.id  # video at 03:00:20
        assert by_path["Plane1/2026-06-01/IMG_0001.jpg"].flight_id == f1.id  # photo at 03:00:30 (GPS UTC time)
        assert by_path["Plane1/2026-06-01/IMG_0001.jpg"].meta["lat"] < -35
        assert by_path["Plane1/2026-06-01/clip.mp4"].meta["width"] == 160
        # the multi-flight tlog is split: per-flight tlogs are attached to their own flights
        assert by_path["Plane1/2026-06-01/cam.tlog"].flight_id is None
        assert by_path["Plane1/2026-06-01/.derived/cam.tlog/flight-1.tlog"].flight_id == f1.id
        assert by_path["Plane1/2026-06-01/.derived/cam.tlog/flight-2.tlog"].flight_id == f2.id
        thumbs = [f for f in by_path.values() if f.meta.get("role") == "thumbnail"]
        assert len(thumbs) == 2 and all(t.kind == "artifact" and t.parent_ids for t in thumbs)
        # a thumbnail is never re-processed, and derived tlogs do not run tlog_split again
        derived_tlog = by_path["Plane1/2026-06-01/.derived/cam.tlog/flight-1.tlog"]
        assert derived_tlog.kind == "tlog"
        assert not db.scalars(select(Job).where(Job.file_id == derived_tlog.id, Job.processor == "tlog_split")).all()
        assert not db.scalars(select(Job).where(Job.file_id.in_([t.id for t in thumbs]))).all()


def test_video_uploaded_before_log_is_attached_when_flight_appears(real):
    e = real
    h = e.token()
    e.upload(h, "Plane1", "clip.mp4", (FIXTURES / "tiny.mp4").read_bytes())
    e.worker().drain(60)
    with e.sf() as db:
        assert db.scalar(select(File).where(File.kind == "video")).flight_id is None
    e.upload(h, "Plane1", "x.BIN", (FIXTURES / "short.bin").read_bytes())
    e.worker().drain(60)
    with e.sf() as db:
        assert db.scalar(select(File).where(File.kind == "video")).flight_id is not None


def test_cli_processors_and_rerun(real, capsys, monkeypatch):
    from app import cli
    monkeypatch.setenv("APCLOUD_DATA_DIR", str(real.settings.data_dir.parent / "cli-data"))
    monkeypatch.setenv("APCLOUD_SECRET_KEY", "x")
    assert cli.main(["processors"]) == 0
    assert "bin_summary" in capsys.readouterr().out
    assert cli.main(["rerun", "--all"]) == 0 and "0 job(s)" in capsys.readouterr().out


def test_video_telemetry_reads_embedded_json(tmp_path, monkeypatch):
    import json
    import sys
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent.parent / "processors"))
    sys.modules.pop("video_telemetry", None)
    src = (Path(__file__).resolve().parent.parent / "processors" / "video_telemetry.py").read_text()
    ns: dict = {"__name__": "vt"}
    exec(compile(src.replace("\nmain()\n", "\n"), "video_telemetry.py", "exec"), ns)
    recs = b"".join(b"xx\x00" + json.dumps({"schema": "apcg.telemetry.v1", "utc_us": 1790000000_000000 + i * 500_000,
                                          "position": {"lat_e7": 360000000 + i, "lon_e7": 1380000000, "alt_amsl_m": 5.0}}, separators=(",", ":")).encode() + b"\n"
                    for i in range(6))
    f = tmp_path / "v.mp4"
    f.write_bytes(recs)
    first, last, pts, source = ns["telemetry_flight"](str(f))
    assert source == "apcg-json" and (last - first).total_seconds() == 2.5
    assert len(pts) == 3 and pts[0][:2] == (138.0, 36.0)  # about one point per second
