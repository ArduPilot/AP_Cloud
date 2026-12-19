import re
import time

from sqlalchemy import select

from app import auth
from app.models import UploadToken, User
from app.security import RateLimiter, hash_token, sign, verify


def test_tokens_are_stored_hashed_and_revocable_via_ui(env):
    uid = env.user("member")
    c = env.login(uid)
    c.post("/vehicles", data={"name": "Heli1", "csrf": c.csrf}, follow_redirects=False)
    with env.sf() as db:
        from app.models import Vehicle
        v = db.scalar(select(Vehicle).where(Vehicle.name == "Heli1"))
        assert v.owner_id == uid
    r = c.post(f"/vehicles/{v.id}/tokens", data={"label": "cam", "csrf": c.csrf}, follow_redirects=True)
    assert r.url.fragment == "cloud-upload"  # the redirect scrolls to the section holding the token
    assert r.text.index("Create upload token") < r.text.index('class="token"')  # shown below the button
    plain = r.text.split('class="token"')[1].split("<code>")[1].split("</code>")[0]
    assert plain.startswith("apcloud_")
    with env.sf() as db:
        t = db.scalar(select(UploadToken))
        assert t.token_hash == hash_token(plain) and plain not in (t.token_hash, t.label)
    h = {"Authorization": f"Bearer {plain}"}
    assert env.start_upload(h, "Heli1", "a.bin").status_code == 201
    # shown once only
    assert plain not in c.get(f"/vehicles/{v.id}").text
    c.post(f"/vehicles/{v.id}/tokens/{t.id}/revoke", data={"csrf": c.csrf})
    assert env.start_upload(h, "Heli1", "a.bin").status_code == 401


def test_token_is_upload_only(env):
    h = env.token()
    env.upload(h, "Plane1", "a.bin", b"data")
    with env.sf() as db:
        from app.models import File
        fid = db.scalar(select(File.id))
    assert env.client.get(f"/f/{fid}/a.bin", headers=h).status_code == 401  # bearer token cannot download
    assert env.client.get("/api/v1/flights/1/manifest.json", headers=h).status_code in (401, 404)
    for path in ("/flights", "/admin", "/vehicles"):
        r = env.client.get(path, headers=h, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_roles(env):
    admin, member, viewer = (env.login(env.user(r, f"{r}@x.org")) for r in ("admin", "member", "viewer"))
    assert admin.get("/admin").status_code == 200
    assert member.get("/admin").status_code == 403 and viewer.get("/admin").status_code == 403
    assert viewer.get("/flights").status_code == 200
    assert viewer.get("/upload").status_code == 403 and member.get("/upload").status_code == 200
    assert viewer.post("/vehicles", data={"name": "X", "csrf": viewer.csrf}).status_code == 403
    # viewers cannot use the upload API either
    env.vehicle("Plane1")
    assert env.start_upload({"X-CSRF-Token": viewer.csrf}, "Plane1", "a.bin", client=viewer).status_code == 403
    assert env.start_upload({"X-CSRF-Token": member.csrf}, "Plane1", "a.bin", client=member).status_code == 201


def test_member_manages_only_own_vehicles(env):
    m1, m2 = env.user("member", "a@x.org"), env.user("member", "b@x.org")
    v = env.vehicle("Mine", owner=m1)
    c2 = env.login(m2)
    assert c2.post(f"/vehicles/{v}/tokens", data={"label": "x", "csrf": c2.csrf}).status_code == 403
    assert env.login(m1).post(f"/vehicles/{v}/tokens", data={"label": "x", "csrf": "csrf-token-for-tests"},
                              follow_redirects=False).status_code == 303
    assert env.login(env.user("admin", "ad@x.org")).post(
        f"/vehicles/{v}/tokens", data={"label": "x", "csrf": "csrf-token-for-tests"}, follow_redirects=False).status_code == 303


def test_csrf_required_for_session_posts(env):
    c = env.login(env.user("member"))
    assert c.post("/vehicles", data={"name": "X"}).status_code == 403
    assert c.post("/vehicles", data={"name": "X", "csrf": "wrong"}).status_code == 403
    env.vehicle("Plane1")
    assert env.start_upload({}, "Plane1", "a.bin", client=c).status_code == 403
    assert env.start_upload({"X-CSRF-Token": c.csrf}, "Plane1", "a.bin", client=c).status_code == 201


def test_session_cookie_flags(env):
    assert env.client.get("/login", follow_redirects=False).status_code == 503  # a new server: only the setup link may set up sign-in
    env.user("admin")  # with a user but no sign-in configured it is an error page, not a setup page anyone may use
    assert env.client.get("/login").status_code == 503
    mw = [m for m in env.app.user_middleware if m.cls.__name__ == "SessionMiddleware"][0]
    assert mw.kwargs["same_site"] == "lax" and mw.kwargs["session_cookie"] == "apcloud_session"


def test_signed_links():
    s = "k"
    q = sign(s, "file", 5, 60)
    assert verify(s, "file", 5, q["exp"], q["sig"])
    assert not verify(s, "file", 6, q["exp"], q["sig"])  # other id
    assert not verify(s, "flight", 5, q["exp"], q["sig"])  # other scope
    assert not verify("other", "file", 5, q["exp"], q["sig"])
    assert not verify(s, "file", 5, str(int(q["exp"]) + 1), q["sig"])  # extended expiry
    assert not verify(s, "file", 5, q["exp"], q["sig"], now=time.time() + 120)  # expired
    assert not verify(s, "file", 5, None, None) and not verify(s, "file", 5, "x", "y")


def test_download_signed_link_cors_and_headers(env):
    h = env.token()
    env.upload(h, "Plane1", "clip.mp4", b"video-bytes" * 100)
    with env.sf() as db:
        from app.models import File
        f = db.scalar(select(File))
    from app.services import links
    url = links.file_url(env.settings, f, 60, inline=True, absolute=False)
    assert env.client.get(f"/f/{f.id}/clip.mp4").status_code == 401
    r = env.client.get(url, headers={"Origin": "https://plot.ardupilot.org", "Range": "bytes=0-9"})
    assert r.status_code == 206 and r.content == b"video-byte" and r.headers["content-range"].startswith("bytes 0-9/")
    assert r.headers["access-control-allow-origin"] == "https://plot.ardupilot.org"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    r = env.client.get(url, headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
    r = env.client.get(url.replace("sig=", "sig=0"))
    assert r.status_code == 401
    # non-media files never render inline
    env.upload(h, "Plane1", "page.html", b"<script>alert(1)</script>")
    with env.sf() as db:
        page = db.scalar(select(File).where(File.path == "Plane1/page.html"))
    r = env.client.get(links.file_url(env.settings, page, 60, inline=True, absolute=False))
    assert r.headers["content-disposition"].startswith("attachment") and r.headers["content-type"] == "application/octet-stream"


def test_accel_redirect_mode(tmp_path):
    from tests.conftest import Env
    e = Env(tmp_path, accel_redirect=True)
    h = e.token()
    e.upload(h, "Plane1", "a.bin", b"abc")
    with e.sf() as db:
        from app.models import File
        f = db.scalar(select(File))
    from app.services import links
    r = e.client.get(links.file_url(e.settings, f, 60, absolute=False))
    assert r.headers["x-accel-redirect"] == f"/objects/{f.storage_key}" and r.content == b""


def test_first_admin_setup_flow(env):
    with env.sf() as db:
        token = auth.new_setup_token(db)
        assert token and auth.setup_token_valid(db, token) and not auth.setup_token_valid(db, "wrong")
        kw = dict(issuer="https://idp", subject="s1", email="boss@x.org", name="Boss", email_verified=True,
                  signup_policy="invite")
        # without having opened the setup link nobody becomes admin
        assert auth.resolve_login(db, setup_ok=False, **kw) is None
        u = auth.resolve_login(db, setup_ok=True, **kw)
        assert u.role == "admin"
        assert not auth.setup_token_valid(db, token)  # single use
        assert auth.new_setup_token(db) is None
        # strangers are refused under the invite policy, accepted as viewers under "viewer"
        other = dict(kw, subject="s2", email="who@x.org")
        assert auth.resolve_login(db, setup_ok=True, **other) is None
        assert auth.resolve_login(db, setup_ok=False, **{**other, "signup_policy": "viewer"}).role == "viewer"
        # invited users are matched by verified email
        db.add(User(oidc_issuer="", oidc_subject="invited:inv@x.org", email="inv@x.org", role="member"))
        db.commit()
        unverified = dict(kw, subject="s3", email="inv@x.org", email_verified=False)
        assert auth.resolve_login(db, setup_ok=False, **unverified) is None
        got = auth.resolve_login(db, setup_ok=False, **dict(unverified, email_verified=True))
        assert got.role == "member" and got.oidc_subject == "s3"


def test_setup_url_route(env):
    with env.sf() as db:
        token = auth.new_setup_token(db)
    assert env.client.get("/setup/wrong").status_code == 404
    r = env.client.get(f"/setup/{token}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_rate_limiter():
    rl = RateLimiter(3, 10)
    assert [rl.allow("ip", now=t) for t in (0, 1, 2, 3)] == [True, True, True, False]
    assert rl.allow("ip", now=11) and rl.allow("other", now=3)


def test_bearer_failures_are_rate_limited(env):
    auth.auth_failures.hits.clear()
    codes = {env.client.get("/api/v1/files/Plane1/x", headers={"Authorization": "Bearer bad"}).status_code for _ in range(30)}
    assert codes == {401, 429}
    auth.auth_failures.hits.clear()


# --- sign-in settings on the web page ---------------------------------------------------------------------------

def _patch_discovery(monkeypatch, ok=True):
    from app.services import signin
    seen = []
    monkeypatch.setattr(signin, "discovery_ok", lambda issuer: seen.append(issuer) or ok)
    return seen


def test_admin_saves_the_client_id_and_secret_encrypted(env, monkeypatch):
    from app.models import KV
    from app.services import signin
    seen = _patch_discovery(monkeypatch)
    admin = env.login(env.user("admin"))
    page = admin.get("/admin").text
    assert "no client ID and secret saved yet" in page and "http://testserver/auth/callback" in page
    r = admin.post("/admin/signin", data={"csrf": admin.csrf, "client_id": "123-abc.apps.googleusercontent.com",
                                           "client_secret": "GOCSPX-supersecret", "issuer": ""}, follow_redirects=False)
    assert r.status_code == 303 and seen == ["https://accounts.google.com"]
    with env.sf() as db:
        cfg = signin.current(db, env.settings)
        assert (cfg.client_id, cfg.client_secret, cfg.source) == ("123-abc.apps.googleusercontent.com", "GOCSPX-supersecret", "web page")
        assert "supersecret" not in " ".join(row.value for row in db.query(KV).all())  # encrypted at rest
    page = admin.get("/admin").text
    assert "supersecret" not in page and "123-abc.apps.googleusercontent.com" in page and "settings saved on this page" in page
    # a blank secret keeps the saved one
    admin.post("/admin/signin", data={"csrf": admin.csrf, "client_id": "456-new.apps.googleusercontent.com", "client_secret": ""})
    with env.sf() as db:
        cfg = signin.current(db, env.settings)
        assert cfg.client_id == "456-new.apps.googleusercontent.com" and cfg.client_secret == "GOCSPX-supersecret"


def test_sign_in_uses_the_saved_settings_and_reset_goes_back(env, monkeypatch):
    from app.services import signin
    _patch_discovery(monkeypatch)
    from fastapi.responses import RedirectResponse
    from app.routers import auth_routes
    object.__setattr__(env.app.state.settings, "oidc_client_id", "env-id")
    object.__setattr__(env.app.state.settings, "oidc_client_secret", "env-secret")
    used = []

    class FakeIdp:
        async def authorize_redirect(self, request, redirect_uri):
            return RedirectResponse("https://idp.example/authorize")

    monkeypatch.setattr(auth_routes, "get_oauth", lambda request, cfg: used.append(cfg) or type("O", (), {"idp": FakeIdp()})())
    env.client.get("/login", follow_redirects=False)
    assert used[-1].client_id == "env-id"
    admin = env.login(env.user("admin"))
    admin.post("/admin/signin", data={"csrf": admin.csrf, "client_id": "web-id", "client_secret": "web-secret"})
    with env.sf() as db:
        assert signin.current(db, env.app.state.settings).client_id == "web-id"
    env.client.get("/login", follow_redirects=False)
    assert (used[-1].client_id, used[-1].client_secret) == ("web-id", "web-secret")  # the next sign-in uses the new ones
    admin.post("/admin/signin/reset", data={"csrf": admin.csrf})
    with env.sf() as db:
        cfg = signin.current(db, env.app.state.settings)
        assert (cfg.client_id, cfg.source) == ("env-id", "environment")


def test_signin_settings_are_for_admins_with_csrf_and_valid_values(env, monkeypatch):
    from app.services import signin
    seen = _patch_discovery(monkeypatch)
    good = {"client_id": "id-1", "client_secret": "secret-1"}
    member = env.login(env.user("member"))
    assert member.post("/admin/signin", data={"csrf": member.csrf, **good}).status_code in (401, 403)
    assert env.client.post("/admin/signin", data=good).status_code in (401, 403)
    admin = env.login(env.user("admin"))
    assert admin.post("/admin/signin", data=good).status_code == 403  # no CSRF token
    for bad in ({"client_id": "has space", "client_secret": "x"}, {"client_id": "id", "client_secret": ""},
                {"client_id": "id", "client_secret": "x", "issuer": "http://plain.example.org"},
                {"client_id": "i" * 300, "client_secret": "x"}):
        page = admin.post("/admin/signin", data={"csrf": admin.csrf, **bad}).text  # followed to the Admin page
        assert '<p class="error">' in page, bad  # the page says what is wrong
    with env.sf() as db:
        assert not signin.has_override(db)
    _patch_discovery(monkeypatch, ok=False)  # a provider that does not answer is refused, not saved
    assert "Could not reach" in admin.post("/admin/signin", data={"csrf": admin.csrf, **good}).text
    with env.sf() as db:
        assert not signin.has_override(db)


def test_a_new_server_opens_on_the_sign_in_setup_page(env, monkeypatch):
    from app.services import signin
    _patch_discovery(monkeypatch)
    st = env.app.state.settings
    object.__setattr__(st, "oidc_client_id", "")
    object.__setattr__(st, "oidc_client_secret", "")
    # an empty server: a visitor without the one-time setup link cannot set up sign-in (and so cannot become the administrator)
    assert env.client.get("/", follow_redirects=False).status_code == 200
    assert env.client.get("/login", follow_redirects=False).status_code == 503
    assert env.client.get("/setup/sign-in").status_code == 404
    assert env.client.post("/setup/sign-in", data={"csrf": "x", "client_id": "evil", "client_secret": "evil"}).status_code in (403, 404)
    with env.sf() as db:
        token = auth.new_setup_token(db)
    assert env.client.get(f"/setup/{token}", follow_redirects=False).status_code == 303
    r = env.client.get("/", follow_redirects=False)  # the link holder is sent on to the form
    assert r.status_code == 303 and r.headers["location"] == "/setup/sign-in"
    page = env.client.get("/setup/sign-in")
    assert page.status_code == 200 and "http://testserver/auth/callback" in page.text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    r = env.client.post("/setup/sign-in", data={"csrf": csrf, "client_id": "first-id", "client_secret": "first-secret"},
                        follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    with env.sf() as db:
        assert signin.current(db, st).client_id == "first-id"
    # the browser that saved the form becomes the administrator; someone else who signs in first does not
    with env.sf() as db:
        kw = dict(issuer="g", subject="owner", email="o@x.org", name="O", email_verified=True, signup_policy="invite")
        assert auth.resolve_login(db, setup_ok=False, **{**kw, "subject": "s"}) is None
        assert auth.resolve_login(db, setup_ok=True, **kw).role == "admin"
    assert env.client.get("/setup/sign-in").status_code == 404           # once someone exists, the page is closed
    assert env.client.get("/", follow_redirects=False).status_code == 200


def test_the_setup_link_still_works_when_sign_in_is_configured_by_the_environment(env, monkeypatch):
    _patch_discovery(monkeypatch)
    st = env.app.state.settings
    object.__setattr__(st, "oidc_client_id", "env-id")
    object.__setattr__(st, "oidc_client_secret", "env-secret")
    assert env.client.get("/setup/sign-in").status_code == 404           # configured, and no setup link: nothing to set up
    assert env.client.get("/", follow_redirects=False).status_code == 200
    with env.sf() as db:
        token = auth.new_setup_token(db)
    assert env.client.get(f"/setup/{token}", follow_redirects=False).status_code == 303
    assert env.client.get("/setup/sign-in").status_code == 200           # the link holder may still change it


def test_the_cli_reset_clears_the_saved_settings(env, monkeypatch):
    from app import cli
    from app.services import signin
    with env.sf() as db:
        signin.save(db, env.settings, "https://accounts.google.com", "id", "secret")
    monkeypatch.setattr(cli, "_env", lambda: (env.settings, env.sf))
    assert cli.main(["oidc-reset"]) == 0
    with env.sf() as db:
        assert not signin.has_override(db)
