"""Typed shapes for the RFQ system.

Model-facing schemas (``Extraction``, ``MatchDecision``, ``ReplyDraft``) hold only
what the model is trusted to produce: what the customer asked for and which
catalog item fits. Money never appears in them; ``QuoteLine`` and ``Quote``
carry the prices Python computed.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

# ---- inbound ---------------------------------------------------------------------------------


class Attachment(BaseModel):
    filename: str
    media_type: str
    data_base64: str


class RFQInput(BaseModel):
    """One inbound request for quotation, as an email gateway would post it."""

    sender: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=320)
    subject: str = Field(default="", max_length=500)
    body: str = Field(max_length=100_000)
    attachments: list[Attachment] = Field(default_factory=list, max_length=10)
    message_id: str | None = Field(default=None, max_length=500,
                                   description="Email Message-ID; a re-delivered email is not quoted twice")


# ---- model output ----------------------------------------------------------------------------


class RequestedLine(BaseModel):
    line_ref: str = Field(description="The customer's line number if given, else 1, 2, 3... in order")
    raw_text: str = Field(description="Exact text of this line item, copied verbatim from the email or attachment")
    part_number: str | None = Field(description="Part number exactly as written, or null if none is given")
    manufacturer: str | None = Field(description="Brand or manufacturer the customer names for this item, or null")
    description: str = Field(description="What the customer wants in plain words: type, size, grade, material")
    quantity: float | None = Field(description="Quantity in the customer's own unit; null if not stated or unclear")
    uom: str | None = Field(description="Unit as written (ea, pcs, box, bag, case, pack, dozen...), or null")
    pack_size: int | None = Field(description="Pieces per box/bag/pack if the customer states it ('box of 50'), "
                                              "else null")
    ambiguity: str | None = Field(description="What is unclear about quantity or unit (a range, 'some', "
                                              "conflicting numbers), or null")


class Extraction(BaseModel):
    lines: list[RequestedLine]
    questions: list[str] = Field(description="Questions the customer asks that a sales rep must answer")
    special_requests: list[str] = Field(description="Requests or demands about price, discounts, payment or "
                                                    "shipping terms")
    requested_date: str | None = Field(description="Need-by or delivery date as written, or null")


class MatchDecision(BaseModel):
    sku: str | None = Field(description="SKU of the catalog product that is the requested item (or a true "
                                        "equivalent), or null if nothing in the catalog fits")
    confidence: float = Field(description="0 to 1: how sure you are that this SKU is what the customer needs")
    reasoning: str = Field(description="One or two sentences: which specs match, or why nothing fits")
    alternates: list[str] = Field(description="Other catalog SKUs a sales rep might consider; may be empty")


class ReplyDraft(BaseModel):
    subject: str
    body: str


# ---- computed quote --------------------------------------------------------------------------

FlagCode = Literal[
    "extraction_failed", "no_lines", "ungrounded_line", "unmatched", "invented_sku", "low_confidence",
    "substitution", "qty_ambiguous", "uom_ambiguous", "pack_rounding", "insufficient_stock",
    "customer_question", "special_request", "reply_failed", "reply_price_mismatch",
]


class Flag(BaseModel):
    code: FlagCode
    message: str
    line_ref: str | None = None


class Customer(BaseModel):
    domain: str  # account key: an email domain, or one buyer's full address
    name: str
    tier: str
    discount_pct: Decimal = Decimal("0")
    # SKU -> net price per selling unit; replaces breaks and discount. Not stored on the quote.
    contract_prices: dict[str, Decimal] = Field(default_factory=dict, exclude=True)


class QuoteLine(BaseModel):
    line_ref: str
    raw_text: str
    sku: str | None = None
    manufacturer: str | None = None
    description: str | None = None
    match_method: Literal["exact", "agent"] | None = None
    match_confidence: float = 0.0
    match_reasoning: str = ""
    alternates: list[str] = Field(default_factory=list)
    rejected_sku: str | None = None  # a SKU the model proposed that is not in the catalog
    conversion_issue: Flag | None = None  # why the quantity could not be converted cleanly
    quantity_each: int | None = None  # pieces the customer asked for
    units: int | None = None  # selling units quoted (boxes, bags, ea)
    sell_uom: str | None = None
    pack_qty: int | None = None
    list_unit_price: Decimal | None = None  # per selling unit, after quantity breaks, before discount
    unit_price: Decimal | None = None  # per selling unit, net of the customer's discount
    line_total: Decimal | None = None
    stock: int | None = None
    lead_time_days: int | None = None
    availability: str | None = None


class Quote(BaseModel):
    status: Literal["draft", "needs_review"]
    customer: Customer
    lines: list[QuoteLine]
    flags: list[Flag]
    subtotal: Decimal  # at list price after quantity breaks
    discount: Decimal
    total: Decimal
    currency: str = "USD"
    requested_date: str | None = None
    extraction: Extraction | None = None
    reply: ReplyDraft | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
