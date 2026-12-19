from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import __version__, auth, i18n
from app.config import Settings
from app.db import make_engine, make_session_factory, migrate
from app.processors.registry import Registry
from app.services import uploads as up
from app.storage import get_storage

log = logging.getLogger("apcloud")
PKG = Path(__file__).resolve().parent


def create_app(settings: Settings | None = None, *, run_migrations: bool = True,
               create_all: bool = False) -> FastAPI:
    settings = (settings or Settings.load()).finalize()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.staging_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings.database_url)
    if create_all:  # tests: skip alembic
        from app.db import Base
        import app.models  # noqa: F401
        Base.metadata.create_all(engine)
    elif run_migrations:
        migrate(settings.database_url, settings.data_dir)
    session_factory = make_session_factory(engine)
    storage = get_storage(settings)
    registry = Registry(settings.shipped_processors_dir, settings.user_processors_dir, settings.default_job_timeout)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        up.cleanup_expired(session_factory, settings)
        with session_factory() as db:
            token = auth.new_setup_token(db)
        if token:
            log.warning("No users yet. Open this one-time URL to become the administrator:\n\n    %s/setup/%s\n",
                        settings.base_url.rstrip("/"), token)
        yield

    app = FastAPI(title="AP_Cloud", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.storage = storage
    app.state.registry = registry

    app.add_middleware(CORSMiddleware, allow_origins=settings.all_cors_origins, allow_methods=["GET", "HEAD", "OPTIONS"],
                       allow_headers=["Range", "Authorization", "Content-Type"], allow_credentials=False,
                       expose_headers=["Accept-Ranges", "Content-Range", "Content-Length", "Content-Disposition"],
                       max_age=3600)
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="apcloud_session",
                       max_age=14 * 24 * 3600, same_site="lax", https_only=settings.https)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        i18n.set_language(i18n.for_request(request))
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.startswith("/api/v1/uploads"):
            resp.headers["Tus-Resumable"] = "1.0.0"
        if not request.url.path.startswith(("/viewer", "/websplat", "/f/", "/api/")):
            resp.headers.setdefault("X-Frame-Options", "DENY")
        return resp

    @app.exception_handler(auth.LoginRequired)
    async def _login_required(request: Request, exc):
        request.session["next"] = str(request.url.path)
        return RedirectResponse("/login", status_code=303)

    from app.routers import api, auth_routes, files, ui
    app.include_router(api.router)
    app.include_router(files.router)
    app.include_router(auth_routes.router)
    app.include_router(ui.router)

    app.mount("/static", StaticFiles(directory=PKG / "static"), name="static")
    def mount_site(prefix: str, configured: str, env: str, name: str, fallback: str, missing_html: str) -> None:
        # a prebuilt static site served on this origin: the configured dir, then /data/<name>, then the image's copy
        for cand in (configured or os.environ.get(env, ""), str(settings.data_dir / name), fallback):
            if cand and Path(cand, "index.html").is_file():
                app.mount(prefix, StaticFiles(directory=cand, html=True), name=name)
                return

        @app.get(prefix + "/{rest:path}", include_in_schema=False)
        def _missing(rest: str = ""):
            return HTMLResponse(missing_html, status_code=404)

    mount_site("/viewer", settings.viewer_dir, "APCLOUD_VIEWER_DIR", "viewer", "/app/viewer",
               "<h1>Video viewer not installed</h1><p>The Docker image bundles it. Otherwise build "
               "AP_CameraGimbal/tools/viewer (<code>VIEWER_BASE_PATH=/viewer/ npm run build</code>) and set "
               "<code>APCLOUD_VIEWER_DIR</code> to its <code>dist/</code> folder. See the README.</p>")
    mount_site("/websplat", settings.websplat_dir, "APCLOUD_WEBSPLAT_DIR", "websplat", "/app/websplat",
               "<h1>WebSplat not installed</h1><p>Build AP_CameraGimbal/tools/GaussianSplat/WebSplat "
               "(<code>app/scripts/deploy.sh</code>) and set <code>APCLOUD_WEBSPLAT_DIR</code> to the release folder "
               "it prints (or copy it to <code>/data/websplat</code>). See the README.</p>")

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"ok": True}

    return app


def app_factory() -> FastAPI:  # uvicorn --factory app.main:app_factory
    logging.basicConfig(level=logging.INFO)
    app = create_app()
    from app.services import logs
    logs.setup(app.state.settings, "web")
    return app
