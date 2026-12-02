"""Server secrets that work without setup, and encryption for credentials stored in the database.

``local_secret("jwt_secret")`` returns the ``JWT_SECRET`` environment variable when it is set.
Otherwise it generates a random value once and keeps it in the data directory
(``TRADELINE_DATA_DIR``; ``/data`` in Docker, ``./.tradeline`` locally), so a fresh
``docker compose up`` is secure without editing a ``.env``. Every process that shares the
directory (API, workers, MCP server) gets the same value.

API keys that people add in the web console are stored encrypted with a key derived from
``ENCRYPTION_KEY`` (or a generated one, as above), so a database dump or backup alone
does not reveal them.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


def data_dir() -> Path:
    return Path(os.environ.get("TRADELINE_DATA_DIR") or Path.cwd() / ".tradeline")


def local_secret(name: str, nbytes: int = 48) -> str:
    """The env var ``NAME`` if set, else a generated secret persisted in the data directory."""
    env = os.environ.get(name.upper())
    if env:
        return env
    path = data_dir() / f"{name}.secret"
    for _ in range(50):
        try:
            value = path.read_text("utf-8").strip()
        except FileNotFoundError:
            value = None
        if value:
            return value
        if value is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:  # O_EXCL: if two processes start together, exactly one writes the secret
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                continue
            value = secrets.token_urlsafe(nbytes)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(value)
            return value
        time.sleep(0.05)  # another process created the file and is still writing it
    raise RuntimeError(f"could not read or create {path}")


class DecryptionError(Exception):
    """A stored credential cannot be decrypted (the encryption key changed)."""


@lru_cache
def _fernet() -> Fernet:
    key = hashlib.sha256(local_secret("encryption_key").encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise DecryptionError("stored credential cannot be decrypted; was ENCRYPTION_KEY changed?") from None
