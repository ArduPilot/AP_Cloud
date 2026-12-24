"""The Logs page: administrators only, and only the listed logs can be read."""
import logging

from app.services import logs as logsvc
from tests.test_vehicles import any_token  # noqa: F401


def test_logs_page_shows_the_chosen_log_to_administrators_only(env, tmp_path):
    env.app.state.settings = env.app.state.settings.with_overrides(log_dir=str(tmp_path))
    (tmp_path / "web.log").write_text("one\ntwo secret-line\n")
    (tmp_path / "worker.log.1").write_text("older worker line\n")
    admin = env.login(env.user("admin"))
    page = admin.get("/logs").text
    assert "secret-line" in page and "Refresh" in page and "Download" in page and "hx-trigger" not in page
    assert "older worker line" in admin.get("/logs?file=worker").text
    r = admin.get("/logs.txt?file=web&download=1")
    assert r.headers["content-disposition"] == 'attachment; filename="apcloud-web.log"' and "secret-line" in r.text
    for bad in ("../../etc/passwd", "/etc/passwd", "web.log", ""):          # an unknown name shows the first log, never a file
        assert "root:" not in admin.get("/logs.txt", params={"file": bad}).text
    member = env.login(env.user("member"))
    assert member.get("/logs").status_code == 403 and member.get("/logs.txt").status_code == 403
    assert 'href="/logs"' in admin.get("/").text and 'href="/logs"' not in member.get("/").text


def test_setup_writes_the_process_log_to_a_file(env, tmp_path):
    settings = env.app.state.settings.with_overrides(log_dir=str(tmp_path / "logs"))
    logsvc.setup(settings, "web")
    logsvc.setup(settings, "web")   # twice does not log every line twice
    logging.getLogger("apcloud.test").info("hello from the test")
    text = (tmp_path / "logs" / "web.log").read_text()
    assert text.count("hello from the test") == 1
    root = logging.getLogger()
    for h in [h for h in root.handlers if getattr(h, "baseFilename", "").startswith(str(tmp_path))]:
        root.removeHandler(h)
        logging.getLogger("uvicorn.access").removeHandler(h)
        h.close()
