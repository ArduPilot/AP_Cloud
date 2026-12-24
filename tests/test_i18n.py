"""Japanese: every text the pages ask for has a translation, and the language choice works."""
import re
from pathlib import Path

from app import i18n
from app.locale.ja import MESSAGES

ROOT = Path(__file__).resolve().parent.parent / "app"
_CALL = re.compile(r"""\bt\(\\?\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""")
_FLASH = re.compile(r"""flash\(request,\s*"((?:[^"\\]|\\.)*)\"""")
# texts that are looked up through a variable, so the scan above cannot see them
INDIRECT = ["Filename", "Flight date", "Date", "Type", "Total flight time", "Total distance", "Location", "Autopilot", "Firmware",
            "Video 1 port", "Video 2 port", "Raw thermal port", "Web server", "Worker (processing)", "Processing jobs",
            "Support proxy certificate check", "queued", "running", "done", "failed", "stale", "processing", "processed", *i18n.JS_TEXTS]


def _wanted() -> set[str]:
    found = set(INDIRECT)
    for path in list(ROOT.rglob("*.html")) + [p for p in ROOT.rglob("*.py") if p.name != "i18n.py" and "locale" not in p.parts]:
        text = path.read_text()
        for m in _CALL.finditer(text):
            found.add((m.group(1) if m.group(1) is not None else m.group(2)).replace("\\'", "'"))
        for m in _FLASH.finditer(text):
            found.add(m.group(1))
    return found


def test_every_text_has_a_japanese_translation():
    missing = sorted(k for k in _wanted() if k not in MESSAGES)
    assert not missing, "add these to app/locale/ja.py:\n" + "\n".join(missing)


def test_translations_keep_their_placeholders():
    names = lambda s: sorted(re.findall(r"{(\w+)}", s))
    bad = [k for k, v in MESSAGES.items() if names(k) != names(v)]
    assert not bad, bad


def test_language_choice(env):
    admin = env.login(env.user("admin"))
    assert "Dashboard" in admin.get("/").text and "ダッシュボード" not in admin.get("/").text      # English by default
    assert "ダッシュボード" in admin.get("/", headers={"Accept-Language": "ja-JP,ja;q=0.9,en;q=0.8"}).text   # from the browser
    assert "Dashboard" in admin.get("/", headers={"Accept-Language": "fr"}).text                    # a language we do not have
    r = admin.post("/language", data={"lang": "ja", "next": "/flights?period=week"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/flights?period=week" and "lang=ja" in r.headers["set-cookie"]
    page = admin.get("/flights").text                      # the cookie now wins; the client keeps it
    assert "フライト" in page and 'lang="ja"' in page and 'value="ja" selected' in page
    assert admin.post("/language", data={"lang": "ja", "next": "//evil.example"}, follow_redirects=False).headers["location"] == "/"
    admin.post("/language", data={"lang": "xx"})
    assert "フライト" in admin.get("/flights").text         # an unknown language changes nothing
    admin.post("/language", data={"lang": "en"})
    assert "Flights" in admin.get("/flights").text


def test_flash_messages_follow_the_language(env):
    admin = env.login(env.user("admin"))
    admin.post("/language", data={"lang": "ja"})
    r = admin.post("/admin/users", data={"csrf": admin.csrf, "email": "x@example.com", "role": "viewer"})  # follows the redirect
    assert "x@example.com は viewer としてログインできるようになりました" in r.text
