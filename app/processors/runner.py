"""Run one processor job: sandboxed subprocess, then ingest outputs and result.json."""
from __future__ import annotations

import json
import logging
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import File, Flight, Job, Vehicle, utcnow
from app.processors.registry import Processor, Registry
from app.services import files as filesvc
from app.services import vehicles as vehiclesvc
from app.storage import Storage

logger = logging.getLogger(__name__)

LOG_LIMIT = 200_000


def mark_stale(db: Session, registry: Registry) -> int:
    """Jobs whose processor script changed (or vanished/was disabled) become stale."""
    n = 0
    for name in {j for j in db.scalars(select(Job.processor).distinct())}:
        proc = registry.processors.get(name)
        q = update(Job).where(Job.processor == name, Job.state.in_(("done", "failed", "queued")))
        if proc is not None:
            q = q.where(Job.processor_hash != proc.hash)
        n += db.execute(q.values(state="stale")).rowcount
    db.commit()
    return n


def rerun(db: Session, job: Job, registry: Registry) -> Job | None:
    """Queue ``job`` again, using the processor's current version."""
    proc = registry.processors.get(job.processor)
    if proc is None:
        return None
    clash = db.scalar(select(Job).where(
        Job.vehicle_id == job.vehicle_id, Job.input_sha256 == job.input_sha256,
        Job.processor == proc.name, Job.processor_hash == proc.hash, Job.id != job.id))
    target = clash or job
    if target.state == "running":  # already executing: queueing it again would run it twice
        return target
    target.processor_hash, target.job_class = proc.hash, proc.job_class
    target.state, target.log, target.exit_code = "queued", "", None
    target.started_at = target.finished_at = None
    if clash is not job and clash is not None:
        job.state = "stale"
    db.commit()
    return target


def claim(db: Session, job_id: int) -> bool:
    r = db.execute(update(Job).where(Job.id == job_id, Job.state == "queued")
                   .values(state="running", started_at=utcnow()))
    db.commit()
    return r.rowcount == 1


def _limits(timeout: int, mem_mb: int):
    def apply():
        os.setsid()
        resource.setrlimit(resource.RLIMIT_CPU, (timeout + 5, timeout + 10))
        if mem_mb > 0:
            resource.setrlimit(resource.RLIMIT_AS, (mem_mb << 20, mem_mb << 20))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (200 << 30, 200 << 30))
    return apply


_unshare_ok: bool | None = None


def _can_unshare_net() -> bool:
    global _unshare_ok
    if _unshare_ok is None:
        exe = shutil.which("unshare")
        try:
            _unshare_ok = bool(exe) and subprocess.run(
                [exe, "-rn", "true"], capture_output=True, timeout=10).returncode == 0
        except Exception:
            _unshare_ok = False
    return _unshare_ok


def build_command(proc: Processor, input_path: Path, meta_path: Path, out_dir: Path) -> list[str]:
    script = str(proc.path.resolve())  # the script runs with its own working directory
    cmd = [sys.executable, script] if proc.path.suffix == ".py" else [script]
    cmd += [str(input_path), str(meta_path), str(out_dir)]
    if not proc.network and _can_unshare_net():
        cmd = [shutil.which("unshare"), "-rn", *cmd]
    return cmd


def _clean_env(work: Path) -> dict:
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "PYTHONPATH") if k in os.environ}
    keep.update(HOME=str(work), TMPDIR=str(work), PYTHONDONTWRITEBYTECODE="1")
    return keep


def execute(proc: Processor, input_path: Path, metadata: dict, work: Path, settings: Settings):
    """Run the script. Returns (exit_code, log_text, out_dir). exit_code -9 means timeout."""
    work, input_path = work.resolve(), input_path.resolve()  # the script runs inside ``work``: paths must not be relative
    out_dir = work / "out"
    out_dir.mkdir()
    meta_path = work / "metadata.json"
    meta_path.write_text(json.dumps(metadata, default=str))
    cmd = build_command(proc, input_path, meta_path, out_dir)
    try:
        p = subprocess.Popen(cmd, cwd=work, env=_clean_env(work), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, preexec_fn=_limits(proc.timeout, settings.processor_memory_mb))
    except OSError as e:
        return 127, f"cannot start processor: {e}", out_dir
    try:
        out, _ = p.communicate(timeout=proc.timeout)
        code = p.returncode
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        out, _ = p.communicate()
        out = (out or b"") + f"\n[killed: timeout after {proc.timeout}s]".encode()
        code = -9
    text = (out or b"").decode("utf-8", "replace")
    return code, text[-LOG_LIMIT:], out_dir


merge_summary = filesvc.merge_summary


def apply_result(db: Session, settings: Settings, vehicle: Vehicle, file: File, result: dict) -> dict[str, int | None]:
    """Apply result.json. Returns {output_filename: flight_id} for outputs to attach."""
    if isinstance(result.get("file_metadata"), dict):
        file.meta = {**file.meta, **result["file_metadata"]}
        # a log names its autopilot even when it holds no flight (e.g. a bench log without a GPS fix)
        vehiclesvc.learn_from_summary(db, vehicle, file.meta, filesvc.parse_utc(file.meta.get("start_utc")),
                                      filesvc.parse_utc(file.meta.get("end_utc")))
    output_flights: dict[str, int | None] = {}
    margin = settings.flight_match_margin_s
    made: list[Flight] = []
    for fd in result.get("flights") or []:
        start, end = filesvc.parse_utc(fd.get("start_utc")), filesvc.parse_utc(fd.get("end_utc"))
        flight = None
        if start is None and file.flight_id:
            flight = db.get(Flight, file.flight_id)
        elif start is not None:
            flight = filesvc.find_overlapping_flight(db, vehicle.id, start, end)
        if flight is not None:  # logs of two different autopilots are never one flight
            have, new = (flight.summary or {}).get("autopilot"), (fd.get("summary") or {}).get("autopilot")
            if isinstance(have, dict) and isinstance(new, dict) and have.get("cpu_id") and new.get("cpu_id") \
                    and have["cpu_id"] != new["cpu_id"]:
                flight = None
        if flight is None:
            flight = Flight(vehicle_id=vehicle.id, start_utc=start, end_utc=end, summary={})
            db.add(flight)
        else:
            if start and (flight.start_utc is None or start < flight.start_utc):
                flight.start_utc = start
            if end and (flight.end_utc is None or end > flight.end_utc):
                flight.end_utc = end
        flight.summary = merge_summary(flight.summary or {}, fd.get("summary") or {})
        if fd.get("track"):
            flight.track = fd["track"]
        db.flush()
        vehiclesvc.learn_from_flight(db, vehicle, flight)
        if fd.get("attach_input", True) and file.flight_id != flight.id and flight.start_utc is not None:
            old = db.get(Flight, file.flight_id) if file.flight_id else None
            if old is None or old.start_utc is None:  # an undated flight made before the time was known
                file.flight_id = flight.id
                if old is not None:  # its other files (thumbnails ...) belong to the dated flight too
                    for other in db.scalars(select(File).where(File.flight_id == old.id)):
                        other.flight_id = flight.id
                    db.flush()
                    db.expire(old)
                    db.delete(old)
                db.flush()
        elif fd.get("attach_input", True) and file.flight_id is None:
            file.flight_id = flight.id
        for out_name in fd.get("outputs") or []:
            output_flights[out_name] = flight.id
        made.append(flight)
    for flight in made:  # after all the flights of this log exist, so each photo goes to its best one
        filesvc.attach_unattached(db, flight, margin)
    att = result.get("attach_to_flight")
    if isinstance(att, dict) and file.flight_id is None:
        fl = filesvc.find_overlapping_flight(db, vehicle.id, att.get("start_utc"), att.get("end_utc"), margin)
        if fl:
            filesvc.auto_place(db, file, fl.id)
    return output_flights


def run_job(session_factory: sessionmaker, storage: Storage, settings: Settings, registry: Registry,
            job_id: int) -> None:
    """Claim and run a job to completion. Safe to call from several worker threads."""
    with session_factory() as db:
        if not claim(db, job_id):
            return
        job = db.get(Job, job_id)
        proc = registry.processors.get(job.processor)
        file = db.get(File, job.file_id)
        if proc is None or file is None or proc.hash != job.processor_hash:
            job.state, job.log, job.finished_at = "stale", "processor changed or disabled before start", utcnow()
            db.commit()
            return
        vehicle = db.get(Vehicle, file.vehicle_id)
        flight = db.get(Flight, file.flight_id) if file.flight_id else None
        metadata = {
            "file": {"id": file.id, "path": file.path, "kind": file.kind, "size": file.size,
                     "sha256": file.sha256, "created_at": file.created_at.isoformat(),
                     "metadata": file.meta, "uploader": file.uploader},
            "vehicle": {"id": vehicle.id, "name": vehicle.name, "type": vehicle.vehicle_type},
            "flight": None if flight is None else {
                "id": flight.id, "start_utc": flight.start_utc.isoformat() if flight.start_utc else None,
                "end_utc": flight.end_utc.isoformat() if flight.end_utc else None, "summary": flight.summary},
            "uploader_metadata": file.meta,
        }
        input_depth = file.chain_depth
        in_sha, file_sha = job.input_sha256, file.sha256
        gone = False
        try:
            with storage.local_copy(file.storage_key) as input_path, \
                    tempfile.TemporaryDirectory(prefix="job-", dir=_tmp_root(settings)) as work:
                work = Path(work)
                # Script sees a file with the real name so extension-based logic works.
                named = work / "input" / file.name
                named.parent.mkdir()
                try:
                    os.link(input_path, named)
                except OSError:
                    shutil.copyfile(input_path, named)
                code, log, out_dir = execute(proc, named, metadata, work, settings)
                mine = True
                try:  # the file may have been moved to another vehicle, replaced or deleted while the script ran
                    db.refresh(file)
                    db.refresh(job)
                    # SQLite reuses ids after a delete: this must still be the job and file we ran
                    mine = job.input_sha256 == in_sha and job.state == "running"
                    gone = not mine or file.sha256 != file_sha
                except InvalidRequestError:
                    mine, gone = False, True
                if not mine:
                    job = None  # a deleted or replaced job is not ours to touch
                elif gone:
                    job.state, job.log = "stale", log + "\n[the file changed while this ran]"
                elif code == 0:
                    job.exit_code, job.log = code, log
                    vehicle = db.get(Vehicle, file.vehicle_id)
                    _ingest_outputs(db, storage, settings, registry, job, proc, vehicle, file, out_dir, input_depth)
                    job.state = "done"
                else:
                    job.exit_code, job.log, job.state = code, log, "failed"
        except Exception as e:  # never leave a job 'running'
            db.rollback()
            job = db.get(Job, job_id)
            if job is not None and job.input_sha256 == in_sha:
                job.state, job.log = "failed", (job.log or "") + f"\n[worker error: {e!r}]"
            else:
                job, gone = None, True
        if job is not None:
            job.finished_at = utcnow()
        db.commit()
        try:  # a pending vehicle whose autopilot we already know is really that vehicle
            if not gone and vehiclesvc.adopt_if_known(db, file.vehicle_id, storage):
                db.commit()
        except Exception:
            db.rollback()
            logger.exception("could not merge pending vehicle %s", file.vehicle_id)


def _tmp_root(settings: Settings) -> str:
    d = settings.data_dir / ".tmp"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def _ingest_outputs(db, storage, settings, registry, job, proc, vehicle, file, out_dir: Path, input_depth: int) -> None:
    result: dict = {}
    rj = out_dir / "result.json"
    if rj.is_file():
        try:
            result = json.loads(rj.read_text())
        except ValueError as e:
            job.log += f"\n[result.json invalid: {e}]"
    output_flights = apply_result(db, settings, vehicle, file, result)
    stem_dir = file.path.rsplit("/", 1)[0] + "/.derived/" + file.name
    for p in sorted(out_dir.rglob("*")):
        if p.is_symlink() or not p.is_file() or p == rj:
            continue
        rel = p.relative_to(out_dir).as_posix()
        size = p.stat().st_size
        sha = filesvc.sha256_file(p)
        meta = dict((result.get("output_metadata") or {}).get(rel, {}))
        flight_id = output_flights.get(rel, file.flight_id)
        if rel in output_flights:
            meta["own_flight"] = True  # given its own flight: it does not follow the input's later moves
        filesvc.ingest_path(
            db, storage, settings, registry, vehicle=vehicle, path=f"{stem_dir}/{rel}", src=p, size=size,
            sha256=sha, uploader=f"processor:{proc.name}", metadata=meta, parent_ids=[file.id],
            processor_name=proc.name, processor_hash=proc.hash, chain_depth=input_depth + 1,
            flight_id=flight_id, kind=meta.pop("kind", "artifact"), replace=True, move=True)
    db.flush()
