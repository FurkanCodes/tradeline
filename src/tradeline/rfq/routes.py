"""HTTP API for RFQs: submit (queued), read the quote, approve it, email it; import the price list.

Submitting only validates and stores the email; quoting runs on a worker so a
slow model call never holds an HTTP request (or an email webhook) open.

The catalog routes (/rfq/products, /rfq/customers) are declared before /rfq/{rfq_id} so their
paths are never read as a request id.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from tradeline.core.auth import require
from tradeline.core.db import connect
from tradeline.core.mail import MailError
from tradeline.core.settings import get_settings
from tradeline.rfq import imports, store
from tradeline.rfq.extract import SUPPORTED_TYPES, decode
from tradeline.rfq.models import RFQInput

router = APIRouter(prefix="/rfq", tags=["rfq"])

IMPORT_LIMIT = 50 * 1024 * 1024  # price lists are bigger than RFQ attachments


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def submit(rfq: RFQInput, request: Request, user: Annotated[dict, Depends(require("rfq:write"))]) -> dict:
    size = 0
    for att in rfq.attachments:
        if att.media_type not in SUPPORTED_TYPES:
            raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                                f"{att.filename}: {att.media_type} not supported (PDF, image, text or CSV)")
        try:
            size += len(decode(att))
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    if size > get_settings().max_upload_bytes:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "attachments too large")
    rfq_id, created = store.submit(request.app.state.queues[store.STREAM], user["sub"], rfq)
    return {"rfq_id": str(rfq_id), "duplicate": not created}


@router.get("")
def list_rfqs(_: Annotated[dict, Depends(require("rfq:read"))], limit: int = 50) -> list[dict]:
    return store.list_rfqs(min(limit, 200))


# ---- price list and customers ---------------------------------------------------------------------

async def _read_upload(file: UploadFile) -> bytes:
    data = await file.read(IMPORT_LIMIT + 1)
    if len(data) > IMPORT_LIMIT:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "file too large (50 MB max): split it")
    return data


def _audit(actor: str, action: str, detail: dict) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('rfq', %s, %s, %s)",
                     (actor, action, Jsonb(detail)))


def _csv(text: str, name: str) -> Response:
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/products/import")
async def import_products(file: UploadFile, user: Annotated[dict, Depends(require("rfq:write"))]) -> dict:
    """Upsert products by SKU from a CSV price list. Unknown columns become product attributes."""
    data = await _read_upload(file)
    try:
        products, skipped = await run_in_threadpool(imports.parse_products, data)
    except imports.CSVError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    inserted, updated = await run_in_threadpool(imports.upsert_products, products)
    result = {"inserted": inserted, "updated": updated, "skipped": skipped}
    await run_in_threadpool(_audit, user["sub"], "products.import",
                            {"file": file.filename, "inserted": inserted, "updated": updated, "skipped": len(skipped)})
    return result


@router.get("/products/template.csv")
def products_template(_: Annotated[dict, Depends(require("rfq:read"))]) -> Response:
    return _csv(imports.PRODUCTS_TEMPLATE, "products-template.csv")


@router.get("/products")
def list_products(_: Annotated[dict, Depends(require("rfq:read"))], q: str = "",
                  limit: Annotated[int, Query(ge=1, le=500)] = 50,
                  offset: Annotated[int, Query(ge=0)] = 0) -> dict:
    return imports.list_products(q, limit, offset)


@router.delete("/products")
def clear_products(user: Annotated[dict, Depends(require("rfq:write"))]) -> dict:
    deleted = imports.clear_products()
    _audit(user["sub"], "products.clear", {"deleted": deleted})
    return {"deleted": deleted}


@router.post("/customers/import")
async def import_customers(file: UploadFile, user: Annotated[dict, Depends(require("rfq:write"))]) -> dict:
    """Upsert customer accounts by email or domain, with tier, discount and optional per-SKU contract prices."""
    data = await _read_upload(file)
    try:
        customers, skipped = await run_in_threadpool(imports.parse_customers, data)
    except imports.CSVError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    inserted, updated, prices = await run_in_threadpool(imports.upsert_customers, customers)
    await run_in_threadpool(_audit, user["sub"], "customers.import",
                            {"file": file.filename, "inserted": inserted, "updated": updated,
                             "contract_prices": prices, "skipped": len(skipped)})
    return {"inserted": inserted, "updated": updated, "contract_prices": prices, "skipped": skipped}


@router.get("/customers/template.csv")
def customers_template(_: Annotated[dict, Depends(require("rfq:read"))]) -> Response:
    return _csv(imports.CUSTOMERS_TEMPLATE, "customers-template.csv")


@router.get("/customers")
def list_customers(_: Annotated[dict, Depends(require("rfq:read"))],
                   limit: Annotated[int, Query(ge=1, le=2000)] = 500) -> dict:
    return imports.list_customers(limit)


# ---- one request ----------------------------------------------------------------------------------

@router.get("/{rfq_id}")
def get_rfq(rfq_id: UUID, _: Annotated[dict, Depends(require("rfq:read"))]) -> dict:
    found = store.get_rfq(rfq_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such RFQ")
    return found


@router.post("/{rfq_id}/approve")
def approve(rfq_id: UUID, user: Annotated[dict, Depends(require("rfq:review"))]) -> dict:
    if not store.approve(rfq_id, user["sub"]):
        raise HTTPException(status.HTTP_409_CONFLICT, "no quote waiting for approval")
    return {"rfq_id": str(rfq_id), "status": "approved"}


class SendIn(BaseModel):
    """Optional edits by the reviewer; omitted fields use the drafted reply."""

    subject: str | None = Field(default=None, max_length=500)
    body: str | None = Field(default=None, max_length=100_000)


@router.post("/{rfq_id}/send")
def send(rfq_id: UUID, user: Annotated[dict, Depends(require("rfq:review"))], edits: SendIn | None = None) -> dict:
    """Email an approved quote's reply to the requester, in their thread (In-Reply-To their Message-ID)."""
    edits = edits or SendIn()
    try:
        sent = store.send_quote(rfq_id, user["sub"], subject=edits.subject, body=edits.body)
    except store.SendRefused as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except MailError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    return {"rfq_id": str(rfq_id), "sent": sent}
