"""Queue contract: every system with background work exposes STREAM and handle()."""

from tradeline.rfq.store import STREAM, handle

__all__ = ["STREAM", "handle"]
