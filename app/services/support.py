"""One SupportProxy entry (telemetry + video link) per vehicle, created through SupportProxy's keydb.py.

Turned on by ``support_keydb_cmd``: the command that runs keydb.py on this machine, for example
``sudo -u support /home/support/SupportProxy/venv/bin/python /home/support/SupportProxy/keydb.py --keydb
/home/support/proxy/keys.tdb``. SupportProxy keeps only a hash of the passphrase, so the passphrase is also kept
here (encrypted with a key derived from ``secret_key``) to show it to administrators."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import shlex
import string
import subprocess
import threading
import time
from datetime import date, datetime, timezone
from urllib.parse import quote, urlsplit

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Vehicle, VehicleSupport

VIDEO_PORTS_PER_VEHICLE = 1  # one live view on SupportProxy's Video page
ENGINEER_PORT_OFFSET = 1000
_STATS = re.compile(r"^(\d+)/(\d+)\s.*\suser\s+\w+\s+peer=\S+\s+uptime=(\d+)s")  # a vehicle-side line of ``keydb.py stats``
SHOW_FOR_S = 60  # a vehicle stays on the Live table this long after it was last seen online
_last_seen: dict[int, float] = {}  # port2 -> when a poll last saw the vehicle connected
_ENTRY = re.compile(r"^(\d+)/(\d+)\s")  # a line of ``keydb.py list``: "10001/10002 'Name' ..."


class SupportError(Exception):
    """Something SupportProxy refused or could not do; the message is fit to show to an administrator."""


def enabled(settings: Settings) -> bool:
    return bool(settings.support_keydb_cmd.strip())


def host(settings: Settings) -> str:
    return settings.support_host or urlsplit(settings.base_url).hostname or ""


def web_url(settings: Settings) -> str:
    return settings.support_web_url or (f"https://{host(settings)}:8443/" if host(settings) else "")


def _fernet(settings: Settings) -> Fernet:
    key = hashlib.sha256(b"apcloud-support-passphrase:" + settings.secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def passphrase(settings: Settings, entry: VehicleSupport) -> str:
    try:
        return _fernet(settings).decrypt(entry.passphrase_enc.encode()).decode()
    except InvalidToken:
        return ""


def _keydb(settings: Settings, *args: object) -> str:
    cmd = shlex.split(settings.support_keydb_cmd) + [str(a) for a in args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SupportError(f"could not run SupportProxy's keydb.py: {e}") from e
    if r.returncode:
        raise SupportError((r.stdout + r.stderr).strip()[-300:] or f"keydb.py failed ({r.returncode})")
    return r.stdout


def _ports_in_use(settings: Settings) -> set[int]:
    used: set[int] = set()
    for line in _keydb(settings, "list").splitlines():
        m = _ENTRY.match(line.strip())
        if m:
            used.update(int(g) for g in m.groups())
    return used


def _free_slot(db: Session, settings: Settings) -> int:
    """Index of the first vehicle slot whose ports nobody uses (here, or in SupportProxy)."""
    used = _ports_in_use(settings)
    used.update(p for row in db.scalars(select(VehicleSupport)) for p in (row.port1, row.port2, *row.video_ports))
    for i in range(settings.support_port_count):
        port1 = settings.support_port1_base + i
        video = [settings.support_video_base + VIDEO_PORTS_PER_VEHICLE * i + k for k in range(VIDEO_PORTS_PER_VEHICLE)]
        if not used & {port1, port1 + ENGINEER_PORT_OFFSET, *video}:
            return i
    raise SupportError("no free SupportProxy ports left: raise APCLOUD_SUPPORT_PORT_COUNT (and open the firewall)")


def viewer_password(settings: Settings, entry: VehicleSupport) -> str:
    """The password for watching this vehicle's video (SupportProxy's streams are open without one). It is derived
    from the secret key, the port and the vehicle, so nothing more needs storing and a reused port gets a new one."""
    mac = hmac.new(settings.secret_key.encode(), f"apcloud-video-viewer:{entry.port2}:{entry.vehicle_id}".encode(), hashlib.sha256)
    return base64.urlsafe_b64encode(mac.digest())[:24].decode()


def _name(vehicle: Vehicle) -> str:
    return vehicle.name.encode("utf-8")[:32].decode("utf-8", "ignore")  # SupportProxy keeps 32 bytes


_create_lock = threading.Lock()  # choosing a free slot and adding its entry must not interleave


def create(db: Session, settings: Settings, vehicle: Vehicle) -> VehicleSupport:
    """Make the vehicle's entry in SupportProxy and remember it. Raises SupportError."""
    if not enabled(settings):
        raise SupportError("SupportProxy is not set up on this server")
    with _create_lock:
        return _create(db, settings, vehicle)


def _create(db: Session, settings: Settings, vehicle: Vehicle) -> VehicleSupport:
    if vehicle.support is not None:
        return vehicle.support
    i = _free_slot(db, settings)
    port1 = settings.support_port1_base + i
    port2 = port1 + ENGINEER_PORT_OFFSET
    video = [settings.support_video_base + VIDEO_PORTS_PER_VEHICLE * i + k for k in range(VIDEO_PORTS_PER_VEHICLE)]
    phrase = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(20))
    _keydb(settings, "add", port1, port2, _name(vehicle), phrase)
    try:
        _keydb(settings, "setflag", port2, "video")
        _keydb(settings, "setflag", port2, "bidi_sign")  # the camera signs both ways: no publish password needed
        _keydb(settings, "setvideo", port2, *video)
        _keydb(settings, "setviewerpass", port2, viewer_password(settings, VehicleSupport(port2=port2, vehicle_id=vehicle.id)))
    except SupportError:
        try:
            _keydb(settings, "remove", port2)  # no half-made entry left behind
        except SupportError:
            pass
        raise
    entry = VehicleSupport(vehicle_id=vehicle.id, port1=port1, port2=port2, video_ports=video,
                           passphrase_enc=_fernet(settings).encrypt(phrase.encode()).decode())
    db.add(entry)
    try:
        db.commit()  # now, so a failure here can still take the proxy's entry back out (they must not drift apart)
    except BaseException:
        db.rollback()
        try:
            _keydb(settings, "remove", port2)
        except SupportError:
            pass
        raise
    db.refresh(vehicle)
    return entry


def remove(db: Session, settings: Settings, vehicle: Vehicle) -> None:
    """Delete the vehicle's entry from SupportProxy and forget it. Raises SupportError."""
    entry = vehicle.support
    if entry is None:
        return
    if enabled(settings):
        try:
            _keydb(settings, "remove", entry.port2)
        except SupportError as e:
            if "No entry" not in str(e) and "not found" not in str(e).lower():
                raise
    db.delete(entry)
    db.flush()
    db.refresh(vehicle)


def rename(settings: Settings, vehicle: Vehicle) -> None:
    """Keep the SupportProxy entry's name in step with the vehicle's. Best effort."""
    if vehicle.support is not None and enabled(settings):
        try:
            _keydb(settings, "setname", vehicle.support.port2, _name(vehicle))
        except SupportError:
            pass


def camera_settings(settings: Settings, entry: VehicleSupport, phrase: str) -> str:
    """The [support_proxy] section of the camera's camera.ini for this vehicle."""
    lines = ["[support_proxy]", "enabled = true", f'host = "{host(settings)}"', f"mavlink_port = {entry.port1}",
             "signing = true", f'signing_passphrase = "{phrase}"']
    lines += [f"{name}_port = {p}" for name, p in zip(("video1", "video2", "video3"), entry.video_ports)]
    return "\n".join(lines)


CAMERA_VIDEO_LABELS = ("Video 1 port", "Video 2 port", "Raw thermal port")  # as on the camera's SupportProxy page


def online(settings: Settings) -> dict[int, int]:
    """Vehicles connected to SupportProxy right now: port2 -> seconds connected. (keydb stats drops a link not heard from for 30 s.)"""
    found: dict[int, int] = {}
    for line in _keydb(settings, "stats").splitlines():
        m = _STATS.match(line)
        if m:
            found[int(m.group(2))] = max(found.get(int(m.group(2)), 0), int(m.group(3)))
    return found


def live(db: Session, settings: Settings, now: float | None = None) -> list[dict]:
    """The vehicles seen online in the last minute, longest connected first: {vehicle, entry, online, uptime, ago}."""
    if not enabled(settings):
        return []
    now = time.time() if now is None else now
    try:
        connected = online(settings)
    except SupportError:
        connected = {}
    for port2 in connected:
        _last_seen[port2] = now
    rows = []
    for e in db.scalars(select(VehicleSupport)):
        seen = _last_seen.get(e.port2)
        if seen is None or now - seen > SHOW_FOR_S or e.vehicle.status != "active":
            continue
        rows.append({"vehicle": e.vehicle, "entry": e, "online": e.port2 in connected, "uptime": connected.get(e.port2, 0),
                     "ago": int(now - seen)})
    return sorted(rows, key=lambda r: (not r["online"], r["vehicle"].name.lower()))


CERT_WARN_DAYS = 14


def viewer_url(settings: Settings, entry: VehicleSupport) -> str | None:
    """The video viewer opened on the vehicle's live stream (a wss:// address of its video port), or None."""
    if not settings.viewer_dir or not entry.video_ports or not host(settings):
        return None
    pw = quote(viewer_password(settings, entry), safe="")  # in the #fragment: the browser never sends that to a server
    return f"{settings.base_url.rstrip('/')}/viewer/?live=wss://{host(settings)}:{entry.video_ports[0]}/#pw={pw}"


def cert_problem(settings: Settings, today: date | None = None) -> str | None:
    """Why the proxy's TLS certificate (for the viewer's live video) needs an administrator, or None when it is fine."""
    if not settings.support_cert_status:
        return None
    try:
        st = json.loads(open(settings.support_cert_status).read())
    except (OSError, ValueError):
        return "The support proxy's certificate check has not run yet or its result cannot be read."
    when = (st.get("checked") or "")[:10]
    if not st.get("ok"):
        return (f"The support proxy's certificate check failed on {when}: {st.get('message')}. The viewer's live video will "
                f"stop working when the current certificate expires ({st.get('expires') or 'date unknown'}). On the server: "
                "journalctl -u supportproxy-cert-sync, then sudo systemctl start supportproxy-cert-sync.")
    try:
        days = (date.fromisoformat(st["expires"]) - (today or datetime.now(timezone.utc).date())).days
    except (KeyError, ValueError):
        return None
    if days <= CERT_WARN_DAYS:
        return (f"The support proxy's certificate expires in {max(days, 0)} days ({st['expires']}) and has not been replaced. "
                "On the server: sudo systemctl start supportproxy-cert-sync.")
    return None
