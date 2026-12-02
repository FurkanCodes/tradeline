"""HTTP API for RFQs: submit (queued), read the quote, approve it.

Submitting only validates and stores the email; quoting runs on a worker so a
slow model call never holds an HTTP request (or an email webhook) open.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status

from tradeline.core.auth import require
from tradeline.core.settings import get_settings
from tradeline.rfq import store
from tradeline.rfq.extract import SUPPORTED_TYPES, decode
from tradeline.rfq.models import RFQInput

router = APIRouter(prefix="/rfq", tags=["rfq"])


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
    rfq_id, created = store.create_request(user["sub"], rfq)
    if created:
        request.app.state.queues[store.STREAM].enqueue({"rfq_id": str(rfq_id)}, idempotency_key=str(rfq_id))
    return {"rfq_id": str(rfq_id), "duplicate": not created}


@router.get("")
def list_rfqs(_: Annotated[dict, Depends(require("rfq:read"))], limit: int = 50) -> list[dict]:
    return store.list_rfqs(min(limit, 200))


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
