"""The HTTP API and web console: one FastAPI app serving every system's routes and the UI."""

from __future__ import annotations

import importlib
import logging
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

import redis
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from tradeline.core.db import apply_schemas, connect, init_pool
from tradeline.core.queue import Queue
from tradeline.core.settings import get_settings

ROUTED_SYSTEMS = ("catalog", "rfq", "leads", "storeops")
QUEUED_SYSTEMS = ("catalog", "rfq", "leads")
STATIC = Path(__file__).resolve().parents[1] / "web" / "static"
log = logging.getLogger("tradeline.api")

# On Windows, Python reads MIME types from the registry, which often maps .js to text/plain;
# browsers then refuse to run the console's module scripts. Pin the types the console uses.
for _type, _ext in (("text/javascript", ".js"), ("text/css", ".css"), ("image/svg+xml", ".svg")):
    mimetypes.add_type(_type, _ext)

# The console loads nothing from other origins and runs no inline script.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


NOT_BUILT = """<!DOCTYPE html><meta charset="utf-8"><title>Tradeline</title>
<body style="font:15px system-ui;max-width:560px;margin:60px auto;line-height:1.5">
<h1>The console isn't built yet</h1>
<p>Build it once with <code>cd frontend &amp;&amp; npm install &amp;&amp; npm run build</code>, then reload.
Or use <code>docker compose up --build</code>, which builds it for you. The API itself is running:
see <a href="/docs">/docs</a>.</p></body>"""


def build_queues(client: redis.Redis) -> dict[str, Queue]:
    queues = {}
    for system in QUEUED_SYSTEMS:
        jobs = importlib.import_module(f"tradeline.{system}.jobs")
        queues[jobs.STREAM] = Queue(client, jobs.STREAM)
    return queues


def seed_demo_data() -> None:
    """Give a fresh install something to work with: the sample product catalog for RFQ
    matching and the demo store for store ops. Skipped when either already has data."""
    with connect() as conn:
        has_products = conn.execute("SELECT 1 FROM rfq_products LIMIT 1").fetchone()
        has_store = conn.execute("SELECT 1 FROM storeops_products LIMIT 1").fetchone()
    if not has_products:
        from tradeline.rfq.catalog import seed_catalog

        log.info("seeded %s sample products for RFQ matching", seed_catalog())
    if not has_store:
        from tradeline.storeops.store import seed_demo

        seed_demo()
        log.info("seeded the demo store for store ops")


def create_app(*, redis_client: redis.Redis | None = None, database_url: str | None = None) -> FastAPI:
    from tradeline.web.routes import init_setup_code
    from tradeline.web.routes import router as console_router

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_pool(database_url)
        apply_schemas()
        if get_settings().demo_data:
            seed_demo_data()
        init_setup_code(app)
        client = redis_client or redis.Redis.from_url(get_settings().redis_url)
        app.state.redis = client
        app.state.queues = build_queues(client)
        yield

    app = FastAPI(title="Tradeline", version="0.2.0", lifespan=lifespan,
                  description="Claude-powered systems for B2B eCommerce operations.")
    app.include_router(console_router)
    for system in ROUTED_SYSTEMS:
        app.include_router(importlib.import_module(f"tradeline.{system}.routes").router)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if not request.url.path.startswith(("/docs", "/redoc")):  # Swagger UI loads its assets from a CDN
            response.headers.setdefault("Content-Security-Policy", CSP)
            response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict:
        with connect() as conn:
            conn.execute("SELECT 1")
        app.state.redis.ping()
        return {"ok": True}

    if (STATIC / "index.html").exists():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False, response_model=None)
    def console() -> FileResponse | HTMLResponse:
        index = STATIC / "index.html"
        if not index.exists():  # running from source without building the React console
            return HTMLResponse(NOT_BUILT, status_code=503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app
