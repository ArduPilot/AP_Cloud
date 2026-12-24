"""Settings from environment variables (APCLOUD_*) and an optional config.toml.

Precedence: environment > config.toml > defaults.  The config file is read from
``$APCLOUD_CONFIG`` or ``<data_dir>/config.toml`` or ``./config.toml``.
"""
from __future__ import annotations

import os
import secrets
import tempfile
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from urllib.parse import urlparse

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _list(v) -> tuple[str, ...]:
    if isinstance(v, (list, tuple)):
        return tuple(str(x).strip() for x in v if str(x).strip())
    return tuple(x.strip() for x in str(v).split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    # --- general
    base_url: str = "http://localhost:8000"
    data_dir: Path = Path("./data")
    log_dir: str = ""  # where the web server and worker write their logs for the Logs page; default <data_dir>/logs
    database_url: str = ""  # default: sqlite under data_dir
    secret_key: str = ""  # default: generated and stored in data_dir/secret_key
    # --- storage
    storage_backend: str = "local"  # local | s3
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_region: str = "us-east-1"
    s3_prefix: str = ""
    # --- OIDC. issuer "github" selects GitHub OAuth2.
    oidc_issuer: str = "https://accounts.google.com"
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_scopes: str = "openid email profile"
    # who may sign in after the first admin: "invite" (admin adds the email first) or "viewer"
    # (anyone who can authenticate with the IdP becomes a read-only viewer)
    signup_policy: str = "invite"
    # --- web
    cors_origins: tuple[str, ...] = ()  # in addition to own origin + plot.ardupilot.org
    accel_redirect: bool = False  # let Caddy serve stored files (X-Accel-Redirect)
    accel_prefix: str = "/objects"
    viewer_dir: str = ""  # directory with the built viewer dist/
    websplat_dir: str = ""  # directory with a built WebSplat release (served at /websplat/; "Create splat" in the viewer opens it)
    public_viewer_url: str = "https://plot.ardupilot.org/video/"  # the video viewer (.ts and .mp4)
    public_log_viewer_url: str = "https://plot.ardupilot.org/"  # UAV Log Viewer for .bin/.tlog (takes ?file=<url>)
    signed_url_ttl_hours: int = 24 * 7
    # --- SupportProxy (one telemetry + video link per vehicle). Set support_keydb_cmd to the command that runs
    # SupportProxy's keydb.py on this machine (it may start with sudo -u <user>) to turn the feature on.
    support_keydb_cmd: str = ""
    support_host: str = ""  # the address cameras connect to; default: the host of base_url
    support_cert_status: str = ""  # JSON written by scripts/supportproxy-cert-sync.sh; its failures show to administrators
    support_web_url: str = ""  # SupportProxy's web page; default https://<support host>:8443/
    support_port1_base: int = 10101  # vehicle ports start here; the engineer port is 1000 higher
    support_port_count: int = 100  # how many vehicles
    support_video_base: int = 40101  # one video port per vehicle, from here
    # --- uploads
    max_upload_size: int = 50 * 1024**3
    upload_expiry_hours: int = 24
    max_folder_depth: int = 4
    blocked_extensions: tuple[str, ...] = (".exe", ".dll", ".bat", ".cmd", ".com", ".scr", ".msi", ".php", ".jsp")
    # --- processors
    shipped_processors_dir: str = str(PROJECT_ROOT / "processors")
    light_concurrency: int = 2
    heavy_enabled: bool = False
    max_chain_depth: int = 3
    default_job_timeout: int = 600
    processor_memory_mb: int = 4096
    flight_match_margin_s: int = 120
    worker_poll_seconds: float = 2.0
    # --- retention (days; 0 = keep forever)
    retention_video_days: int = 180
    retention_log_days: int = 0
    retention_photo_days: int = 0
    retention_artifact_days: int = 0

    # derived helpers -----------------------------------------------------
    @property
    def user_processors_dir(self) -> Path:
        return self.data_dir / "processors"

    @property
    def objects_dir(self) -> Path:
        return self.data_dir / "objects"

    @property
    def staging_dir(self) -> Path:
        return self.data_dir / ".uploads"

    @property
    def own_origin(self) -> str:
        u = urlparse(self.base_url)
        return f"{u.scheme}://{u.netloc}"

    @property
    def https(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def all_cors_origins(self) -> list[str]:
        out = [self.own_origin, "https://plot.ardupilot.org", *self.cors_origins]
        return list(dict.fromkeys(out))

    def retention_days(self, kind: str) -> int:
        return {
            "video": self.retention_video_days,
            "bin": self.retention_log_days,
            "tlog": self.retention_log_days,
            "photo": self.retention_photo_days,
            "artifact": self.retention_artifact_days,
        }.get(kind, 0)

    def with_overrides(self, **kw) -> "Settings":
        return replace(self, **kw)

    def finalize(self) -> "Settings":
        """Fill in values that depend on others (db url, secret key)."""
        s = self
        data_dir = Path(s.data_dir)
        updates = {"data_dir": data_dir}
        if not s.database_url:
            updates["database_url"] = f"sqlite:///{(data_dir / 'ap_cloud.sqlite3').resolve()}"
        if not s.secret_key:
            data_dir.mkdir(parents=True, exist_ok=True)
            key_file = data_dir / "secret_key"
            if not key_file.exists():
                fd, tmp = tempfile.mkstemp(prefix=".secret_key.", dir=data_dir)  # unique even when both processes are PID 1
                with os.fdopen(fd, "w") as f:
                    f.write(secrets.token_urlsafe(48))
                try:
                    os.link(tmp, key_file)  # whoever links first wins; the others read its key, never a half-written one
                except FileExistsError:
                    pass
                finally:
                    os.unlink(tmp)
            updates["secret_key"] = key_file.read_text().strip()
        return replace(s, **updates)

    @classmethod
    def load(cls, env: dict | None = None) -> "Settings":
        env = os.environ if env is None else env
        data_dir = Path(env.get("APCLOUD_DATA_DIR", "./data"))
        cfg: dict = {}
        for cand in (env.get("APCLOUD_CONFIG"), data_dir / "config.toml", Path("config.toml")):
            try:
                if cand and Path(cand).is_file():
                    with open(cand, "rb") as f:
                        cfg = tomllib.load(f)
                    break
            except PermissionError:  # e.g. the shell's folder is not readable by the service user: try the next place
                continue
        values: dict = {"data_dir": data_dir}
        for f in fields(cls):
            if f.name == "data_dir":
                continue
            raw = env.get("APCLOUD_" + f.name.upper(), cfg.get(f.name))
            if raw is None or raw == "":
                continue
            if f.type in ("bool",):
                values[f.name] = _bool(raw)
            elif f.type == "int":
                values[f.name] = int(raw)
            elif f.type == "float":
                values[f.name] = float(raw)
            elif f.type.startswith("tuple"):
                values[f.name] = _list(raw)
            else:
                values[f.name] = str(raw)
        return cls(**values).finalize()
