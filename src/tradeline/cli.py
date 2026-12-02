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
    elif args.cmd == "init-db":
        from tradeline.core.db import apply_schemas

        apply_schemas()
        print("schema up to date")
    elif args.cmd == "worker":
        run_worker()
    elif args.cmd == "mcp":
        from tradeline.storeops.server import build_server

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


def run_worker() -> None:
    import redis

    from tradeline.api.main import QUEUED_SYSTEMS, build_queues
    from tradeline.core.db import apply_schemas, init_pool
    from tradeline.core.llm import ClaudeLLM
    from tradeline.core.settings import get_settings

    init_pool()
    apply_schemas()
    queues = build_queues(redis.Redis.from_url(get_settings().redis_url))
    handlers = {}
    for system in QUEUED_SYSTEMS:
        jobs = importlib.import_module(f"tradeline.{system}.jobs")
        handlers[jobs.STREAM] = jobs.handle
    llm = ClaudeLLM()
    consumer = f"{socket.gethostname()}-{os.getpid()}"
    logging.info("worker %s consuming %s", consumer, ", ".join(queues))
    while True:
        for stream, queue in queues.items():
            queue.work_once(consumer, lambda payload, s=stream: handlers[s](llm, payload), block_ms=500)


if __name__ == "__main__":
    sys.exit(main())
