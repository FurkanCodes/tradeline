"""A durable work queue on Redis Streams.

* At-least-once delivery through a consumer group; a job is acknowledged only
  after its handler returns.
* Idempotent enqueue: the same ``idempotency_key`` within a day is a no-op,
  so a webhook that fires twice creates one job.
* Retries: a failing job is re-queued with ``attempt + 1``; after
  ``max_attempts`` it goes to ``<stream>:dead`` with the last error.
* Crash recovery: jobs a dead worker claimed but never acked are reclaimed
  with XAUTOCLAIM once they have been idle longer than ``visibility_ms``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import redis

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], None]


class Queue:
    def __init__(self, client: redis.Redis, stream: str, *, group: str = "workers",
                 max_attempts: int = 3, visibility_ms: int = 60_000) -> None:
        self.r = client
        self.stream = stream
        self.dead = f"{stream}:dead"
        self.group = group
        self.max_attempts = max_attempts
        self.visibility_ms = visibility_ms
        try:
            self.r.xgroup_create(stream, group, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def enqueue(self, payload: dict[str, Any], *, idempotency_key: str | None = None) -> str | None:
        if idempotency_key is not None:
            fresh = self.r.set(f"idem:{self.stream}:{idempotency_key}", "1", nx=True, ex=86_400)
            if not fresh:
                return None
        return self._add(payload, attempt=1)

    def _add(self, payload: dict[str, Any], attempt: int, error: str | None = None) -> str:
        fields = {"payload": json.dumps(payload), "attempt": str(attempt)}
        if error:
            fields["error"] = error[:2000]
        msg_id = self.r.xadd(self.stream, fields)
        return msg_id.decode() if isinstance(msg_id, bytes) else msg_id

    def work_once(self, consumer: str, handler: Handler, *, count: int = 10, block_ms: int = 1000) -> int:
        """Process up to ``count`` jobs; returns how many were handled."""
        entries = self._reclaim(consumer, count)
        if not entries:
            resp = self.r.xreadgroup(self.group, consumer, {self.stream: ">"}, count=count, block=block_ms)
            entries = resp[0][1] if resp else []
        for msg_id, fields in entries:
            self._handle(msg_id, fields, handler)
        return len(entries)

    def _reclaim(self, consumer: str, count: int) -> list:
        result = self.r.xautoclaim(self.stream, self.group, consumer, min_idle_time=self.visibility_ms,
                                   start_id="0-0", count=count)
        return [e for e in result[1] if e and e[1]]

    def _handle(self, msg_id: Any, fields: dict, handler: Handler) -> None:
        f = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
             for k, v in fields.items()}
        payload = json.loads(f["payload"])
        attempt = int(f.get("attempt", "1"))
        try:
            handler(payload)
        except Exception as exc:  # noqa: BLE001 - every failure must be recorded, never lost
            error = f"{type(exc).__name__}: {exc}"
            log.warning("job %s on %s failed (attempt %s): %s", msg_id, self.stream, attempt, error)
            if attempt >= self.max_attempts:
                self.r.xadd(self.dead, {"payload": f["payload"], "attempt": str(attempt), "error": error[:2000]})
            else:
                self._add(payload, attempt + 1, error)
        finally:
            self.r.xack(self.stream, self.group, msg_id)

    def dead_letters(self, count: int = 100) -> list[dict[str, Any]]:
        out = []
        for _msg_id, fields in self.r.xrange(self.dead, count=count):
            f = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
                 for k, v in fields.items()}
            out.append({"payload": json.loads(f["payload"]), "attempt": int(f["attempt"]), "error": f.get("error")})
        return out
