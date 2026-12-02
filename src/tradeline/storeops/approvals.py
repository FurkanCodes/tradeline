"""Human approval for store writes: pending actions, confirmation tokens, policy, audit.

A write the model asks for is stored as a *pending action* (exact args plus a
human-readable preview). It executes only through ``execute``, which needs one of:

- an MCP elicitation the human accepted in their client (the server calls ``execute``
  itself, inside the same tool call), or
- a *confirmation token*: an HS256 JWT signed with ``settings.confirm_secret`` that
  binds the pending action id, the action name, a hash of the exact args and a short
  expiry. Only a human can mint one (``python -m tradeline.storeops approve <id>`` on a
  machine holding the secret, or the ``storeops:approve``-scoped HTTP route). The token
  passes through the model on its way back, which is fine: it authorizes that one
  change, once, and nothing else.

The secret is deliberately not the API's ``jwt_secret``, so no bearer token can ever
double as an approval. Policy (read-only mode, max inventory delta) is checked when the
action is requested *and* again when it executes, because a token can outlive a policy
change. Every executed write, and every rejected confirmation, lands in ``audit_log``.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
from psycopg.types.json import Jsonb

from tradeline.core.db import connect
from tradeline.core.llm import ToolError
from tradeline.core.settings import get_settings

TOKEN_AUDIENCE = "tradeline:storeops:confirm"  # noqa: S105 - a JWT audience, not a secret
WRITE_ACTIONS = ("adjust_inventory", "add_order_note", "hold_fulfillment", "release_fulfillment")


class OpsError(ToolError):
    """A refused or invalid store operation. Subclasses core ``ToolError`` so the agent loop
    hands the message back to the model instead of crashing."""


@dataclass(frozen=True)
class Policy:
    read_only: bool = False
    max_abs_delta: int = 100
    approval: Literal["elicit", "token"] = "elicit"
    pending_ttl: timedelta = timedelta(hours=24)
    token_ttl: timedelta = timedelta(minutes=15)

    @classmethod
    def from_env(cls) -> Policy:
        """``STOREOPS_APPROVAL=token`` disables elicitation, for clients that might auto-answer it."""
        approval = os.environ.get("STOREOPS_APPROVAL", "elicit")
        return cls(
            read_only=os.environ.get("STOREOPS_READ_ONLY", "0") == "1",
            max_abs_delta=int(os.environ.get("STOREOPS_MAX_DELTA", "100")),
            approval="token" if approval == "token" else "elicit",
        )

    def check(self, action: str, args: dict[str, Any]) -> None:
        if self.read_only:
            raise OpsError("store writes are disabled (STOREOPS_READ_ONLY=1)")
        if action == "adjust_inventory" and abs(args["delta"]) > self.max_abs_delta:
            raise OpsError(f"|delta| {abs(args['delta'])} exceeds the per-call limit of {self.max_abs_delta}; "
                           "large corrections need a stock count, not a chat request")


def args_digest(action: str, args: dict[str, Any]) -> str:
    canonical = json.dumps({"action": action, "args": args}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def create_pending(action: str, args: dict[str, Any], preview: str, requested_by: str, policy: Policy) -> dict:
    with connect() as conn:
        return conn.execute(
            """INSERT INTO storeops_pending_actions (expires_at, requested_by, action, args, preview)
               VALUES (%s, %s, %s, %s, %s) RETURNING id, action, args, preview, expires_at, status""",
            (datetime.now(UTC) + policy.pending_ttl, requested_by, action, Jsonb(args), preview),
        ).fetchone()


def get_pending(action_id: str) -> dict | None:
    with connect() as conn:
        return conn.execute("SELECT * FROM storeops_pending_actions WHERE id::text = %s", (action_id,)).fetchone()


def list_pending(limit: int = 50) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            "SELECT id, created_at, expires_at, requested_by, action, args, preview FROM storeops_pending_actions "
            "WHERE status = 'pending' AND expires_at > now() ORDER BY created_at DESC LIMIT %s", (limit,)).fetchall()


def issue_confirmation(action_id: str, approver: str, policy: Policy | None = None) -> str:
    """Mint a token approving exactly this pending action. Call only on a human's say-so."""
    policy = policy or Policy.from_env()
    row = get_pending(action_id)
    if row is None or row["status"] != "pending":
        raise OpsError(f"no pending action {action_id}")
    now = int(time.time())
    claims = {"aud": TOKEN_AUDIENCE, "sub": approver, "aid": str(row["id"]), "act": row["action"],
              "dig": args_digest(row["action"], row["args"]), "iat": now,
              "exp": now + int(policy.token_ttl.total_seconds())}
    return jwt.encode(claims, get_settings().confirm_secret, algorithm="HS256")


def verify_confirmation(action_id: str, token: str) -> tuple[dict, str]:
    """Return (pending row, approver) if ``token`` approves this exact, still-pending action."""
    try:
        claims = jwt.decode(token, get_settings().confirm_secret, algorithms=["HS256"], audience=TOKEN_AUDIENCE,
                            options={"require": ["exp", "iat", "sub", "aid", "act", "dig"]})
    except jwt.ExpiredSignatureError:
        raise OpsError("confirmation token has expired; ask the human to approve again") from None
    except jwt.PyJWTError:
        raise OpsError("confirmation token is not valid") from None
    row = get_pending(action_id)
    if row is None or claims["aid"] != str(row["id"]):
        raise OpsError("confirmation token was issued for a different action")
    if claims["act"] != row["action"] or claims["dig"] != args_digest(row["action"], row["args"]):
        raise OpsError("confirmation token does not match this action's arguments")
    return row, claims["sub"]


def audit(actor: str, action: str, detail: dict[str, Any]) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('storeops', %s, %s, %s)",
                     (actor, action, Jsonb(detail)))


def claim(action_id: str) -> dict:
    """Atomically move a pending action to 'executing' so an approval can be used once."""
    with connect() as conn:
        row = conn.execute(
            "UPDATE storeops_pending_actions SET status = 'executing' "
            "WHERE id::text = %s AND status = 'pending' AND expires_at > now() RETURNING *", (action_id,)).fetchone()
    if row is None:
        raise OpsError(f"action {action_id} is not pending (already executed, failed or expired)")
    return row


def finish(row: dict, approver: str, via: str, status: str, result: dict[str, Any]) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE storeops_pending_actions SET status = %s, decided_by = %s, decided_at = now(), result = %s "
            "WHERE id = %s", (status, approver, Jsonb(result), row["id"]))
        conn.execute(
            "INSERT INTO audit_log (system, actor, action, detail) VALUES ('storeops', %s, %s, %s)",
            (approver, row["action"] if status == "executed" else f"{row['action']}.failed",
             Jsonb({"action_id": str(row["id"]), "args": row["args"], "requested_by": row["requested_by"],
                    "via": via, "result": result})))


def reject(action_id: str, actor: str) -> bool:
    """Decline a pending action; it can no longer be approved."""
    with connect() as conn:
        row = conn.execute(
            "UPDATE storeops_pending_actions SET status = 'rejected', decided_by = %s, decided_at = now() "
            "WHERE id::text = %s AND status = 'pending' RETURNING *", (actor, action_id)).fetchone()
        if row is not None:
            conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('storeops', %s, %s, %s)",
                         (actor, f"{row['action']}.rejected", Jsonb({"action_id": action_id, "args": row["args"]})))
    return row is not None


def recent_decisions(limit: int = 20) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            "SELECT id, created_at, requested_by, action, args, preview, status, decided_by, decided_at, result "
            "FROM storeops_pending_actions WHERE status <> 'pending' ORDER BY decided_at DESC NULLS LAST LIMIT %s",
            (limit,)).fetchall()
