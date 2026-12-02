"""Console API: sign-in, first-run setup, API keys and settings, users, overview, samples.

First run: while no user exists, the server prints a one-time setup code to its log. Whoever
creates the first admin must enter it, so a freshly exposed server cannot be claimed by the
first stranger to load the page.
"""

from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from tradeline.core import accounts, credentials
from tradeline.core.auth import current_user, end_session, require, start_session
from tradeline.core.db import connect

log = logging.getLogger("tradeline.setup")
router = APIRouter(prefix="/api", tags=["console"])
EVALS = Path(__file__).resolve().parents[3] / "evals"
_EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


# ---- first-run setup code ---------------------------------------------------------------

def init_setup_code(app) -> None:
    """If nobody can sign in yet, create a setup code and print it to the log."""
    app.state.setup_code = None
    if accounts.count_users():
        return
    code = os.environ.get("TRADELINE_SETUP_CODE") or "-".join(secrets.token_hex(2).upper() for _ in range(3))
    app.state.setup_code = code
    bar = "=" * 64
    log.warning("\n%s\n  Tradeline first-run setup code: %s\n  Open the console and enter it to create the admin "
                "account.\n%s", bar, code, bar)


# ---- sign-in rate limit -----------------------------------------------------------------

class _Limiter:
    """At most ``limit`` failed sign-ins per key in ``window`` seconds (per process)."""

    def __init__(self, limit: int = 8, window: float = 900) -> None:
        self.limit, self.window = limit, window
        self.failures: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def _trim(self, key: str, now: float) -> deque[float]:
        q = self.failures[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        with self.lock:
            return len(self._trim(key, time.monotonic())) >= self.limit

    def fail(self, key: str) -> None:
        with self.lock:
            self._trim(key, time.monotonic()).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self.lock:
            self.failures.pop(key, None)


limiter = _Limiter()


# ---- auth -------------------------------------------------------------------------------

class SetupIn(BaseModel):
    setup_code: str = Field(max_length=64)
    email: str = Field(pattern=_EMAIL, max_length=254)
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(max_length=256)


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)


class PasswordIn(BaseModel):
    current: str = Field(max_length=256)
    new: str = Field(max_length=256)


def _me(claims: dict) -> dict[str, Any]:
    user = claims.get("user") or {"email": claims["sub"], "name": claims["sub"], "role": "token"}
    return {"user": {k: user.get(k) for k in ("id", "email", "name", "role")}, "scopes": claims["scopes"]}


@router.get("/auth/state")
def auth_state(request: Request) -> dict[str, Any]:
    needs_setup = request.app.state.setup_code is not None and accounts.count_users() == 0
    return {"needs_setup": needs_setup}


@router.post("/auth/setup")
def setup(body: SetupIn, request: Request, response: Response) -> dict[str, Any]:
    code = request.app.state.setup_code
    key = f"setup:{request.client.host if request.client else '?'}"
    if code is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "setup is already done; sign in instead")
    if limiter.blocked(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many attempts; wait 15 minutes")
    if not hmac.compare_digest(body.setup_code.strip().upper(), code.upper()):
        limiter.fail(key)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "that setup code is not right; check the server log")
    try:
        user = accounts.create_first_admin(body.email, body.name, body.password)
    except accounts.AccountError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    request.app.state.setup_code = None
    start_session(response, request, {**user, "session_version": 1})
    return {"user": user}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response) -> dict[str, Any]:
    key = f"{request.client.host if request.client else '?'}:{body.email.strip().lower()}"
    if limiter.blocked(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many failed sign-ins; wait 15 minutes")
    user = accounts.authenticate(body.email, body.password)
    if user is None:
        limiter.fail(key)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "email or password is wrong")
    limiter.reset(key)
    start_session(response, request, user)
    return {"user": {k: user[k] for k in ("id", "email", "name", "role")}}


@router.post("/auth/logout")
def logout(response: Response) -> dict[str, bool]:
    end_session(response)
    return {"ok": True}


@router.get("/auth/me")
def me(claims: Annotated[dict, Depends(current_user)]) -> dict[str, Any]:
    return _me(claims)


@router.post("/auth/password")
def password(body: PasswordIn, request: Request, response: Response,
             claims: Annotated[dict, Depends(current_user)]) -> dict[str, bool]:
    if "user" not in claims:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "API tokens have no password")
    try:
        accounts.change_password(claims["user"]["id"], body.current, body.new)
    except accounts.AccountError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    start_session(response, request, accounts.get_user(claims["user"]["id"]))  # keep this session signed in
    return {"ok": True}


# ---- API keys and settings ------------------------------------------------------------------

class CredentialIn(BaseModel):
    value: str = Field(max_length=500)


class TestIn(BaseModel):
    value: str | None = Field(default=None, max_length=500)


class ConfigIn(BaseModel):
    value: str = Field(max_length=200)


@router.get("/settings")
def get_settings_view(_: Annotated[dict, Depends(current_user)]) -> dict[str, Any]:
    return {"credentials": [credentials.describe_credential(n) for n in credentials.CREDENTIALS],
            "config": credentials.describe_config()}


@router.put("/settings/credentials/{name}")
def put_credential(name: str, body: CredentialIn,
                   claims: Annotated[dict, Depends(require("settings:write"))]) -> dict[str, Any]:
    try:
        return credentials.set_credential(name, body.value, claims["sub"])
    except credentials.CredentialError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


@router.delete("/settings/credentials/{name}")
def delete_credential(name: str, claims: Annotated[dict, Depends(require("settings:write"))]) -> dict[str, Any]:
    try:
        credentials.delete_credential(name, claims["sub"])
        return credentials.describe_credential(name)
    except credentials.CredentialError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None


@router.post("/settings/credentials/anthropic_api_key/test")
async def test_anthropic(body: TestIn, _: Annotated[dict, Depends(require("settings:write"))]) -> dict[str, Any]:
    try:
        return await run_in_threadpool(credentials.test_anthropic_key, body.value or None)
    except credentials.CredentialError as exc:
        return {"ok": False, "message": str(exc)}


@router.put("/settings/config/{key}")
def put_config(key: str, body: ConfigIn, claims: Annotated[dict, Depends(require("settings:write"))]) -> dict:
    try:
        credentials.set_config(key, body.value, claims["sub"])
    except credentials.CredentialError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return {"config": credentials.describe_config()}


# ---- users -------------------------------------------------------------------------------------

class UserIn(BaseModel):
    email: str = Field(pattern=_EMAIL, max_length=254)
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(max_length=256)
    role: str = "member"


@router.get("/users")
def users(_: Annotated[dict, Depends(require("users:write"))]) -> list[dict]:
    return accounts.list_users()


@router.post("/users", status_code=status.HTTP_201_CREATED)
def add_user(body: UserIn, claims: Annotated[dict, Depends(require("users:write"))]) -> dict:
    try:
        return accounts.create_user(body.email, body.name, body.password, body.role, claims["sub"])
    except accounts.AccountError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


@router.delete("/users/{user_id}")
def remove_user(user_id: int, claims: Annotated[dict, Depends(require("users:write"))]) -> dict:
    actor_id = (claims.get("user") or {}).get("id", -1)
    try:
        accounts.delete_user(user_id, actor_id, claims["sub"])
    except accounts.AccountError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return {"ok": True}


# ---- overview ----------------------------------------------------------------------------------

@router.get("/overview")
def overview(_: Annotated[dict, Depends(current_user)]) -> dict[str, Any]:
    with connect() as conn:
        one = lambda sql: conn.execute(sql).fetchone()["n"]  # noqa: E731
        counts = {
            "catalog_review": one("SELECT count(*) AS n FROM catalog_products WHERE status = 'needs_review'"),
            "catalog_running": one("SELECT count(*) AS n FROM catalog_jobs WHERE status IN ('queued', 'running')"),
            "catalog_approved": one("SELECT count(*) AS n FROM catalog_products WHERE status = 'approved'"),
            "rfq_review": one("SELECT count(*) AS n FROM rfq_quotes WHERE status IN ('needs_review', 'draft')"),
            "rfq_running": one("SELECT count(*) AS n FROM rfq_requests WHERE status IN ('queued', 'processing')"),
            "leads_hot": one("SELECT count(*) AS n FROM leads WHERE tier = 'A' AND status = 'ready'"),
            "leads_review": one("SELECT count(*) AS n FROM leads WHERE status = 'needs_review'"),
            "leads_running": one("SELECT count(*) AS n FROM leads WHERE status = 'queued'"),
            "storeops_pending": one("SELECT count(*) AS n FROM storeops_pending_actions "
                                    "WHERE status = 'pending' AND expires_at > now()"),
        }
        spend = conn.execute(
            """SELECT coalesce(sum((usage->>'cost_usd')::numeric), 0) AS usd FROM (
                   SELECT usage FROM catalog_jobs UNION ALL SELECT usage FROM rfq_quotes
                   UNION ALL SELECT usage FROM leads) u WHERE usage ? 'cost_usd'""").fetchone()["usd"]
        activity = conn.execute(
            "SELECT at, system, actor, action FROM audit_log ORDER BY at DESC LIMIT 12").fetchall()
    key = credentials.describe_credential("anthropic_api_key")
    return {"counts": counts, "spend_usd": float(spend), "activity": activity,
            "ai_ready": key["configured"], "model": credentials.get_config("model")}


# ---- sample data for trying each system -----------------------------------------------------------

def _cases(system: str) -> list[dict]:
    return json.loads((EVALS / system / "cases.json").read_text("utf-8"))["cases"]


@router.get("/samples/catalog.csv", response_class=PlainTextResponse)
def sample_catalog(_: Annotated[dict, Depends(current_user)]) -> str:
    wanted = ("bv-01", "bv-03", "hf-02", "br-01", "br-05", "fs-01", "fs-04", "mt-01", "mt-02", "unk-01")
    rows = [c["row"] for c in _cases("catalog") if c["id"] in wanted]
    cols = ["supplier_sku", "title", "description", "category_hint"]
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


@router.get("/samples/rfq")
def sample_rfqs(_: Annotated[dict, Depends(current_user)]) -> list[dict]:
    wanted = ("clean-list", "messy-prose", "competitor-cross-ref", "pack-uom", "prompt-injection", "not-in-catalog")
    return [{"id": c["id"], **{k: c["email"].get(k, "") for k in ("sender", "subject", "body")}}
            for c in _cases("rfq") if c["id"] in wanted]


@router.get("/samples/leads.csv", response_class=PlainTextResponse)
def sample_leads(_: Annotated[dict, Depends(current_user)]) -> str:
    wanted = ("a-valve-distributor", "a-hydraulics-growth", "b-pump-manufacturer-next-year", "c-tiny-welding-shop",
              "d-b2c-candles", "d-seo-agency-pitch", "inj-lead-message")
    cols = ["name", "email", "company", "website", "phone", "message"]
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(c["lead"] for c in _cases("leads") if c["id"] in wanted)
    return out.getvalue()


# ---- the company workspace -------------------------------------------------------------------------

@router.get("/workspace")
def get_workspace(_: Annotated[dict, Depends(current_user)]) -> dict[str, Any]:
    from tradeline.core import workspace

    return {"workspace": workspace.load().model_dump(), "configured": workspace.is_configured(),
            "template": workspace.TEMPLATE.model_dump(),
            "common_disqualifiers": [d.model_dump() for d in workspace.COMMON_DISQUALIFIERS]}


@router.put("/workspace/{part}")
def put_workspace(part: str, body: Annotated[Any, Body()],
                  claims: Annotated[dict, Depends(require("settings:write"))]) -> dict[str, Any]:
    from pydantic import ValidationError

    from tradeline.core import workspace

    try:
        ws = workspace.patch(part, body, claims["sub"])
    except ValidationError as exc:
        msg = "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()[:5])
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, msg) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return {"workspace": ws.model_dump(), "configured": True}


# ---- email ---------------------------------------------------------------------------------------------

@router.post("/settings/email/test/{kind}")
async def test_email(kind: str, _: Annotated[dict, Depends(require("settings:write"))]) -> dict[str, Any]:
    from tradeline.core import mail

    if kind not in ("smtp", "imap"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "kind must be smtp or imap")
    return await run_in_threadpool(mail.test_smtp if kind == "smtp" else mail.test_imap)


# ---- setup checklist -----------------------------------------------------------------------------------

@router.get("/setup")
def setup_status(_: Annotated[dict, Depends(current_user)]) -> dict[str, Any]:
    from tradeline.core import mail, workspace

    with connect() as conn:
        n = lambda sql: conn.execute(sql).fetchone()["n"]  # noqa: E731
        products = n("SELECT count(*) AS n FROM rfq_products")
        customers = n("SELECT count(*) AS n FROM rfq_customers")
    configured = workspace.is_configured()
    ws = workspace.load()
    steps = [
        {"key": "ai", "label": "Add your Anthropic API key", "to": "settings",
         "done": credentials.describe_credential("anthropic_api_key")["configured"]},
        {"key": "company", "label": "Describe your company", "to": "settings/company", "done": configured},
        {"key": "product_types", "label": "Define your product types and specs", "to": "settings/products",
         "done": configured and "product_types" in ws.reviewed and len(ws.product_types) > 0,
         "detail": f"{len(ws.product_types)} product types"},
        {"key": "catalog", "label": "Import your product catalog and price list (for quoting)", "to": "products",
         "done": products > 0, "detail": f"{products} products, {customers} customer accounts"},
        {"key": "leads", "label": "Say what a good lead looks like", "to": "settings/leads",
         "done": configured and "leads" in ws.reviewed},
        {"key": "smtp", "label": "Connect email for sending quotes and replies", "to": "settings/email",
         "done": mail.smtp_settings() is not None},
        {"key": "imap", "label": "Read RFQs from your inbox (optional)", "to": "settings/email", "optional": True,
         "done": mail.imap_settings() is not None and credentials.get_config("rfq_inbox_enabled") == "on"},
        {"key": "shopify", "label": "Connect your Shopify store (optional)", "to": "settings", "optional": True,
         "done": bool(credentials.get_config("shopify_shop")) and credentials.describe_credential(
             "shopify_access_token")["configured"]},
    ]
    required = [s for s in steps if not s.get("optional")]
    return {"steps": steps, "done": sum(s["done"] for s in required), "total": len(required)}


@router.post("/setup/sample-data")
def load_sample_data(claims: Annotated[dict, Depends(require("settings:write"))]) -> dict[str, Any]:
    """Load the sample industrial-distributor setup: profile, product types, 64-SKU catalog with
    customer tiers, and the demo store. For trying Tradeline before using your own data."""
    from tradeline.core import workspace
    from tradeline.rfq.catalog import seed_catalog
    from tradeline.storeops.store import seed_demo

    workspace.save(workspace.TEMPLATE.model_copy(update={"reviewed": list(workspace.PARTS)}), claims["sub"])
    products = seed_catalog()
    seed_demo()
    credentials.invalidate()
    return {"products": products, "workspace": "template"}
