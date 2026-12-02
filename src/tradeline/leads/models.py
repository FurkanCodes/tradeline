from __future__ import annotations

import hashlib
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Tier = Literal["A", "B", "C", "D"]
TIERS: tuple[Tier, ...] = ("A", "B", "C", "D")

# Signal and disqualifier kinds come from the company's workspace (``Workspace.leads``), so the
# schema cannot list them. The model reads the rubric and names a kind; the pipeline decides
# whether that kind exists (``pipeline.resolve_disqualifiers``).
NextAction = Literal["call_within_24h", "reply_and_qualify", "nurture", "no_action"]
Status = Literal["ready", "needs_review", "disqualified"]

# Deliberately loose: the reply goes to this address, so a typo hurts only the sender.
# Strict RFC parsing would need another dependency and reject nothing that matters here.
_EMAIL = r"^[^@\s<>\"]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$"


class LeadIn(BaseModel):
    """One inbound lead, from the website form or a CRM export row.

    Every field is untrusted text. Size limits keep a hostile form post from
    turning into a very expensive prompt.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    email: str = Field(max_length=254, pattern=_EMAIL)
    company: str = Field("", max_length=200)
    website: str = Field("", max_length=300)
    phone: str = Field("", max_length=50)
    message: str = Field(min_length=1, max_length=5000)

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()

    @property
    def email_domain(self) -> str:
        return self.email.rsplit("@", 1)[1]

    def dedupe_key(self) -> str:
        """Same person, same words -> same key, so a double-submitted form is one lead.

        Whitespace and case are normalized because form tools and CRM exports
        re-wrap text; anything more aggressive would merge distinct requests.
        """
        message = re.sub(r"\s+", " ", self.message).strip().lower()
        return hashlib.sha256(f"{self.email}\n{message}".encode()).hexdigest()

    def source_text(self) -> str:
        """The lead as the model sees it (and as evidence quotes are checked against)."""
        parts = [f"Name: {self.name}", f"Email domain: {self.email_domain}"]
        if self.company:
            parts.append(f"Company (as typed): {self.company}")
        if self.website:
            parts.append(f"Website (as typed): {self.website}")
        parts.append(f"Message:\n{self.message}")
        return "\n".join(parts)


def kind_key(v: str) -> str:
    """``"Vendor pitch"`` -> ``"vendor_pitch"``: the form workspace kinds are stored in."""
    return re.sub(r"[^a-z0-9]+", "_", v.strip().lower()).strip("_")


class Signal(BaseModel):
    kind: str = Field(description="Short snake_case name of the signal, as named in the rubric when it is listed")
    detail: str = Field(description="What this tells us about fit, in a few words")
    evidence: str = Field(description="Exact, contiguous quote from the lead or the company page")
    source: Literal["lead", "company_page"]

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        return kind_key(v) or "other"


class Disqualifier(BaseModel):
    kind: str = Field(description="One of the disqualifier kinds listed in the rubric, exactly as written")
    evidence: str = Field(description="Exact, contiguous quote from the lead or the company page")


class LeadScore(BaseModel):
    """What the model returns when scoring one lead against the ICP."""

    company_summary: str = Field(description="One or two sentences on who this company is, from the sources only")
    signals: list[Signal] = Field(description="Fit signals, positive or negative, each with a quote")
    disqualifiers: list[Disqualifier] = Field(description="Disqualifiers that clearly apply; empty if none")
    tier: Tier
    rationale: str = Field(description="Two or three sentences explaining the tier")
    next_action: NextAction


class ProspectClaim(BaseModel):
    claim: str = Field(description="A statement the reply makes about the prospect or their company")
    evidence: str = Field(description="Exact quote from the lead or company page that supports it")


class ReplyDraft(BaseModel):
    subject: str
    body: str
    claims_about_prospect: list[ProspectClaim] = Field(
        description="Every statement in the body about the prospect, each with its supporting quote")


class Enrichment(BaseModel):
    """What we learned (or why we learned nothing) about the sender's company."""

    domain: str | None = None
    url: str | None = None
    text: str = ""
    skipped: str | None = None


class Assessment(BaseModel):
    """The full result for one lead: what gets stored, shown to sales, and scored in evals."""

    status: Status
    tier: Tier | None
    model_tier: Tier | None = Field(None, description="The model's tier before deterministic overrides")
    score: LeadScore | None
    ungrounded_signals: list[Signal] = Field(default_factory=list)
    reply: ReplyDraft | None = None
    reply_violations: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    enrichment: Enrichment
    usage: dict = Field(default_factory=dict)
