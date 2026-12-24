"""Worker process: runs queued jobs, expires uploads, applies retention."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import select, update

from app.config import Settings
from app.models import File, Job, utcnow
from app.processors import runner
from app.processors.registry import Registry
from app.services import files as filesvc
from app.services import uploads as up

log = logging.getLogger("apcloud.worker")


class Worker:
    def __init__(self, session_factory, storage, settings: Settings, registry: Registry):
        self.sf, self.storage, self.settings, self.registry = session_factory, storage, settings, registry
        self.pools = {"light": ThreadPoolExecutor(max(1, settings.light_concurrency)),
                      "heavy": ThreadPoolExecutor(1)}
        self.inflight: set[int] = set()
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self._last_housekeeping = 0.0

    def _done(self, job_id: int, fut) -> None:
        with self.lock:
            self.inflight.discard(job_id)
        if fut.exception():
            log.error("job %s crashed: %r", job_id, fut.exception())

    def tick(self) -> int:
        """Scan for work once. Returns the number of jobs submitted."""
        self.registry.scan()
        with self.sf() as db:
            runner.mark_stale(db, self.registry)
            queued = db.execute(select(Job.id, Job.job_class).where(Job.state == "queued")
                                .order_by(Job.id)).all()
        n = 0
        for job_id, cls in queued:
            if cls == "heavy" and not self.settings.heavy_enabled:
                continue
            with self.lock:
                if job_id in self.inflight:
                    continue
                self.inflight.add(job_id)
            fut = self.pools[cls].submit(runner.run_job, self.sf, self.storage, self.settings, self.registry, job_id)
            fut.add_done_callback(lambda f, j=job_id: self._done(j, f))
            n += 1
        return n

    def housekeeping(self) -> None:
        up.cleanup_expired(self.sf, self.settings)
        enforce_retention(self.sf, self.storage, self.settings)

    def recover(self) -> None:
        """Jobs left 'running' by a crashed worker go back to the queue."""
        with self.sf() as db:
            db.execute(update(Job).where(Job.state == "running").values(state="queued"))
            db.commit()

    def run_forever(self) -> None:
        self.recover()
        log.info("worker started: %d processors, light=%d heavy=%s", len(self.registry.processors),
                 self.settings.light_concurrency, self.settings.heavy_enabled)
        while not self.stop.is_set():
            try:
                self.tick()
                if time.monotonic() - self._last_housekeeping > 3600:
                    self._last_housekeeping = time.monotonic()
                    self.housekeeping()
            except Exception:
                log.exception("worker loop error")
            self.stop.wait(self.settings.worker_poll_seconds)

    def drain(self, timeout: float = 60) -> None:
        """Test helper: process until no queued/running jobs remain."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.tick()
            with self.sf() as db:
                busy = db.scalar(select(Job.id).where(Job.state.in_(("queued", "running"))).limit(1))
            with self.lock:
                busy = busy or self.inflight
            if not busy:
                return
            time.sleep(0.05)
        raise TimeoutError("jobs did not finish")


def enforce_retention(sf, storage, settings: Settings) -> int:
    n = 0
    now = utcnow()
    doomed: list[str] = []
    with sf() as db:
        for kind in ("video", "bin", "tlog", "photo", "artifact"):
            days = settings.retention_days(kind)
            if days <= 0:
                continue
            old = db.scalars(select(File).where(File.kind == kind, File.created_at < now - timedelta(days=days))).all()
            for f in old:
                if db.get(File, f.id) is not None:
                    doomed += filesvc.delete_file(db, storage, f)
                    n += 1
            db.commit()
            filesvc.purge(storage, doomed)
            doomed = []
    return n
