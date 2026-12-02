"""The store's data as every adapter returns it, so the ops logic is written once.

Order ``number`` is the human-facing order number (``#1042`` in Shopify), because that
is what staff type and what the model should quote back.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class OrderLine(BaseModel):
    sku: str
    title: str
    quantity: int
    unit_price: float


class Order(BaseModel):
    number: int
    customer: str
    email: str = ""
    created_at: datetime
    financial_status: str  # paid | pending | refunded | partially_refunded (others passed through)
    fulfillment_status: str  # unfulfilled | partial | fulfilled
    on_hold: bool = False
    hold_reason: str | None = None
    cancelled: bool = False
    total: float
    note: str = ""
    lines: list[OrderLine] = []

    @property
    def counts_as_sale(self) -> bool:
        """Demand signal for velocity and revenue: anything ordered and not cancelled or fully refunded."""
        return not self.cancelled and self.financial_status != "refunded"


class StockItem(BaseModel):
    sku: str
    title: str
    price: float
    on_hand: int
