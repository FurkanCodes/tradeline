"""Queue contract: every system with background work exposes STREAM and handle()."""

from tradeline.catalog.store import STREAM, run_job

handle = run_job

__all__ = ["STREAM", "handle"]
