from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SupplierRow(BaseModel):
    """One row of a supplier feed, as messy as it arrives."""

    supplier_sku: str
    title: str = ""
    description: str = ""
    category_hint: str = ""
    extra: str = ""  # any other columns, flattened to "key: value" lines

    def source_text(self) -> str:
        parts = [f"Title: {self.title}", f"Description: {self.description}"]
        if self.category_hint:
            parts.append(f"Supplier category: {self.category_hint}")
        if self.extra:
            parts.append(self.extra)
        return "\n".join(parts)


class Attribute(BaseModel):
    name: str = Field(description="Attribute name from the category's list")
    value: str = Field(description="The value in the source's own units and wording, normalized for display")
    evidence: str = Field(description="Exact quote from the supplier row that states this value")


class Enrichment(BaseModel):
    """What the model returns for one supplier row."""

    category: str = Field(description="Category key from the taxonomy, or 'unknown'")
    attributes: list[Attribute]
    title: str = Field(description="Buyer-facing product title, at most 120 characters")
    bullets: list[str] = Field(description="3 to 5 short feature bullets using only stated facts")
    description: str = Field(description="2 to 4 sentence product description using only stated facts")
    ambiguities: list[str] = Field(description="Anything unclear or conflicting in the source")
    confidence: float = Field(description="0 to 1: how sure you are that every attribute is right")


Status = Literal["approved", "needs_review"]


class EnrichedProduct(BaseModel):
    supplier_sku: str
    status: Status
    enrichment: Enrichment | None
    issues: list[str]
    attempts: int
