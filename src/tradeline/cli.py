"""Command line: tradeline serve | worker | mcp | init-db | token | eval."""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import socket
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tradeline")
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the HTTP API")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)

    sub.add_parser("worker", help="process queued catalog, RFQ and lead jobs")

    d = sub.add_parser("dev", help="run everything in one process, no Docker: embedded Postgres, in-memory "
                                   "queue, API, console and a worker")
    d.add_argument("--port", type=int, default=8000)
    d.add_argument("--no-browser", action="store_true")
    sub.add_parser("init-db", help="create or update database tables")

    m = sub.add_parser("mcp", help="run the store-ops MCP server")
    m.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")

    t = sub.add_parser("token", help="issue an API token (development)")
    t.add_argument("subject")
    t.add_argument("scopes", nargs="+")

    e = sub.add_parser("eval", help="run a system's eval set against Claude")
    e.add_argument("system", choices=["catalog", "rfq", "storeops", "leads"])
    e.add_argument("--limit", type=int)
    e.add_argument("--workers", type=int, default=4)
    e.add_argument("--embedded-db", action="store_true",
                   help="start a throwaway local Postgres (pgserver) for evals that need one")

    sub.add_parser("seed-rfq", help="load the sample RFQ catalog and customers")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    if args.cmd == "serve":
        import uvicorn

        from tradeline.api.main import create_app

        uvicorn.run(create_app(), host=args.host, port=args.port)
    elif args.cmd == "dev":
        run_dev(args.port, open_browser=not args.no_browser)
    elif args.cmd == "init-db":
        from tradeline.core.db import apply_schemas

        apply_schemas()
        print("schema up to date")
    elif args.cmd == "worker":
        run_worker()
    elif args.cmd == "mcp":
        from tradeline.core.db import apply_schemas
        from tradeline.storeops.server import build_server

        apply_schemas()
        build_server().run(transport=args.transport)
    elif args.cmd == "token":
        from tradeline.core.auth import issue_token

        print(issue_token(args.subject, args.scopes))
    elif args.cmd == "eval":
        from tradeline.core.db import apply_schemas, init_pool
        from tradeline.core.evals import run_eval
        from tradeline.core.llm import ClaudeLLM

        if args.system == "storeops":  # the agent works against the seeded demo store
            if args.embedded_db:
                import tempfile

                import pgserver

                init_pool(pgserver.get_server(tempfile.mkdtemp(prefix="tl-eval-"), cleanup_mode="stop").get_uri())
            else:
                init_pool()
            apply_schemas()
        spec = importlib.import_module(f"tradeline.{args.system}.evalspec").build()
        report = run_eval(spec, ClaudeLLM(), limit=args.limit, workers=args.workers)
        print(json.dumps({k: report[k] for k in ("eval", "model", "cases", "passed", "errors",
                                                 "metrics", "usage", "cost_per_case_usd")}, indent=2))
    elif args.cmd == "seed-rfq":
        from tradeline.core.db import apply_schemas
        from tradeline.rfq.catalog import seed_catalog

        apply_schemas()
        print(f"seeded {seed_catalog()} products")
    return 0


def run_dev(port: int, open_browser: bool = True) -> None:
    """One process for trying Tradeline on a laptop without Docker.

    Postgres runs embedded (pgserver) with its data in ``.tradeline/pgdata``, so work survives
    restarts. The queue is in memory, so jobs still queued when you stop are dropped.
    """
    import threading
    import webbrowser

    try:
        import fakeredis
        import pgserver
    except ImportError:
        sys.exit("tradeline dev needs the dev dependencies: run `uv sync` (Python 3.12), or use docker compose up")
    import uvicorn

    from tradeline.api.main import STATIC, create_app
    from tradeline.core.secrets import data_dir

    pgdata = data_dir() / "pgdata"
    pgdata.mkdir(parents=True, exist_ok=True)
    url = _embedded_postgres(pgserver, pgdata)
    os.environ["DATABASE_URL"] = url
    client = fakeredis.FakeRedis()
    app = create_app(redis_client=client, database_url=url)
    stop = threading.Event()
    threading.Thread(target=run_worker, kwargs={"stop": stop, "redis_client": client}, daemon=True,
                     name="worker").start()
    address = f"http://127.0.0.1:{port}"
    print(f"\n  Tradeline console: {address}\n  Data: {data_dir()}\n")
    if not (STATIC / "index.html").exists():
        print("  The React console isn't built yet: cd frontend && npm install && npm run build\n")
    if open_browser:
        threading.Timer(2.0, webbrowser.open, (address,)).start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=port)
    finally:
        stop.set()


def _embedded_postgres(pgserver, pgdata) -> str:
    """Start (or reuse) the embedded Postgres and make sure it answers. If a previous run was
    force-quit, its server can be left half shut down; stop it cleanly and start a fresh one."""
    import subprocess
    import time
    from pathlib import Path

    import psycopg

    for attempt in range(3):
        url = pgserver.get_server(str(pgdata), cleanup_mode="stop").get_uri()
        try:
            psycopg.connect(url, connect_timeout=5).close()
            return url
        except psycopg.OperationalError:
            logging.warning("embedded Postgres did not answer (attempt %s); restarting it", attempt + 1)
            pg_ctl = Path(pgserver.__file__).parent / "pginstall" / "bin" / "pg_ctl"
            argv = [str(pg_ctl), "-D", str(pgdata), "stop", "-m", "fast"]  # fixed argv, bundled pg_ctl
            subprocess.run(argv, capture_output=True, check=False, timeout=60)  # noqa: S603
            time.sleep(2)
    sys.exit(f"could not start the embedded Postgres in {pgdata}; delete that folder to start fresh")


def run_worker(stop=None, redis_client=None) -> None:
    """Consume every system's queue. Each job gets a fresh Claude client built from the key and
    model currently set (console or env), so a new or rotated key applies without a restart and
    each job's cost is metered on its own. With no key set, jobs wait in the queue."""
    import time

    import redis

    from tradeline.api.main import QUEUED_SYSTEMS, build_queues
    from tradeline.core.credentials import make_llm
    from tradeline.core.settings import get_settings

    if redis_client is None:
        from tradeline.core.db import apply_schemas, init_pool

        init_pool()
        apply_schemas()
    queues = build_queues(redis_client or redis.Redis.from_url(get_settings().redis_url))
    handlers = {}
    for system in QUEUED_SYSTEMS:
        jobs = importlib.import_module(f"tradeline.{system}.jobs")
        handlers[jobs.STREAM] = jobs.handle
    consumer = f"{socket.gethostname()}-{os.getpid()}"
    logging.info("worker %s consuming %s", consumer, ", ".join(queues))
    waiting_logged = False
    from tradeline.rfq import inbox  # RFQs by email
    from tradeline.rfq.store import STREAM as RFQ_STREAM

    inbox_poll_seconds = 60
    next_inbox_poll = 0.0  # RFQs by email: check the inbox about once a minute, between jobs
    while stop is None or not stop.is_set():
        if time.monotonic() >= next_inbox_poll:
            next_inbox_poll = time.monotonic() + inbox_poll_seconds
            try:
                inbox.poll_once(queues[RFQ_STREAM])
            except Exception:  # noqa: BLE001 - a mail server outage must not stop job processing
                logging.exception("RFQ inbox poll failed; retrying in %ss", inbox_poll_seconds)
        try:
            if make_llm() is None:
                if not waiting_logged:
                    logging.warning("no Anthropic API key yet: add one in the console (Settings) or set "
                                    "ANTHROPIC_API_KEY; queued jobs will wait")
                    waiting_logged = True
                time.sleep(2)
                continue
            waiting_logged = False
            handled = 0
            for stream, queue in queues.items():
                handled += queue.work_once(consumer, lambda payload, s=stream: handlers[s](make_llm(), payload),
                                           block_ms=500)
            if not handled and redis_client is not None:
                time.sleep(0.5)  # in-process Redis (dev mode) may not block, so don't spin
        except Exception:  # noqa: BLE001 - the database or Redis may be starting up; keep the worker alive
            logging.exception("worker loop error; retrying in 2s")
            time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
