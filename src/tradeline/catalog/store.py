"""Persistence and the queue handler for catalog jobs."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from tradeline.catalog.models import EnrichedProduct, SupplierRow
from tradeline.catalog.pipeline import enrich_row, system_prompt
from tradeline.core import workspace
from tradeline.core.db import connect
from tradeline.core.llm import LLM

STREAM = "catalog:jobs"


def create_job(created_by: str, source_name: str, rows: list[SupplierRow]) -> UUID:
    with connect() as conn:
        job = conn.execute(
            "INSERT INTO catalog_jobs (created_by, source_name, rows_total) VALUES (%s, %s, %s) RETURNING id",
            (created_by, source_name, len(rows)),
        ).fetchone()
        conn.execute(
            "INSERT INTO audit_log (system, actor, action, detail) VALUES ('catalog', %s, 'job.create', %s)",
            (created_by, Jsonb({"job_id": str(job["id"]), "rows": len(rows), "source": source_name})),
        )
    return job["id"]


def save_product(job_id: UUID | str, row: SupplierRow, product: EnrichedProduct) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO catalog_products (job_id, supplier_sku, source, enrichment, status, issues, attempts)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (job_id, supplier_sku) DO UPDATE
               SET enrichment = EXCLUDED.enrichment, status = EXCLUDED.status, issues = EXCLUDED.issues,
                   attempts = EXCLUDED.attempts, updated_at = now()""",
            (str(job_id), row.supplier_sku, Jsonb(row.model_dump()),
             Jsonb(product.enrichment.model_dump()) if product.enrichment else None,
             product.status, Jsonb(product.issues), product.attempts),
        )
        conn.execute("UPDATE catalog_jobs SET rows_done = rows_done + 1 WHERE id = %s", (str(job_id),))


def run_job(llm: LLM, payload: dict[str, Any]) -> None:
    """Queue handler: enrich every row of one job, saving as it goes (safe to retry).

    The company's workspace is loaded once, so every row of the job uses the same product
    types and the same system prompt (which keeps the prompt cache warm)."""
    job_id = payload["job_id"]
    ws = workspace.load()
    system = system_prompt(ws)
    rows = [SupplierRow.model_validate(r) for r in payload["rows"]]
    with connect() as conn:
        done = {r["supplier_sku"] for r in conn.execute(
            "SELECT supplier_sku FROM catalog_products WHERE job_id = %s", (job_id,))}
        conn.execute("UPDATE catalog_jobs SET status = 'running' WHERE id = %s", (job_id,))
    try:
        for row in rows:
            if row.supplier_sku in done:
                continue  # a retried job resumes where it stopped
            save_product(job_id, row, enrich_row(llm, row, ws=ws, system=system))
    except Exception as exc:
        with connect() as conn:
            conn.execute("UPDATE catalog_jobs SET status = 'failed', error = %s WHERE id = %s",
                         (f"{type(exc).__name__}: {exc}", job_id))
        raise
    with connect() as conn:
        conn.execute("UPDATE catalog_jobs SET status = 'done', usage = %s WHERE id = %s",
                     (Jsonb(llm.meter.total.as_dict()), job_id))


def review_queue(limit: int = 50) -> list[dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            """SELECT id, job_id, supplier_sku, source, enrichment, issues, updated_at
               FROM catalog_products WHERE status = 'needs_review' ORDER BY updated_at LIMIT %s""",
            (limit,),
        ).fetchall()


def decide(product_id: int, decision: str, reviewer: str) -> bool:
    status = {"approve": "approved", "reject": "rejected"}[decision]
    with connect() as conn:
        cur = conn.execute(
            "UPDATE catalog_products SET status = %s, reviewed_by = %s, updated_at = now() "
            "WHERE id = %s AND status = 'needs_review'",
            (status, reviewer, product_id),
        )
        if cur.rowcount:
            conn.execute(
                "INSERT INTO audit_log (system, actor, action, detail) VALUES ('catalog', %s, %s, %s)",
                (reviewer, f"review.{decision}", Jsonb({"product_id": product_id})),
            )
        return cur.rowcount == 1
