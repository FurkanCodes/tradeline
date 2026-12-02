"""Console users: scrypt password hashes, roles, and the scopes each role gets."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from typing import Any

from psycopg.types.json import Jsonb

from tradeline.core.db import connect

SYSTEM_SCOPES = (
    "catalog:read", "catalog:write", "catalog:review",
    "rfq:read", "rfq:write", "rfq:review",
    "leads:read", "leads:write",
    "storeops:read", "storeops:write",
)
ADMIN_SCOPES = (*SYSTEM_SCOPES, "settings:write", "users:write")
ROLES = ("admin", "member")
MIN_PASSWORD = 10

_N, _R, _P = 2**14, 8, 1
_SETUP_LOCK = 7_204_311  # pg advisory lock id: only one first-admin setup can run


class AccountError(ValueError):
    """A request about accounts that cannot be done (shown to the person as is)."""


def scopes_for(role: str) -> list[str]:
    return list(ADMIN_SCOPES if role == "admin" else SYSTEM_SCOPES)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b64 = base64.b64encode
    return f"scrypt${_N}${_R}${_P}${b64(salt).decode()}${b64(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r),
                                p=int(p), dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"password must be at least {MIN_PASSWORD} characters")
    if len(password) > 256:
        raise AccountError("password is too long")


def _public(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in ("id", "email", "name", "role", "created_at", "last_login_at") if k in row}


def count_users() -> int:
    with connect() as conn:
        return conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"]


def _audit(conn, actor: str, action: str, detail: dict[str, Any]) -> None:
    conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('core', %s, %s, %s)",
                 (actor, action, Jsonb(detail)))


def create_first_admin(email: str, name: str, password: str) -> dict[str, Any]:
    """Create the first admin. Fails if any user exists, even under concurrent requests."""
    _check_password(password)
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SETUP_LOCK,))
        if conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"]:
            raise AccountError("setup is already done; sign in instead")
        row = conn.execute(
            "INSERT INTO users (email, name, password_hash, role, last_login_at) VALUES (%s, %s, %s, 'admin', now()) "
            "RETURNING *",
            (email.strip().lower(), name.strip(), hash_password(password))).fetchone()
        _audit(conn, row["email"], "user.setup", {"user_id": row["id"]})
    return _public(row)


def create_user(email: str, name: str, password: str, role: str, actor: str) -> dict[str, Any]:
    if role not in ROLES:
        raise AccountError(f"role must be one of {', '.join(ROLES)}")
    _check_password(password)
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO users (email, name, password_hash, role) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (email) DO NOTHING RETURNING *",
            (email.strip().lower(), name.strip(), hash_password(password), role)).fetchone()
        if row is None:
            raise AccountError("a user with that email already exists")
        _audit(conn, actor, "user.create", {"user_id": row["id"], "email": row["email"], "role": role})
    return _public(row)


def authenticate(email: str, password: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = %s", (email.strip().lower(),)).fetchone()
        if row is None:
            verify_password(password, _DUMMY_HASH)  # same work either way: no user enumeration by timing
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        conn.execute("UPDATE users SET last_login_at = now() WHERE id = %s", (row["id"],))
    return {**_public(row), "session_version": row["session_version"]}


def get_user(user_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
    return None if row is None else {**_public(row), "session_version": row["session_version"]}


def list_users() -> list[dict[str, Any]]:
    with connect() as conn:
        return [_public(r) for r in conn.execute("SELECT * FROM users ORDER BY created_at").fetchall()]


def delete_user(user_id: int, actor_id: int, actor: str) -> None:
    if user_id == actor_id:
        raise AccountError("you cannot remove your own account")
    with connect() as conn:
        row = conn.execute("DELETE FROM users WHERE id = %s RETURNING email, role", (user_id,)).fetchone()
        if row is None:
            raise AccountError("no such user")
        if row["role"] == "admin" and not conn.execute(
                "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1").fetchone():
            raise AccountError("cannot remove the last admin")  # rolls the delete back
        _audit(conn, actor, "user.delete", {"user_id": user_id, "email": row["email"]})


def change_password(user_id: int, current: str, new: str) -> None:
    """Change a password and sign out every other session of that user."""
    _check_password(new)
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
        if row is None or not verify_password(current, row["password_hash"]):
            raise AccountError("current password is wrong")
        conn.execute("UPDATE users SET password_hash = %s, session_version = session_version + 1 WHERE id = %s",
                     (hash_password(new), user_id))
        _audit(conn, row["email"], "user.password_change", {"user_id": user_id})
