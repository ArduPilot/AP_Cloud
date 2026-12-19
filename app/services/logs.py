"""The logs an administrator can read on the Logs page: files the web server and the worker write themselves, and
what the database holds (processing jobs, the certificate check). Nothing here reads anything the service could not
already read, and a request only ever picks one of the rows in SOURCES."""
from __future__ import annotations

import json
import logging
import logging.handlers
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Job

MAX_BYTES = 256 * 1024
MAX_LINES = 500
# id -> description shown in the drop-down
SOURCES = {"web": "Web server", "worker": "Worker (processing)", "jobs": "Processing jobs", "cert": "Support proxy certificate check"}


def log_dir(settings: Settings) -> Path:
    return Path(settings.log_dir) if settings.log_dir else settings.data_dir / "logs"


_SECRET = re.compile(r"(sig=)[0-9a-f]+|(/setup/)[A-Za-z0-9_-]{16,}")


def _hide_secrets(record: logging.LogRecord) -> bool:
    """The log file is shown to administrators and rotated around: keep link signatures and the setup link out of it."""
    record.msg = _SECRET.sub(lambda m: (m.group(1) or m.group(2)) + "…", record.getMessage())
    record.args = ()
    return True


def setup(settings: Settings, name: str) -> None:
    """Also write this process's log to <log_dir>/<name>.log (1 MiB, 3 old copies kept)."""
    path = log_dir(settings) / f"{name}.log"
    root = logging.getLogger()
    if any(getattr(h, "baseFilename", None) == str(path.resolve()) for h in root.handlers):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
    except OSError:
        return  # a log we cannot write must not stop the service
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    h.addFilter(_hide_secrets)
    root.addHandler(h)
    root.setLevel(min(root.level or logging.INFO, logging.INFO))
    logging.getLogger("uvicorn.access").addHandler(h)  # uvicorn does not pass its request lines up to the root


def _tail_file(path: Path) -> str:
    lines: list[str] = []
    for p in (path, path.with_name(path.name + ".1")):  # the current file, then the one before it if more is wanted
        try:
            with open(p, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - MAX_BYTES))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        lines = text.splitlines()[-MAX_LINES:] + lines
        if len(lines) >= MAX_LINES:
            break
    return "\n".join(lines[-MAX_LINES:])


def read(db: Session, settings: Settings, source: str) -> str:
    """The text of one log source: its newest lines, or a sentence saying there is nothing yet."""
    if source in ("web", "worker"):
        return _tail_file(log_dir(settings) / f"{source}.log") or f"Nothing logged yet in {log_dir(settings) / (source + '.log')}."
    if source == "jobs":
        out = []
        for j in db.scalars(select(Job).order_by(Job.id.desc()).limit(100)):
            when = j.finished_at or j.started_at or j.created_at
            out.append(f"{when:%Y-%m-%d %H:%M:%S} job {j.id} {j.processor} file {j.file_id}: {j.state}"
                       + (f" (exit {j.exit_code})" if j.exit_code not in (None, 0) else ""))
            if j.state == "failed" and j.log:
                out += ["    " + line for line in j.log.strip().splitlines()[-12:]]
        return "\n".join(out) or "No jobs yet."
    if source == "cert":
        if not settings.support_cert_status:
            return "The certificate check is not set up (APCLOUD_SUPPORT_CERT_STATUS)."
        try:
            st = json.loads(Path(settings.support_cert_status).read_text())
        except (OSError, ValueError):
            return "The certificate check has not run yet or its result cannot be read."
        return "\n".join(f"{k}: {v}" for k, v in st.items()) + "\nFull details on the server: journalctl -u supportproxy-cert-sync"
    return ""


def pick(source: str) -> str:
    return source if source in SOURCES else next(iter(SOURCES))
