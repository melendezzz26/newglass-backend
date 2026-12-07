"""Explicitly gated Heroku entry point; laboratory tests inject a local formation adapter."""
import argparse
import json
import logging
import os
from pathlib import Path
import signal
from threading import Event

from sqlalchemy import create_engine, make_url
from sqlalchemy.pool import NullPool

from .autoscale_controller import Controller
from .autoscale_heroku import HerokuFormation
from .autoscale_policy import Bounds, Formation, Web
from .autoscale_postgres import PostgresScaleState


def load_sample(path):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None, None
        web = Web(**{field: raw[field] for field in Web.__dataclass_fields__ if field in raw})
        return web, raw
    except (OSError, ValueError, TypeError, KeyError):
        return None, None


def sample(path):
    return load_sample(path)[0]


def load_runtime(path):
    if path is None:
        return []
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return [{name: row[name] for name in ("axis", "lane", "rss_bytes", "load_1m", "r14", "r15", "restarts")
                 if name in row} for row in raw if row["axis"] in ("web", "worker")]
    except (OSError, ValueError, TypeError, KeyError):
        return []


def staging_engine():
    url = make_url(os.environ["AUTOSCALE_STAGING_DATABASE_URL"])
    if (url.drivername != "postgresql+psycopg"
            or url.host != "aws-1-us-east-1.pooler.supabase.com" or url.port != 5432
            or url.database != "postgres" or not (url.username or "").endswith(".goefkxmbmosfrjkrmplj")
            or url.query.get("sslmode") != "verify-full" or not url.query.get("sslrootcert")
            or set(url.query) - {"sslmode", "sslrootcert", "connect_timeout"}
            or any(os.environ.get(name) for name in ("PGHOSTADDR", "PGSERVICE"))):
        raise ValueError("Unverified Staging Session Pooler target")
    return create_engine(url, poolclass=NullPool, connect_args={"gssencmode": "disable", "connect_timeout": 5})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--inspect", action="store_true", help="Read observations without changing capacity")
    parser.add_argument("--apply-heroku-staging", action="store_true")
    parser.add_argument("--samples", required=True)
    parser.add_argument("--dyno-runtime-json", help="Optional measured process samples from Heroku runtime logs")
    parser.add_argument("--web-min", type=int, default=1)
    parser.add_argument("--web-max", type=int, default=2)
    parser.add_argument("--workers-min", type=int, default=1)
    parser.add_argument("--workers-max", type=int, default=4)
    parser.add_argument("--monthly-budget", type=int, default=125)
    parser.add_argument("--postgres-connections", type=int, default=25)
    parser.add_argument("--cooldown-seconds", type=int, default=120)
    parser.add_argument("--down-seconds", type=int, default=600)
    parser.add_argument("--high-samples", type=int, default=3)
    parser.add_argument("--oldest-seconds", type=int, default=20)
    parser.add_argument("--waiting-threshold", type=int, default=2)
    parser.add_argument("--web-p95-ms", type=int, default=400)
    parser.add_argument("--web-rps", type=float, default=5)
    parser.add_argument("--web-min-samples", type=int, default=20)
    args = parser.parse_args()
    if args.inspect == args.apply_heroku_staging:
        parser.error("Choose exactly one mode")
    if args.apply_heroku_staging and os.getenv("NEWGLASS_AUTOSCALING_APPROVAL") != "enabled-for-newglass-api-staging":
        parser.error("This deployment has no autoscaling authorization")
    bounds = Bounds(minimum=Formation(args.web_min, args.workers_min), maximum=Formation(args.web_max, args.workers_max),
                    budget_usd=args.monthly_budget, connection_limit=args.postgres_connections,
                    cooldown_seconds=args.cooldown_seconds, down_seconds=args.down_seconds,
                    high_samples=args.high_samples, oldest_seconds=args.oldest_seconds,
                    waiting_threshold=args.waiting_threshold, web_p95_ms=args.web_p95_ms,
                    web_rps=args.web_rps, web_min_samples=args.web_min_samples)
    provider = HerokuFormation(os.environ["AUTOSCALE_HEROKU_APP_ID"], os.environ["AUTOSCALE_HEROKU_TOKEN"])
    engine = staging_engine()
    stopping = Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stopping.set())
    try:
        controller = Controller(PostgresScaleState(engine), provider, bounds)
        while not stopping.is_set():
            try:
                signal_value, raw = load_sample(args.samples)
                snapshot = controller.tick(signal_value, fixed=args.inspect)
                if snapshot:
                    if raw is not None and signal_value.recent(snapshot["at"]):
                        snapshot["load"] = {key: raw[key] for key in ("users", "rps", "total_errors", "error_ratio", "roles")
                                            if key in raw}
                    snapshot["dynos"] = load_runtime(args.dyno_runtime_json)
                    print(json.dumps(snapshot, allow_nan=False), flush=True)
            except Exception as error:
                logging.warning("autoscaling_deferred %s", type(error).__name__)
            stopping.wait(5)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
