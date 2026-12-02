from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from tradeline.catalog import publish, store, suggest
from tradeline.catalog.models import EnrichedProduct, Enrichment, SupplierRow
from tradeline.catalog.pipeline import parse_supplier_csv, to_shopify_csv
from tradeline.core import credentials, workspace
from tradeline.core.auth import require
from tradeline.core.db import connect
from tradeline.core.settings import get_settings

router = APIRouter(prefix="/catalog", tags=["catalog"])


async def _read_feed(file: UploadFile) -> list[SupplierRow]:
    data = await file.read(get_settings().max_upload_bytes + 1)
    if len(data) > get_settings().max_upload_bytes:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "file too large")
    rows = parse_supplier_csv(data)
    if not rows:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "no rows with a SKU column found")
    return rows


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)
async def create_job(request: Request, file: UploadFile,
                     user: Annotated[dict, Depends(require("catalog:write"))]) -> dict:
    rows = await _read_feed(file)
    job_id = store.create_job(user["sub"], file.filename or "upload.csv", rows)
    request.app.state.queues[store.STREAM].enqueue(
        {"job_id": str(job_id), "rows": [r.model_dump() for r in rows]}, idempotency_key=str(job_id))
    return {"job_id": str(job_id), "rows": len(rows)}


@router.post("/suggest-product-types")
async def suggest_product_types(file: UploadFile,
                                _: Annotated[dict, Depends(require("settings:write"))]) -> dict:
    """Propose product types for a sample of the uploaded feed. Nothing is saved: the Settings
    page shows them for review and saves with PUT /api/workspace/product_types."""
    rows = await _read_feed(file)
    llm = await run_in_threadpool(credentials.make_llm)
    if llm is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "Add an Anthropic API key in Settings to get product type suggestions.")
    ws = await run_in_threadpool(workspace.load)
    try:
        types = await run_in_threadpool(suggest.suggest_product_types, llm, rows, ws)
    except suggest.SuggestError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return {"product_types": [t.model_dump() for t in types], "rows_sampled": min(len(rows), suggest.SAMPLE_ROWS)}


@router.get("/jobs")
def list_jobs(_: Annotated[dict, Depends(require("catalog:read"))], limit: int = 50) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """SELECT j.*, coalesce(c.by_status, '{}'::jsonb) AS by_status FROM catalog_jobs j
               LEFT JOIN LATERAL (SELECT jsonb_object_agg(status, n) AS by_status FROM
                   (SELECT status, count(*) AS n FROM catalog_products p WHERE p.job_id = j.id GROUP BY status) s
               ) c ON true
               ORDER BY j.created_at DESC LIMIT %s""", (min(limit, 200),)).fetchall()


@router.get("/products")
def list_products(job_id: str, _: Annotated[dict, Depends(require("catalog:read"))]) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """SELECT id, job_id, supplier_sku, source, enrichment, status, issues, attempts, reviewed_by, updated_at,
                      shopify_product_id, shopify_published_at
               FROM catalog_products WHERE job_id = %s ORDER BY id""", (job_id,)).fetchall()


@router.get("/jobs/{job_id}")
def get_job(job_id: str, _: Annotated[dict, Depends(require("catalog:read"))]) -> dict:
    with connect() as conn:
        job = conn.execute("SELECT * FROM catalog_jobs WHERE id = %s", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such job")
        counts = conn.execute(
            "SELECT status, count(*) AS n FROM catalog_products WHERE job_id = %s GROUP BY status", (job_id,)
        ).fetchall()
    return {**job, "by_status": {c["status"]: c["n"] for c in counts}}


@router.get("/review")
def review(_: Annotated[dict, Depends(require("catalog:read"))], limit: int = 50) -> list[dict]:
    return store.review_queue(min(limit, 200))


@router.post("/review/{product_id}")
def decide(product_id: int, decision: Literal["approve", "reject"],
           user: Annotated[dict, Depends(require("catalog:review"))]) -> dict:
    if not store.decide(product_id, decision, user["sub"]):
        raise HTTPException(status.HTTP_409_CONFLICT, "product is not waiting for review")
    return {"product_id": product_id, "decision": decision}


@router.get("/jobs/{job_id}/export/shopify.csv", response_class=PlainTextResponse)
def export_shopify(job_id: str, _: Annotated[dict, Depends(require("catalog:read"))]) -> str:
    with connect() as conn:
        rows = conn.execute(
            "SELECT supplier_sku, enrichment, issues, attempts FROM catalog_products "
            "WHERE job_id = %s AND status = 'approved'", (job_id,)).fetchall()
    products = [EnrichedProduct(supplier_sku=r["supplier_sku"], status="approved",
                                enrichment=Enrichment.model_validate(r["enrichment"]),
                                issues=r["issues"], attempts=r["attempts"]) for r in rows]
    return to_shopify_csv(products, workspace.load())


@router.post("/jobs/{job_id}/publish/shopify")
def publish_shopify(job_id: UUID, user: Annotated[dict, Depends(require("catalog:review"))],
                    product_status: Annotated[Literal["draft", "active"], Query(alias="status")] = "draft",
                    limit: Annotated[int, Query(ge=1, le=publish.MAX_PER_CALL)] = 100) -> dict:
    """Create the job's approved, not yet published products in the connected Shopify store."""
    with connect() as conn:
        if not conn.execute("SELECT 1 FROM catalog_jobs WHERE id = %s", (str(job_id),)).fetchone():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such job")
    try:
        return publish.publish_job(str(job_id), user["sub"], status=product_status, limit=limit, ws=workspace.load())
    except publish.NotConfigured as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    except publish.PublishBusy as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
