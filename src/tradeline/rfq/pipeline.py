"""RFQ to quote: extract -> match -> price -> review -> reply.

The model reads and matches; Python prices and decides. Concretely:
  1. ``rfq.extract`` turns the email into requested lines (quantity in the
     customer's own unit, verbatim line text).
  2. Each line is matched to a SKU: exact part-number lookup first, a
     catalog-search agent (``rfq.match``) only when that fails.
  3. ``pricing`` converts units and packs, applies quantity breaks and the
     customer's tier discount, and checks stock, all with Decimal.
  4. ``review`` flags anything a rep must look at; ``rfq.reply`` drafts the
     email from the computed numbers, which are then verified in the text.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from tradeline.core.llm import LLM, Usage
from tradeline.core.settings import get_settings
from tradeline.core.workspace import TEMPLATE, Workspace
from tradeline.rfq.catalog import CatalogIndex
from tradeline.rfq.extract import extract, has_opaque_attachments, source_text
from tradeline.rfq.match import Match, match_line
from tradeline.rfq.models import Customer, Flag, Quote, QuoteLine, RequestedLine, RFQInput
from tradeline.rfq.pricing import price_line, quote_totals, to_each
from tradeline.rfq.review import draft_reply, review, verify_reply

ZERO = Decimal("0.00")


def build_line(req: RequestedLine, match: Match, index: CatalogIndex, customer: Customer) -> QuoteLine:
    line = QuoteLine(line_ref=req.line_ref, raw_text=req.raw_text, sku=match.sku, match_method=match.method,
                     match_confidence=match.confidence, match_reasoning=match.reasoning,
                     alternates=match.alternates, rejected_sku=match.rejected_sku)
    product = index.get(match.sku)
    each, issue = to_each(req.quantity, req.uom, req.pack_size, product)
    if issue and (product is not None or issue[0] == "qty_ambiguous"):  # pack size is moot if unmatched
        line.conversion_issue = Flag(code=issue[0], message=issue[1], line_ref=req.line_ref)
    line.quantity_each = each
    if product is None:
        return line
    line.manufacturer, line.description = product.manufacturer, product.description
    line.sell_uom, line.pack_qty = product.uom, product.pack_qty
    line.stock, line.lead_time_days = product.stock, product.lead_time_days
    if each is not None:
        p = price_line(product, each, customer.discount_pct, customer.contract_prices.get(product.sku))
        line.units, line.list_unit_price, line.unit_price = p.units, p.list_unit_price, p.unit_price
        line.line_total, line.availability = p.line_total, p.availability
    return line


def process_rfq(llm: LLM, rfq: RFQInput, index: CatalogIndex, customer: Customer, *,
                review_confidence: float | None = None, workers: int = 4, ws: Workspace | None = None) -> Quote:
    """Quote one RFQ for the company in ``ws`` (``TEMPLATE`` when None: evals and tests)."""
    ws = ws or TEMPLATE
    currency = ws.profile.currency
    threshold = get_settings().review_confidence if review_confidence is None else review_confidence
    usage = Usage()
    result = extract(llm, rfq, ws)
    usage.add(result.usage)
    if not result.ok:
        why = f"model declined ({result.refusal_category})" if result.refused else "no usable output"
        return Quote(status="needs_review", customer=customer, lines=[], subtotal=ZERO, discount=ZERO, total=ZERO,
                     currency=currency,
                     flags=[Flag(code="extraction_failed", message=f"could not read the request: {why}")],
                     usage=usage.as_dict())
    extraction = result.value

    with ThreadPoolExecutor(max_workers=workers) as pool:
        matches = list(pool.map(lambda req: match_line(llm, index, req, ws), extraction.lines))
    lines = []
    for req, m in zip(extraction.lines, matches, strict=True):
        usage.add(m.usage)
        lines.append(build_line(req, m, index, customer))

    source = None if has_opaque_attachments(rfq) else source_text(rfq)
    flags = review(extraction, lines, source, threshold=threshold)
    subtotal, discount, total = quote_totals(
        [(ln.list_unit_price, ln.units, ln.line_total) for ln in lines if ln.line_total is not None])
    quote = Quote(status="needs_review", customer=customer, lines=lines, flags=flags, subtotal=subtotal,
                  discount=discount, total=total, currency=currency, requested_date=extraction.requested_date,
                  extraction=extraction)

    reply = draft_reply(llm, quote, ws)
    usage.add(reply.usage)
    if reply.ok:
        quote.reply = reply.value
        quote.flags += verify_reply(reply.value, quote)
    else:
        quote.flags.append(Flag(code="reply_failed", message="no reply draft; write it by hand"))
    quote.status = "needs_review" if quote.flags else "draft"
    quote.usage = usage.as_dict()
    return quote
