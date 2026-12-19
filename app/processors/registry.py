"""Discovery of processor scripts and their header declarations."""
from __future__ import annotations

import fnmatch
import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Processor:
    name: str
    path: Path
    hash: str
    match: tuple[str, ...]
    produces: str
    job_class: str  # light | heavy
    timeout: int
    network: bool
    source: str  # "shipped" | "user"

    def matches(self, filename: str) -> bool:
        low = filename.lower()
        return any(fnmatch.fnmatch(low, pat.lower()) for pat in self.match)


def parse_header(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines()[:40]:
        line = line.strip()
        if not line.startswith("#") or line.startswith("#!"):
            continue
        body = line.lstrip("#").strip()
        if ":" not in body:
            continue
        key, _, val = body.partition(":")
        key = key.strip().lower()
        if key in ("match", "produces", "class", "timeout", "network"):
            out[key] = val.split("#", 1)[0].strip() if key != "match" else val.strip()
    return out


def load_processor(path: Path, source: str, default_timeout: int) -> Processor | None:
    data = path.read_bytes()
    if not data.strip():
        return None
    hdr = parse_header(data.decode("utf-8", "replace"))
    if not hdr.get("match"):
        return None
    cls = hdr.get("class", "light").lower()
    if cls not in ("light", "heavy"):
        cls = "light"
    try:
        timeout = int(hdr.get("timeout", default_timeout))
    except ValueError:
        timeout = default_timeout
    return Processor(
        name=path.stem,
        path=path,
        hash=hashlib.sha256(data).hexdigest(),
        match=tuple(hdr["match"].split()),
        produces=hdr.get("produces", path.stem),
        job_class=cls,
        timeout=timeout,
        network=hdr.get("network", "no").lower() in ("yes", "true", "1"),
        source=source,
    )


class Registry:
    """Shipped dir, overridden by same-named scripts in the user dir (empty file disables)."""

    def __init__(self, shipped_dir: Path | str, user_dir: Path | str, default_timeout: int = 600):
        self.shipped_dir = Path(shipped_dir)
        self.user_dir = Path(user_dir)
        self.default_timeout = default_timeout
        self.processors: dict[str, Processor] = {}
        self.disabled: set[str] = set()
        self.scan()

    def scan(self) -> dict[str, Processor]:
        procs: dict[str, Processor] = {}
        disabled: set[str] = set()
        for d, source in ((self.shipped_dir, "shipped"), (self.user_dir, "user")):
            if not d.is_dir():
                continue
            for p in sorted(d.iterdir()):
                if not p.is_file() or p.name.startswith((".", "_")) or p.suffix in (".json", ".md", ".txt"):
                    continue
                proc = load_processor(p, source, self.default_timeout)
                if proc is None:
                    procs.pop(p.stem, None)
                    if not p.read_bytes().strip():
                        disabled.add(p.stem)
                    continue
                disabled.discard(p.stem)
                procs[proc.name] = proc
        self.processors, self.disabled = procs, disabled
        return procs

    def matching(self, filename: str) -> list[Processor]:
        return [p for p in self.processors.values() if p.matches(filename)]
