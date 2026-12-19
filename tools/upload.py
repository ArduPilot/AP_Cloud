#!/usr/bin/env python3
"""Reference client for the AP_Cloud upload API (stdlib only).

Speaks tus 1.0 (https://tus.io), the standard resumable-upload protocol: skip if the server already
has the file, create an upload, send chunks, resume after a dropout, verify. Also usable from
SupportProxy-style scripts.

  APCLOUD_URL=https://files.example.com APCLOUD_TOKEN=apcloud_... \
      tools/upload.py flight.bin --folder Plane1/2026-06-01

Watch mode: drop files into one folder and they are uploaded, then left in place.

  tools/upload.py --watch ~/ArduPilotLogs

Everything goes to one folder on the server (default "Unknown", an unknown-vehicle token creates it as a
pending vehicle; logs whose autopilot is already known are filed under that vehicle automatically).
Uploaded files are remembered in <dir>/.apcloud-uploaded.json, so each is sent once.

Exit status: 0 ok/skipped, 2 rejected (the file cannot be accepted), 1 failed (retry later,
or fix the token/settings).
"""
import argparse
import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CHUNK = 8 * 1024 * 1024
OK, SKIPPED, REJECTED, FAILED = "OK", "SKIPPED", "REJECTED", "FAILED"
TUS = {"Tus-Resumable": "1.0.0"}


class Result(Exception):
    def __init__(self, status, detail="", retry=True):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail, self.retry = status, detail, retry


def http(method, url, token, body=None, headers=None, timeout=120):
    """Return (status, headers, parsed_json_or_None)."""
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Authorization": f"Bearer {token}", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, hdrs, raw = r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        status, hdrs, raw = e.code, e.headers, e.read()
    except (urllib.error.URLError, OSError) as e:
        raise Result(FAILED, f"network error: {e}")
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        data = None
    return status, hdrs, data


def classify(status, data):
    """Map an error response to a result, as the camera client does."""
    detail = (data or {}).get("detail", "") if isinstance(data, dict) else ""
    if status in (401, 403):
        return Result(FAILED, f"{status} bad or revoked token / wrong folder: {detail}", retry=False)
    if status in (400, 412, 413, 415):
        return Result(REJECTED, f"{status} {detail}")
    return Result(FAILED, f"{status} {detail}")  # incl. 422/460 (hash mismatch in transit: retry)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def metadata_header(items):
    """tus Upload-Metadata: ``key base64(value)`` pairs."""
    return ",".join(f"{k} {base64.b64encode(str(v).encode()).decode()}" for k, v in items.items())


def upload(base_url, token, folder, path, metadata=None, chunk=CHUNK, retries=5, log=print):
    """Send one file with tus (https://tus.io): create, then PATCH chunks, asking HEAD where to continue."""
    path = Path(path)
    size, digest, name = path.stat().st_size, sha256_file(path), path.name
    base = base_url.rstrip("/")
    quoted = "/".join(urllib.parse.quote(p) for p in (*folder.split("/"), name))

    status, _, data = http("GET", f"{base}/api/v1/files/{quoted}?sha256={digest}", token)
    if status == 200 and data.get("size") == size and data.get("sha256") == digest:
        return Result(SKIPPED, "server already has this file")
    if status not in (200, 404):
        raise classify(status, data)

    status, hdrs, data = http("POST", f"{base}/api/v1/uploads", token, None, {
        **TUS, "Upload-Length": str(size),
        "Upload-Metadata": metadata_header({"folder": folder, "filename": name, "sha256": digest, **(metadata or {})})})
    if status != 201:
        raise classify(status, data)
    if size == 0:  # a zero-byte file is stored by the create request
        return Result(OK, f"file_id={hdrs.get('X-File-Id')}")
    url = urllib.parse.urljoin(base + "/", hdrs["Location"])

    offset, failures, synced = 0, 0, False
    with open(path, "rb") as f:
        while True:
            try:
                if not synced:  # ask the server where we are (also resumes after a dropout)
                    st, hdrs, d = http("HEAD", url, token, None, TUS)
                    if st == 404:  # finished (we missed the final answer) or dropped by the server
                        st2, _, d2 = http("GET", f"{base}/api/v1/files/{quoted}?sha256={digest}", token)
                        if st2 == 200 and d2.get("sha256") == digest:
                            return Result(OK, "complete")
                        raise Result(FAILED, "the server dropped this upload", retry=False)
                    if st != 200:
                        raise classify(st, d)
                    offset, synced = int(hdrs["Upload-Offset"]), True
                if offset >= size:
                    # all bytes were received but we missed the final answer
                    st, _, d = http("GET", f"{base}/api/v1/files/{quoted}?sha256={digest}", token)
                    if st == 200 and d.get("sha256") == digest:
                        return Result(OK, "complete")
                    raise Result(FAILED, "lost the final response; retry")
                f.seek(offset)
                body = f.read(min(chunk, size - offset))
                st, hdrs, d = http("PATCH", url, token, body, {
                    **TUS, "Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream"})
                if st == 204 and hdrs.get("X-File-Id"):
                    return Result(OK, f"file_id={hdrs['X-File-Id']} sha256 verified")
                if st == 204:
                    offset, failures = int(hdrs["Upload-Offset"]), 0
                    log(f"  {offset}/{size} bytes")
                elif st == 409:  # the server is somewhere else than we thought
                    synced = False
                elif st >= 500:
                    raise Result(FAILED, f"{st}")
                else:
                    raise classify(st, d)
            except Result as r:
                if r.status != FAILED or not r.retry or failures >= retries:
                    raise
                failures += 1
                synced = False
                log(f"  retry {failures}/{retries} after: {r.detail}")
                time.sleep(min(2 ** failures, 30))


IGNORED_SUFFIXES = (".part", ".tmp", ".crdownload", ".partial", ".swp")


def watch_pass(base_url, token, folder, directory, state, settle=5.0, chunk=CHUNK, log=print, now=None):
    """Upload every new, finished file in ``directory`` once. ``state`` maps name -> [size, mtime] of sent files.

    A file still being written (changed in the last ``settle`` seconds) waits for the next pass. Returns how many
    files were uploaded or already on the server; a failed file is retried on the next pass."""
    now = time.time() if now is None else now
    done = 0
    for p in sorted(Path(directory).iterdir()):
        if not p.is_file() or p.name.startswith(".") or p.name.endswith(IGNORED_SUFFIXES):
            continue
        st = p.stat()
        sig = [st.st_size, int(st.st_mtime)]
        key = f"{base_url.rstrip('/')} {folder}/{p.name}"  # the same file may still have to go to another server or vehicle
        if state.get(key) == sig or now - st.st_mtime < settle:
            continue
        log(f"{p.name}:")
        try:
            r = upload(base_url, token, folder, p, chunk=chunk, log=log)
            log(f"  {r.status} {r.detail}")
            state[key] = sig
            done += 1
        except Result as r:
            log(f"  {r.status} {r.detail}")
            if r.status == REJECTED:  # it cannot be accepted: do not try again until it changes
                state[key] = sig
    return done


def watch(a):
    directory = Path(a.watch).expanduser()
    if not directory.is_dir():
        sys.exit(f"{directory} is not a folder")
    record = directory / ".apcloud-uploaded.json"
    try:
        state = json.loads(record.read_text())
    except (OSError, ValueError):
        state = {}
    print(f"watching {directory} -> {a.folder or 'Unknown'} on {a.url} (Ctrl+C to stop)")
    while True:
        before = dict(state)
        watch_pass(a.url, a.token, a.folder or "Unknown", directory, state, a.settle, a.chunk_mib << 20)
        if state != before:
            record.write_text(json.dumps(state, indent=1))
        if a.once:
            return
        try:
            time.sleep(a.interval)
        except KeyboardInterrupt:
            return


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--folder", help="vehicle name, optionally with subfolders (Plane1/2026-06-01); "
                                     "required unless --watch, where it defaults to Unknown")
    ap.add_argument("--watch", metavar="DIR", help="keep uploading new files that appear in DIR")
    ap.add_argument("--interval", type=float, default=10, help="seconds between looks at DIR (default 10)")
    ap.add_argument("--settle", type=float, default=5, help="a file must be unchanged this many seconds (default 5)")
    ap.add_argument("--once", action="store_true", help="with --watch: look once, upload and exit")
    ap.add_argument("--url", default=os.environ.get("APCLOUD_URL", "http://localhost:8000"))
    ap.add_argument("--token", default=os.environ.get("APCLOUD_TOKEN") or os.environ.get("APCLOUD_UPLOAD_TOKEN"))
    ap.add_argument("--metadata", default="{}", help="JSON object, e.g. '{\"recording_start_utc\": \"...\"}'")
    ap.add_argument("--chunk-mib", type=int, default=8)
    a = ap.parse_args()
    if not a.token:
        sys.exit("set APCLOUD_TOKEN or pass --token")
    if a.watch:
        return watch(a)
    if not a.files or not a.folder:
        sys.exit("give --folder and one or more files, or use --watch DIR")
    code = 0
    for p in a.files:
        print(f"{p}:")
        try:
            r = upload(a.url, a.token, a.folder, p, json.loads(a.metadata), a.chunk_mib << 20)
            print(f"  {r.status} {r.detail}")
        except Result as r:
            print(f"  {r.status} {r.detail}", file=sys.stderr)
            code = max(code, 2 if r.status == REJECTED else 1)
    sys.exit(code)


if __name__ == "__main__":
    main()
