"""HMAC signatures for the website form webhook.

Header format: ``X-Tradeline-Signature: t=<unix seconds>,v1=<hex sha256>``,
where the MAC covers ``"<t>." + raw body``. Signing the timestamp together with
the body is what makes the freshness window meaningful: an attacker who
captured one request cannot re-send it later with a new timestamp. Within the
window, the lead's dedupe key turns a replay into a no-op.
"""

from __future__ import annotations

import hashlib
import hmac
import time

SIGNATURE_HEADER = "X-Tradeline-Signature"
TOLERANCE_SECONDS = 300


class SignatureError(Exception):
    pass


def _mac(body: bytes, secret: str, timestamp: int) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def sign(body: bytes, secret: str, timestamp: int | None = None) -> str:
    t = int(time.time()) if timestamp is None else timestamp
    return f"t={t},v1={_mac(body, secret, t)}"


def verify(body: bytes, header: str | None, secret: str, *, now: float | None = None,
           tolerance: int = TOLERANCE_SECONDS) -> None:
    """Raise ``SignatureError`` unless ``header`` is a fresh, valid signature of ``body``."""
    if not header:
        raise SignatureError("missing signature")
    fields = dict(part.strip().partition("=")[::2] for part in header.split(","))
    try:
        timestamp = int(fields["t"])
        given = fields["v1"]
    except (KeyError, ValueError):
        raise SignatureError("malformed signature header") from None
    if abs((time.time() if now is None else now) - timestamp) > tolerance:
        raise SignatureError("signature timestamp outside the allowed window")
    if not hmac.compare_digest(_mac(body, secret, timestamp), given):  # constant time
        raise SignatureError("signature does not match")
