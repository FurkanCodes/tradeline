"""JWT bearer auth for the HTTP API, with per-route scopes.

Tokens are HS256, short-lived, and carry ``sub`` and ``scopes``. A route
declares the scope it needs: ``Depends(require("catalog:write"))``.
"""

from __future__ import annotations

import time
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from tradeline.core.settings import get_settings

ALGORITHM = "HS256"
ISSUER = "tradeline"
_bearer = HTTPBearer(auto_error=False)


def issue_token(subject: str, scopes: list[str], ttl_seconds: int = 3600) -> str:
    now = int(time.time())
    claims = {"sub": subject, "scopes": scopes, "iat": now, "exp": now + ttl_seconds, "iss": ISSUER}
    return jwt.encode(claims, get_settings().jwt_secret, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    return jwt.decode(
        token, get_settings().jwt_secret, algorithms=[ALGORITHM], issuer=ISSUER,
        options={"require": ["exp", "iat", "sub", "iss"]},
    )


def require(scope: str):
    def dependency(
        creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> dict:
        if creds is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token",
                                headers={"WWW-Authenticate": "Bearer"})
        try:
            claims = decode_token(creds.credentials)
        except jwt.PyJWTError:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token",
                                headers={"WWW-Authenticate": "Bearer"}) from None
        if scope not in claims.get("scopes", []):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"token lacks scope {scope}")
        return claims

    return dependency
