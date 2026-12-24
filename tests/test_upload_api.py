from datetime import timedelta

from sqlalchemy import select

from app.models import File, UploadSession, utcnow
from app.services import uploads as up
from tests.conftest import sha, tus_headers, tus_metadata

DATA = bytes(range(256)) * 40  # 10240 bytes
CT = {"Content-Type": "application/offset+octet-stream"}


def create(env, h, name="a.bin", content=DATA, folder="Plane1", **meta):
    md = {"folder": folder, "filename": name, "sha256": sha(content), **meta}
    md = {k: v for k, v in md.items() if v is not None}
    return env.client.post("/api/v1/uploads", headers={**h, **tus_headers(len(content)), "Upload-Metadata": tus_metadata(md)})


def patch(env, h, url, offset, body, **extra):
    return env.client.patch(url, headers={**h, **tus_headers(), **CT, "Upload-Offset": str(offset), **extra}, content=body)


def head(env, h, url):
    return env.client.head(url, headers={**h, **tus_headers()})


def test_options_advertises_tus(env):
    r = env.client.options("/api/v1/uploads")
    assert r.status_code == 204 and r.headers["tus-version"] == "1.0.0" and r.headers["tus-resumable"] == "1.0.0"
    assert "creation-with-upload" in r.headers["tus-extension"] and r.headers["tus-checksum-algorithm"] == "sha1,sha256"
    assert int(r.headers["tus-max-size"]) == env.settings.max_upload_size


def test_chunked_upload_resume_and_lookup(env):
    h = env.token()
    r = create(env, h, camera="x")
    assert r.status_code == 201 and r.headers["tus-resumable"] == "1.0.0"
    url = r.headers["location"]
    assert url.startswith("http://testserver/api/v1/uploads/") and r.headers["upload-offset"] == "0"
    assert "upload-expires" in r.headers
    st = head(env, h, url)
    assert st.status_code == 200 and st.headers["upload-offset"] == "0" and st.headers["upload-length"] == str(len(DATA))
    assert st.headers["cache-control"] == "no-store"
    from app.services.uploads import parse_metadata
    assert parse_metadata(st.headers["upload-metadata"]) == {"folder": "Plane1", "filename": "a.bin", "sha256": sha(DATA), "camera": "x"}
    r1 = patch(env, h, url, 0, DATA[:4096])
    assert r1.status_code == 204 and r1.headers["upload-offset"] == "4096" and "x-file-id" not in r1.headers
    # dropout: client asks where it is, then continues from the reported offset
    assert head(env, h, url).headers["upload-offset"] == "4096"
    final = patch(env, h, url, 4096, DATA[4096:])
    assert final.status_code == 204 and final.headers["upload-offset"] == str(len(DATA))
    fid = int(final.headers["x-file-id"])
    got = env.client.get("/api/v1/files/Plane1/a.bin", headers=h)
    assert got.status_code == 200 and got.json() == {"size": len(DATA), "sha256": sha(DATA), "file_id": fid, "path": "Plane1/a.bin"}
    with env.sf() as db:
        f = db.scalar(select(File))
        assert f.meta == {"camera": "x"} and f.kind == "bin" and f.uploader.startswith("token:")  # filetype/folder/etc. are not kept
        assert db.scalar(select(UploadSession)) is None
    assert not list(env.settings.staging_dir.glob("*.part"))
    assert head(env, h, url).status_code == 404


def test_creation_with_upload_in_one_request(env):
    h = env.token()
    r = env.client.post("/api/v1/uploads", headers={**h, **tus_headers(len(DATA)), **CT, "Upload-Metadata": tus_metadata(
        {"folder": "Plane1", "filename": "one.bin"})}, content=DATA)
    assert r.status_code == 201 and r.headers["upload-offset"] == str(len(DATA)) and r.headers["x-file-id"]
    assert env.client.get("/api/v1/files/Plane1/one.bin", headers=h).json()["sha256"] == sha(DATA)  # digest computed here


def test_folder_defaults_to_the_vehicles_own_for_its_token(env):
    h = env.token()
    r = create(env, h, folder=None)
    assert r.status_code == 201
    patch(env, h, r.headers["location"], 0, DATA)
    assert env.client.get("/api/v1/files/Plane1/a.bin", headers=h).status_code == 200
    # an any-vehicle token has to say where the file goes
    from app.models import UploadToken
    from app.security import hash_token
    with env.sf() as db:
        db.add(UploadToken(vehicle_id=None, label="any", token_hash=hash_token("any-tok")))
        db.commit()
    assert create(env, {"Authorization": "Bearer any-tok"}, folder=None).status_code == 400


def test_lookup_missing_is_404(env):
    assert env.client.get("/api/v1/files/Plane1/none.bin", headers=env.token()).status_code == 404


def test_hash_mismatch_discards_partial_upload(env):
    h = env.token()
    r = env.client.post("/api/v1/uploads", headers={**h, **tus_headers(10), "Upload-Metadata": tus_metadata(
        {"folder": "Plane1", "filename": "bad.bin", "sha256": sha(b"other data")})})
    url = r.headers["location"]
    assert patch(env, h, url, 0, b"0123456789").status_code == 422
    assert env.client.get("/api/v1/files/Plane1/bad.bin", headers=h).status_code == 404
    assert head(env, h, url).status_code == 404
    assert not list(env.settings.staging_dir.glob("*.part"))


def test_chunk_checksum_extension(env):
    import base64
    import hashlib
    h = env.token()
    url = create(env, h).headers["location"]
    good = "sha256 " + base64.b64encode(hashlib.sha256(DATA[:100]).digest()).decode()
    assert patch(env, h, url, 0, DATA[:100], **{"Upload-Checksum": "sha256 " + base64.b64encode(b"x" * 32).decode()}).status_code == 460
    assert head(env, h, url).headers["upload-offset"] == "0"  # the bad chunk was discarded
    assert patch(env, h, url, 0, DATA[:100], **{"Upload-Checksum": good}).status_code == 204
    assert patch(env, h, url, 100, b"", **{"Upload-Checksum": "md5 AAAA"}).status_code == 400


def test_same_content_again_changes_nothing(env):
    h = env.token()
    first = env.upload(h, "Plane1", "a.bin", DATA)
    again = env.upload(h, "Plane1", "a.bin", DATA)
    assert again.headers["x-file-id"] == first.headers["x-file-id"]
    with env.sf() as db:
        assert len(db.scalars(select(File)).all()) == 1


def test_same_path_different_content_keeps_both(env):
    h = env.token()
    a = env.upload(h, "Plane1", "a.bin", b"first version")
    b = env.upload(h, "Plane1", "a.bin", b"second version")
    assert b.headers["x-file-id"] != a.headers["x-file-id"]
    with env.sf() as db:
        paths = sorted(f.path for f in db.scalars(select(File)))
    assert paths[0] == "Plane1/a.bin" and paths[1].startswith("Plane1/a~") and paths[1].endswith(".bin")
    # original untouched
    assert env.client.get("/api/v1/files/Plane1/a.bin", headers=h).json()["sha256"] == sha(b"first version")


def test_auth_errors(env):
    h = env.token()
    mk = lambda hdr, folder="Plane1": env.client.post("/api/v1/uploads", headers={**hdr, **tus_headers(1), "Upload-Metadata": tus_metadata(
        {"folder": folder, "filename": "a.bin"})})
    assert mk({}).status_code == 401
    assert mk({"Authorization": "Bearer nope"}).status_code == 401
    assert env.client.get("/api/v1/files/Plane1/a.bin").status_code == 401
    env.vehicle("Copter1")
    # valid token for another vehicle's folder
    assert mk(h, "Copter1").status_code == 403
    assert env.client.get("/api/v1/files/Copter1/a.bin", headers=h).status_code == 403
    # subfolder of own vehicle is fine
    assert mk(h, "Plane1/2026/06").status_code == 201


def test_revoked_token_is_rejected(env):
    h = env.token()
    with env.sf() as db:
        for t in db.scalars(select(__import__("app.models", fromlist=["x"]).UploadToken)):
            t.revoked = True
        db.commit()
    assert create(env, h).status_code == 401


def test_rejected_inputs(env):
    h = env.token()
    post = lambda length=1, **kw: env.client.post("/api/v1/uploads", headers={
        **h, **tus_headers(length), "Upload-Metadata": tus_metadata({"folder": "Plane1", "filename": "a.bin", **kw})}).status_code
    assert post(length=env.settings.max_upload_size + 1) == 413
    assert post(filename="virus.exe") == 415
    assert post(filename="../x") == 400 and post(folder="Plane1/../x") == 400 and post(filename=".hidden") == 400
    assert post(folder="Plane1/.derived") == 400
    assert post(folder="Plane1/a/b/c/d") == 400  # deeper than 4 levels
    assert post(sha256="zz") == 400
    assert post(folder="Plane1/a/b/c") == 201
    base = {**h, "Tus-Resumable": "1.0.0"}
    meta = {"Upload-Metadata": tus_metadata({"folder": "Plane1", "filename": "a.bin"})}
    assert env.client.post("/api/v1/uploads", headers={**base, **meta}).status_code == 400  # no Upload-Length
    assert env.client.post("/api/v1/uploads", headers={**base, **meta, "Upload-Defer-Length": "1"}).status_code == 400
    assert env.client.post("/api/v1/uploads", headers={**base, "Upload-Length": "1"}).status_code == 400  # no filename
    assert env.client.post("/api/v1/uploads", headers={**base, **meta, "Upload-Length": "1",
                                                       "Upload-Metadata": "folder !!!"}).status_code == 400
    old = env.client.post("/api/v1/uploads", headers={**h, "Upload-Length": "1", **meta})
    assert old.status_code == 412 and old.headers["tus-version"] == "1.0.0"  # no Tus-Resumable


def test_wrong_offset_and_bad_requests(env):
    h = env.token()
    c = b"x" * 100
    url = create(env, h, content=c).headers["location"]
    assert patch(env, h, url, 10, b"x" * 10).status_code == 409  # does not continue from the received offset
    assert patch(env, h, url, 0, b"x" * 101).status_code == 413  # more than Upload-Length
    assert head(env, h, url).headers["upload-offset"] == "0"  # nothing of it was kept
    no_type = env.client.patch(url, headers={**h, **tus_headers(), "Upload-Offset": "0"}, content=b"x")
    assert no_type.status_code == 415
    assert env.client.patch(url, headers={**h, **tus_headers(), **CT}, content=b"x").status_code == 400  # no Upload-Offset
    assert patch(env, h, url, 0, b"").status_code == 204  # an empty chunk is fine


def test_zero_byte_file(env):
    h = env.token()
    r = env.upload(h, "Plane1", "empty.txt", b"")
    assert r.status_code == 201 and r.headers["x-file-id"] and r.headers["upload-offset"] == "0"
    assert env.client.get("/api/v1/files/Plane1/empty.txt", headers=h).json()["size"] == 0


def test_upload_belongs_to_creating_token(env):
    h1, h2 = env.token("Plane1", "t1"), env.token("Plane1", "t2")
    url = create(env, h1).headers["location"]
    assert head(env, h2, url).status_code == 403
    assert patch(env, h2, url, 0, b"x").status_code == 403
    assert env.client.delete(url, headers={**h2, **tus_headers()}).status_code == 403


def test_terminate_removes_the_upload(env):
    h = env.token()
    url = create(env, h).headers["location"]
    patch(env, h, url, 0, DATA[:100])
    assert env.client.delete(url, headers={**h, **tus_headers()}).status_code == 204
    assert head(env, h, url).status_code == 404 and not list(env.settings.staging_dir.glob("*.part"))


def test_incomplete_uploads_expire(env):
    h = env.token()
    url = create(env, h, content=b"x" * 10).headers["location"]
    patch(env, h, url, 0, b"xxxxx")
    with env.sf() as db:
        s = db.scalar(select(UploadSession))
        s.updated_at = utcnow() - timedelta(hours=25)
        db.commit()
    assert head(env, h, url).status_code == 404
    assert not list(env.settings.staging_dir.glob("*.part"))
    # and the periodic cleanup removes sessions nobody comes back to
    create(env, h, name="b.bin", content=b"x" * 10)
    with env.sf() as db:
        db.scalar(select(UploadSession)).updated_at = utcnow() - timedelta(hours=30)
        db.commit()
    assert up.cleanup_expired(env.sf, env.settings) == 1
    assert not list(env.settings.staging_dir.glob("*.part"))


def test_resume_after_server_restart_rehashes(env):
    h = env.token()
    url = create(env, h).headers["location"]
    patch(env, h, url, 0, DATA[:1000])
    up._hashers.clear()  # simulate a restart: in-memory hash state is gone
    assert patch(env, h, url, 1000, DATA[1000:]).headers["x-file-id"]


def test_a_short_staged_file_resyncs_the_offset(env):
    """If the staged file lost bytes (disk trouble), the next PATCH is refused with the real offset and the upload
    still completes with a correct digest."""
    h = env.token()
    url = create(env, h).headers["location"]
    patch(env, h, url, 0, DATA[:100])
    part = next(env.settings.staging_dir.glob("*.part"))
    part.write_bytes(DATA[:40])
    assert patch(env, h, url, 100, DATA[100:]).status_code == 409
    assert head(env, h, url).headers["upload-offset"] == "40"
    r = patch(env, h, url, 40, DATA[40:])
    assert r.status_code == 204 and r.headers["x-file-id"]


def test_delete_and_patch_do_not_overlap(env):
    h = env.token()
    url = create(env, h).headers["location"]
    uid = url.rsplit("/", 1)[1]
    lock = up.lock_for(uid)
    lock._locked = True  # as if a PATCH were in the middle of writing
    try:
        assert env.client.delete(url, headers={**h, **tus_headers()}).status_code == 423
        assert patch(env, h, url, 0, b"x").status_code == 423
    finally:
        lock._locked = False
    assert env.client.delete(url, headers={**h, **tus_headers()}).status_code == 204


def test_browser_session_uploads_need_the_csrf_header(env):
    uid = env.user("member")
    c = env.login(uid)
    meta = {"Upload-Metadata": tus_metadata({"folder": "Plane1", "filename": "a.bin"}), **tus_headers(1)}
    assert c.post("/api/v1/uploads", headers=meta).status_code == 403
    r = c.post("/api/v1/uploads", headers={**meta, "X-CSRF-Token": c.csrf})
    assert r.status_code == 201


# --- real clients against a real server ----------------------------------------------

import contextlib


@contextlib.contextmanager
def live_server(tmp_path):
    """An uvicorn server on a free port: yields (env, base_url, plain upload token)."""
    import socket
    import threading
    import time

    import uvicorn

    from tests.conftest import Env

    e = Env(tmp_path)
    token = e.token()["Authorization"].split()[1]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    e.app.state.settings = e.settings.with_overrides(base_url=f"http://127.0.0.1:{port}")
    server = uvicorn.Server(uvicorn.Config(e.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        yield e, f"http://127.0.0.1:{port}", token
    finally:
        server.should_exit = True
        t.join(5)


def test_third_party_tus_client_interoperates(tmp_path):
    """tuspy is an independent tus implementation: chunked upload, then resuming a half-sent file."""
    import pytest
    tusclient = pytest.importorskip("tusclient.client")
    data = bytes(range(256)) * 4000
    f = tmp_path / "third.bin"
    f.write_bytes(data)
    with live_server(tmp_path) as (e, base, token):
        auth = {"Authorization": f"Bearer {token}"}
        client = tusclient.TusClient(f"{base}/api/v1/uploads", headers=auth)
        up_ = client.uploader(str(f), chunk_size=300_000, metadata={"filename": "third.bin", "folder": "Plane1/tus", "sha256": sha(data)})
        up_.upload()
        assert up_.offset == len(data)
        got = e.client.get("/api/v1/files/Plane1/tus/third.bin", headers=auth)
        assert got.status_code == 200 and got.json()["sha256"] == sha(data)
        # an interrupted upload continues from the server's offset
        g = tmp_path / "half.bin"
        g.write_bytes(data)
        meta = {"filename": "half.bin", "folder": "Plane1/tus"}
        first = client.uploader(str(g), chunk_size=300_000, metadata=meta)
        first.upload(stop_at=600_000)
        again = client.uploader(str(g), chunk_size=300_000, metadata=meta, url=first.url)
        assert again.get_offset() == 600_000
        again.upload()
        assert e.client.get("/api/v1/files/Plane1/tus/half.bin", headers=auth).json()["sha256"] == sha(data)


def test_dropped_connection_keeps_the_bytes_that_arrived(tmp_path):
    """The client dies half way through a PATCH body: HEAD reports what the server got, and the upload carries on."""
    import socket
    import time
    from urllib.parse import urlparse

    import httpx

    data = bytes(range(256)) * 400
    with live_server(tmp_path) as (e, base, token):
        h = {"Authorization": f"Bearer {token}", **tus_headers()}
        r = httpx.post(f"{base}/api/v1/uploads", headers={**h, "Upload-Length": str(len(data)), "Upload-Metadata": tus_metadata(
            {"folder": "Plane1", "filename": "drop.bin", "sha256": sha(data)})})
        url = r.headers["location"]
        u = urlparse(url)
        with socket.create_connection((u.hostname, u.port)) as sock:  # promise 40000 bytes, send 25000, hang up
            sock.sendall((f"PATCH {u.path} HTTP/1.1\r\nHost: {u.netloc}\r\nAuthorization: Bearer {token}\r\nTus-Resumable: 1.0.0\r\n"
                          f"Upload-Offset: 0\r\nContent-Type: application/offset+octet-stream\r\nContent-Length: {len(data)}\r\n\r\n").encode()
                         + data[:25000])
            time.sleep(0.5)
        for _ in range(40):
            offset = int(httpx.head(url, headers=h).headers["upload-offset"])
            if offset:
                break
            time.sleep(0.1)
        assert 0 < offset <= 25000
        done = httpx.patch(url, headers={**h, "Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream"},
                           content=data[offset:])
        assert done.status_code == 204 and done.headers["x-file-id"]  # the whole-file sha256 still verifies


def _raw_patch(url, token, offset, body, total, extra="", chunked=False):
    """Send a PATCH by hand and hang up without finishing the body (a dropped connection)."""
    import socket
    import time
    from urllib.parse import urlparse

    u = urlparse(url)
    framing = "Transfer-Encoding: chunked" if chunked else f"Content-Length: {total}"
    head_ = (f"PATCH {u.path} HTTP/1.1\r\nHost: {u.netloc}\r\nAuthorization: Bearer {token}\r\nTus-Resumable: 1.0.0\r\n"
             f"Upload-Offset: {offset}\r\nContent-Type: application/offset+octet-stream\r\n{extra}{framing}\r\n\r\n").encode()
    payload = (b"%x\r\n" % len(body) + body + b"\r\n") if chunked else body
    with socket.create_connection((u.hostname, u.port)) as sock:
        sock.sendall(head_ + payload)
        time.sleep(0.5)


def test_cut_off_chunk_with_a_checksum_is_not_kept_but_a_cut_off_last_chunk_finishes(tmp_path):
    import base64
    import hashlib
    import time

    import httpx

    data = bytes(range(256)) * 400
    with live_server(tmp_path) as (e, base, token):
        h = {"Authorization": f"Bearer {token}", **tus_headers()}

        def new(name, digest=True):
            r = httpx.post(f"{base}/api/v1/uploads", headers={**h, "Upload-Length": str(len(data)), "Upload-Metadata": tus_metadata(
                {"folder": "Plane1", "filename": name, **({"sha256": sha(data)} if digest else {})})})
            return r.headers["location"]

        # a checksummed chunk that never finished cannot be verified, so none of it is kept
        url = new("c.bin")
        want = base64.b64encode(hashlib.sha256(data[:40000]).digest()).decode()
        _raw_patch(url, token, 0, data[:25000], 40000, extra=f"Upload-Checksum: sha256 {want}\r\n")
        assert httpx.head(url, headers=h).headers["upload-offset"] == "0"

        # every byte arrived but the chunked body was never terminated: the upload still completes
        url = new("d.bin")
        _raw_patch(url, token, 0, data, len(data), chunked=True)
        for _ in range(40):
            if httpx.get(f"{base}/api/v1/files/Plane1/d.bin", headers={"Authorization": f"Bearer {token}"}).status_code == 200:
                break
            time.sleep(0.1)
        got = httpx.get(f"{base}/api/v1/files/Plane1/d.bin", headers={"Authorization": f"Bearer {token}"})
        assert got.status_code == 200 and got.json()["sha256"] == sha(data)
        assert httpx.head(url, headers=h).status_code == 404  # finished: the upload is gone


def test_reference_client_recovers_when_the_final_answer_is_lost(tmp_path):
    import importlib.util
    import time
    import types

    with live_server(tmp_path) as (e, base, token):
        spec = importlib.util.spec_from_file_location("upload_tool2", "tools/upload.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        f = tmp_path / "lost.bin"
        f.write_bytes(b"abc" * 1000)
        real, lost = tool.http, []

        def flaky(method, *a, **kw):
            r = real(method, *a, **kw)
            if method == "PATCH" and not lost:  # the server finished the upload; the answer never reached us
                lost.append(1)
                raise tool.Result(tool.FAILED, "network error: connection reset")
            return r

        tool.http = flaky
        tool.time = types.SimpleNamespace(sleep=lambda *_: None, time=time.time)  # no real waiting between retries
        r = tool.upload(base, token, "Plane1", f, log=lambda *_: None)
        assert lost and r.status == "OK" and r.detail == "complete"


def test_reference_client_against_live_server(tmp_path):
    import importlib
    import importlib.util
    import os
    import time

    with live_server(tmp_path) as (e, base, token):
        spec = importlib.util.spec_from_file_location("upload_tool", "tools/upload.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        f = tmp_path / "big.bin"
        f.write_bytes(bytes(range(256)) * 4000)  # ~1 MB, sent in 300 KB chunks
        quiet = lambda *_: None
        r = tool.upload(base, token, "Plane1/sub", f, {"k": "v"}, chunk=300_000, log=quiet)
        assert r.status == "OK"
        assert tool.upload(base, token, "Plane1/sub", f, chunk=300_000, log=quiet).status == "SKIPPED"
        assert tool.http("GET", f"{base}/api/v1/files/Plane1/sub/big.bin", token)[0] == 200
        for bad, want in (("bad-token", "FAILED"),):
            try:
                tool.upload(base, bad, "Plane1/sub", f, log=quiet)
            except tool.Result as err:
                assert err.status == want
        try:
            tool.upload(base, token, "Plane1/x.exe", tmp_path / "big.bin", log=quiet)
        except tool.Result as err:
            assert err.status in ("REJECTED", "FAILED")
        # watch mode: finished files are sent once, files still being written and junk are left alone
        box = tmp_path / "drop"
        box.mkdir()
        (box / "x.BIN").write_bytes(b"log" * 50)
        (box / "fresh.bin").write_bytes(b"still being copied")
        (box / "x.part").write_bytes(b"partial")
        (box / "bad.exe").write_bytes(b"MZ")
        old = time.time() - 60
        for n in ("x.BIN", "x.part", "bad.exe"):
            os.utime(box / n, (old, old))
        state = {}
        assert tool.watch_pass(base, token, "Plane1", box, state, settle=5, log=quiet) == 1
        assert {k.rsplit("/", 1)[1] for k in state} == {"x.BIN", "bad.exe"}   # fresh.bin waits, x.part is ignored, bad.exe is not retried
        assert tool.watch_pass(base, token, "Plane1", box, state, settle=5, log=quiet) == 0
        assert tool.http("GET", f"{base}/api/v1/files/Plane1/x.BIN", token)[0] == 200
        exe = tmp_path / "a.exe"
        exe.write_bytes(b"MZ")
        try:
            tool.upload(base, token, "Plane1", exe, log=quiet)
            assert False
        except tool.Result as err:
            assert err.status == "REJECTED"


def test_sha1_chunk_checksum_is_supported(env):
    import base64
    import hashlib
    h = env.token()
    url = create(env, h).headers["location"]
    bad = "sha1 " + base64.b64encode(b"x" * 20).decode()
    good = "sha1 " + base64.b64encode(hashlib.sha1(DATA[:100]).digest()).decode()
    assert patch(env, h, url, 0, DATA[:100], **{"Upload-Checksum": bad}).status_code == 460
    assert patch(env, h, url, 0, DATA[:100], **{"Upload-Checksum": good}).status_code == 204
    assert patch(env, h, url, 100, b"x", **{"Upload-Checksum": "sha1 " + base64.b64encode(b"x" * 32).decode()}).status_code == 400


def test_the_sweep_never_removes_a_session_that_a_write_has_claimed(env):
    h = env.token()
    url = create(env, h, content=b"x" * 10).headers["location"]
    sid = url.rsplit("/", 1)[1]
    with env.sf() as db:
        db.scalar(select(UploadSession)).updated_at = utcnow() - timedelta(hours=30)
        db.commit()
    # a write claims the session (what a PATCH does first); the sweep that selected it as expired then finds it fresh
    with env.sf() as db:
        assert up.touch_session(db, sid)
    with env.sf() as db:
        assert not up.expire_session(db, env.settings, sid)
    assert head(env, h, url).status_code == 200
    assert patch(env, h, url, 0, b"xxxxx").status_code == 204
    # and a session the sweep removed first cannot be written to: no file is created, no 500
    with env.sf() as db:
        db.scalar(select(UploadSession)).updated_at = utcnow() - timedelta(hours=30)
        db.commit()
    with env.sf() as db:
        assert up.expire_session(db, env.settings, sid)
        assert not up.touch_session(db, sid)
    assert patch(env, h, url, 5, b"xxxxx").status_code == 404
    assert not list(env.settings.staging_dir.glob("*.part"))


def test_the_lock_outlives_the_session_row_during_finalization(env):
    h = env.token()
    url = create(env, h, content=b"x" * 10).headers["location"]
    sid = url.rsplit("/", 1)[1]
    seen = {}
    # while the last PATCH is being finalized the registry must still hold its lock: record it at commit time
    from app.routers import api
    real = api._finalize

    def spy(request, db, session, p):
        seen["held"] = up._locks[sid].locked()
        return real(request, db, session, p)

    api._finalize = spy
    try:
        assert patch(env, h, url, 0, b"x" * 10).status_code == 204
    finally:
        api._finalize = real
    assert seen["held"] and sid not in up._locks


def test_lookup_by_content_finds_a_file_stored_under_a_conflict_name(env):
    h = env.token()
    env.upload(h, "Plane1", "a.bin", b"first version")
    second = env.upload(h, "Plane1", "a.bin", b"second version")
    plain = env.client.get("/api/v1/files/Plane1/a.bin", headers=h).json()
    assert plain["sha256"] == sha(b"first version")  # without a digest the name is what counts
    found = env.client.get(f"/api/v1/files/Plane1/a.bin?sha256={sha(b'second version')}", headers=h).json()
    assert found["file_id"] == int(second.headers["x-file-id"]) and found["path"].startswith("Plane1/a~")
    assert env.client.get(f"/api/v1/files/Plane1/a.bin?sha256={sha(b'third')}", headers=h).json()["sha256"] == sha(b"first version")
    assert env.client.get(f"/api/v1/files/Plane1/b.bin?sha256={sha(b'second version')}", headers=h).status_code == 404
    assert env.client.get("/api/v1/files/Plane1/a.bin?sha256=xyz", headers=h).status_code == 400


def test_browser_upload_code_resumes_and_does_not_misreport(tmp_path):
    """The Upload page's script, run under node against a live server with injected faults (tests/browser_upload.mjs)."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        import pytest
        pytest.skip("node is not installed")
    with live_server(tmp_path) as (e, base, token):
        out = subprocess.run([node, "tests/browser_upload.mjs", base, token], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and out.stdout.strip() == "PASS", out.stdout + out.stderr


def test_head_metadata_with_an_empty_value_is_a_valid_header(env):
    h = env.token()
    r = create(env, h, flag="")
    assert r.status_code == 201
    st = head(env, h, r.headers["location"])
    assert st.status_code == 200 and "flag" in up.parse_metadata(st.headers["upload-metadata"])
    assert not st.headers["upload-metadata"].endswith(" ")


def test_a_conflict_name_uploaded_directly_is_not_a_match_for_the_plain_name(env):
    h = env.token()
    data = b"direct upload"
    env.upload(h, "Plane1", f"a~{sha(data)[:8]}.bin", data)
    assert env.client.get(f"/api/v1/files/Plane1/a.bin?sha256={sha(data)}", headers=h).status_code == 404
    env.upload(h, "Plane1", "a.bin", b"something else")
    # now the plain name is taken by other content, and the same upload again would be kept under the ~hash name
    assert env.client.get(f"/api/v1/files/Plane1/a.bin?sha256={sha(data)}", headers=h).json()["path"] == f"Plane1/a~{sha(data)[:8]}.bin"


def test_the_orphan_sweep_keeps_a_young_staging_file(env):
    h = env.token()
    url = create(env, h, content=b"x" * 10).headers["location"]
    sid = url.rsplit("/", 1)[1]
    stray = env.settings.staging_dir / "stray.part"
    stray.write_bytes(b"x")
    import os
    import time
    old = time.time() - 7200
    os.utime(stray, (old, old))
    young = env.settings.staging_dir / "young.part"
    young.write_bytes(b"x")  # no session yet: its row may be committed a moment later
    up.cleanup_expired(env.sf, env.settings)
    assert not stray.exists() and young.exists() and (env.settings.staging_dir / f"{sid}.part").exists()
