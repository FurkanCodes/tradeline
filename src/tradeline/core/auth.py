"""Auth for the HTTP API, with per-route scopes.

Two ways in, one set of scopes:

* **Bearer tokens** (HS256 JWTs) for integrations: ``tradeline token <name> <scopes...>``.
* **Session cookies** for the web console: set at sign-in, HttpOnly and SameSite=Strict.
  A state-changing request authenticated by cookie must also carry the
  ``X-Tradeline-CSRF`` header, which a cross-site form or image cannot send.

A session's scopes come from the user's current role, and changing the password signs
every session out (``session_version``), so neither waits for the token to expire.

A route declares the scope it needs: ``Depends(require("catalog:write"))``.
"""

from __future__ import annotations

import time
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from tradeline.core.settings import get_settings

ALGORITHM = "HS256"
ISSUER = "tradeline"
COOKIE = "tl_session"
CSRF_HEADER = "x-tradeline-csrf"
SESSION_TTL = 12 * 3600
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_bearer = HTTPBearer(auto_error=False)


def issue_token(subject: str, scopes: list[str], ttl_seconds: int = 3600, **extra) -> str:
    now = int(time.time())
    claims = {"sub": subject, "scopes": scopes, "iat": now, "exp": now + ttl_seconds, "iss": ISSUER, **extra}
    return jwt.encode(claims, get_settings().jwt_secret, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    return jwt.decode(
        token, get_settings().jwt_secret, algorithms=[ALGORITHM], issuer=ISSUER,
        options={"require": ["exp", "iat", "sub", "iss"]},
    )


def start_session(response: Response, request: Request, user: dict) -> None:
    """Sign ``user`` in: a session token in an HttpOnly cookie."""
    from tradeline.core.accounts import scopes_for

    token = issue_token(user["email"], scopes_for(user["role"]), SESSION_TTL,
                        uid=user["id"], sv=user["session_version"], typ="session")
    response.set_cookie(COOKIE, token, max_age=SESSION_TTL, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")


def end_session(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/")


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


def authenticate(request: Request, creds: HTTPAuthorizationCredentials | None) -> dict:
    """Claims for the caller, from a bearer token or the session cookie. Raises 401/403."""
    from_cookie = creds is None
    token = request.cookies.get(COOKIE) if from_cookie else creds.credentials
    if not token:
        raise _unauthorized("not signed in")
    try:
        claims = decode_token(token)
    except jwt.PyJWTError:
        raise _unauthorized("session expired or invalid; sign in again") from None
    if from_cookie and request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "missing CSRF header")
    if claims.get("typ") == "session":
        from tradeline.core.accounts import get_user, scopes_for

        user = get_user(int(claims["uid"]))
        if user is None or user["session_version"] != claims.get("sv"):
            raise _unauthorized("session ended; sign in again")
        claims = {**claims, "sub": user["email"], "scopes": scopes_for(user["role"]), "user": user}
    return claims


def current_user(
    request: Request, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> dict:
    return authenticate(request, creds)


def require(scope: str):
    def dependency(
        request: Request, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> dict:
        claims = authenticate(request, creds)
        if scope not in claims.get("scopes", []):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"token lacks scope {scope}")
        return claims

    return dependency
