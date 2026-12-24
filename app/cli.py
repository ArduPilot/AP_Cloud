"""ap-cloud command line: run the server/worker and administer vehicles, tokens and jobs."""
from __future__ import annotations

import argparse
import logging
import sys

from sqlalchemy import select

from app.config import Settings
from app.db import make_engine, make_session_factory, migrate
from app.models import File, Job, UploadToken, Vehicle
from app.security import hash_token, new_upload_token


def _env():
    settings = Settings.load()
    migrate(settings.database_url, settings.data_dir)
    sf = make_session_factory(make_engine(settings.database_url))
    return settings, sf


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ap-cloud")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve", help="run the web app (uvicorn)")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--host", default="127.0.0.1", help="address to listen on (0.0.0.0 in a container); keep it local when a proxy on the same machine fronts it")
    sub.add_parser("worker", help="run the processor worker")
    cv = sub.add_parser("create-vehicle", help="create a vehicle (if needed) and an upload token")
    cv.add_argument("name")
    cv.add_argument("--label", default="camera")
    ct = sub.add_parser("create-token", help="create an upload token that is not tied to one vehicle "
                                             "(uploads for unknown vehicles become pending vehicles)")
    ct.add_argument("--label", default="any vehicle")
    rt = sub.add_parser("revoke-token", help="revoke an upload token by id")
    rt.add_argument("token_id", type=int)
    sub.add_parser("list-tokens")
    sub.add_parser("oidc-reset", help="forget the sign-in client ID and secret saved on the Admin page, so the "
                                      "APCLOUD_OIDC_* environment settings apply again (if a wrong value locked everyone out)")
    sub.add_parser("setup-link", help="print a one-time link for the first administrator to set up sign-in "
                                      "(only while the server has no users)")
    sub.add_parser("processors", help="list discovered processors")
    rr = sub.add_parser("rerun", help="re-run processor jobs (all stale/failed, or --processor NAME [--file ID])")
    rr.add_argument("--processor")
    rr.add_argument("--file", type=int)
    rr.add_argument("--all", action="store_true", help="also re-run jobs that are done")
    sub.add_parser("scan", help="queue processors for every existing file that has not been processed")
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn
        uvicorn.run("app.main:app_factory", factory=True, host=args.host, port=args.port,
                    proxy_headers=True, forwarded_allow_ips="*")
        return 0

    settings, sf = _env()
    from app.processors import runner
    from app.processors.registry import Registry
    from app.services import files as filesvc
    from app.storage import get_storage
    registry = Registry(settings.shipped_processors_dir, settings.user_processors_dir, settings.default_job_timeout)

    if args.cmd == "worker":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
        from app.processors.worker import Worker
        from app.services import logs
        logs.setup(settings, "worker")
        Worker(sf, get_storage(settings), settings, registry).run_forever()
    elif args.cmd == "create-vehicle":
        with sf() as db:
            v = db.scalar(select(Vehicle).where(Vehicle.name == args.name))
            if v is None:
                v = Vehicle(name=args.name)
                db.add(v)
                db.flush()
            plain = new_upload_token()
            db.add(UploadToken(vehicle_id=v.id, label=args.label, token_hash=hash_token(plain)))
            db.commit()
        print(f"Vehicle: {args.name}\nUpload token (shown once): {plain}")
    elif args.cmd == "create-token":
        with sf() as db:
            plain = new_upload_token()
            db.add(UploadToken(vehicle_id=None, label=args.label, token_hash=hash_token(plain)))
            db.commit()
        print(f"Upload token for any vehicle (shown once): {plain}")
    elif args.cmd == "revoke-token":
        with sf() as db:
            t = db.get(UploadToken, args.token_id)
            if t is None:
                print("no such token", file=sys.stderr)
                return 1
            t.revoked = True
            db.commit()
        print("revoked")
    elif args.cmd == "list-tokens":
        with sf() as db:
            for t in db.scalars(select(UploadToken)):
                print(f"{t.id}\t{t.vehicle.name if t.vehicle else '(any vehicle)'}\t{t.label}\t{'revoked' if t.revoked else 'active'}\t{t.last_used_at or 'never used'}")
    elif args.cmd == "oidc-reset":
        from app.services import signin
        with sf() as db:
            signin.clear(db)
        print("the saved sign-in settings are gone; the APCLOUD_OIDC_* environment settings apply again")
    elif args.cmd == "setup-link":
        from app import auth
        with sf() as db:
            token = auth.new_setup_token(db)  # a new link each time; the one before stops working
        if token is None:
            print("this server already has users: there is nothing to set up")
            return 1
        print(f"Open this link in a browser to set up sign-in and become the administrator:\n\n"
              f"    {settings.base_url.rstrip('/')}/setup/{token}\n")
    elif args.cmd == "processors":
        for p in registry.processors.values():
            print(f"{p.name}\t{p.job_class}\t{' '.join(p.match)}\t{p.hash[:10]}\t{p.source}")
        for d in sorted(registry.disabled):
            print(f"{d}\tdisabled")
    elif args.cmd == "rerun":
        n = 0
        with sf() as db:
            runner.mark_stale(db, registry)
            q = select(Job)
            if args.processor:
                q = q.where(Job.processor == args.processor)
            if args.file:
                q = q.where(Job.file_id == args.file)
            states = ("stale", "failed", "done") if (args.all or args.processor or args.file) else ("stale", "failed")
            for j in db.scalars(q.where(Job.state.in_(states))).all():
                n += bool(runner.rerun(db, j, registry))
        print(f"{n} job(s) queued")
    elif args.cmd == "scan":
        n = 0
        with sf() as db:
            for f in db.scalars(select(File)):
                n += len(filesvc.enqueue_jobs(db, f, registry, settings))
            db.commit()
        print(f"{n} job(s) queued")
    return 0


if __name__ == "__main__":
    sys.exit(main())
