"""Lead intake and lookup.

``POST /leads`` is called by the website form, not a logged-in user, so it is
authenticated by an HMAC signature (``LEADS_WEBHOOK_SECRET``) instead of a
bearer token. The body is size-capped *before* it is read in full and the
signature is checked before the JSON is parsed, so an unauthenticated caller
can make us do very little work.
"""

from __future__ import annotations

import os
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile, status
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from tradeline.core.auth import require
from tradeline.core.settings import get_settings
from tradeline.leads import store
from tradeline.leads.models import LeadIn, Tier
from tradeline.leads.webhook import SIGNATURE_HEADER, SignatureError, verify

router = APIRouter(prefix="/leads", tags=["leads"])

MAX_WEBHOOK_BYTES = 32 * 1024
LeadStatus = Literal["queued", "failed", "ready", "needs_review", "disqualified"]


async def _read_capped(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "body too large")
    body = bytearray()
    async for chunk in request.stream():  # chunked bodies have no content-length to trust
        body += chunk
        if len(body) > limit:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "body too large")
    return bytes(body)


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def receive(request: Request, response: Response) -> dict:
    secret = os.environ.get("LEADS_WEBHOOK_SECRET", "")
    if not secret:  # fail closed: an unset secret must not mean "accept anything"
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "lead webhook is not configured")
    body = await _read_capped(request, MAX_WEBHOOK_BYTES)
    try:
        verify(body, request.headers.get(SIGNATURE_HEADER), secret)
    except SignatureError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from None
    try:
        lead = LeadIn.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            exc.errors(include_url=False, include_input=False, include_context=False)) from None
    result = await run_in_threadpool(store.submit, request.app.state.queues[store.STREAM], lead, "web_form")
    if result["duplicate"]:
        response.status_code = status.HTTP_200_OK
    return result


@router.post("/import", status_code=status.HTTP_202_ACCEPTED)
async def import_csv(request: Request, file: UploadFile,
                     user: Annotated[dict, Depends(require("leads:write"))]) -> dict:
    limit = get_settings().max_upload_bytes
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "file too large")
    leads, rejected = store.parse_leads_csv(data)
    if not leads and not rejected:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "no lead rows found")

    def submit_all() -> list[dict]:
        queue = request.app.state.queues[store.STREAM]
        results = [store.submit(queue, lead, "csv_import") for lead in leads]
        store.record_import(user["sub"], file.filename or "upload.csv", sum(not r["duplicate"] for r in results),
                            sum(r["duplicate"] for r in results), len(rejected))
        return results

    results = await run_in_threadpool(submit_all)
    return {"imported": sum(not r["duplicate"] for r in results), "duplicates": sum(r["duplicate"] for r in results),
            "rejected": rejected, "lead_ids": [r["lead_id"] for r in results]}


@router.get("")
def list_leads(_: Annotated[dict, Depends(require("leads:read"))], tier: Tier | None = None,
               status_: Annotated[LeadStatus | None, Query(alias="status")] = None,
               limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict]:
    return store.list_leads(tier=tier, status=status_, limit=limit)


@router.get("/{lead_id}")
def get_lead(lead_id: UUID, _: Annotated[dict, Depends(require("leads:read"))]) -> dict:
    lead = store.get_lead(str(lead_id))
    if lead is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such lead")
    return lead
