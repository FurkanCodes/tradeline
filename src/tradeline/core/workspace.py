"""The company this Tradeline install works for: who they are, what they sell, how they qualify leads.

Every system's prompts are built from a ``Workspace`` instead of hard-coded text, so the same
code serves a fastener distributor, a packaging supplier or a lab-equipment maker. A company
sets it up in the console (Settings → Company); until it does, ``TEMPLATE`` (an industrial
distributor, the profile the eval sets were labeled against) is used.

Pipelines take ``ws`` explicitly. Queue handlers load it once per job with ``load()``; evals and
tests pass nothing and get ``TEMPLATE``, so they never need a database.
"""

from __future__ import annotations

import re
from typing import Any

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from tradeline.core.db import connect

_KEY = re.compile(r"^[a-z][a-z0-9_]{1,47}$")


class Profile(BaseModel):
    company_name: str = Field(min_length=1, max_length=120)
    what_we_sell: str = Field(min_length=3, max_length=600,
                              description="One or two sentences: products, and who buys them")
    customers: str = Field(min_length=3, max_length=600, description="Who your customers are")
    sales_signature: str = Field("Inside Sales", max_length=120, description="How quote replies are signed")
    currency: str = Field("USD", pattern=r"^[A-Z]{3}$")
    reply_tone: str = Field("friendly and professional", max_length=200)
    website: str = Field("", max_length=300)


class Attribute(BaseModel):
    name: str = Field(description="snake_case key, e.g. thread_size")
    description: str = Field(max_length=300, description="What it is, with example values")
    required: bool = False

    @field_validator("name")
    @classmethod
    def _key(cls, v: str) -> str:
        v = v.strip().lower().replace(" ", "_").replace("-", "_")
        if not _KEY.match(v):
            raise ValueError("use lowercase letters, digits and _ (e.g. thread_size)")
        return v


class ProductType(BaseModel):
    key: str
    label: str = Field(min_length=1, max_length=80)
    attributes: list[Attribute] = Field(min_length=1, max_length=40)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        v = v.strip().lower().replace(" ", "_").replace("-", "_")
        if not _KEY.match(v):
            raise ValueError("use lowercase letters, digits and _ (e.g. ball_valve)")
        return v


class Disqualifier(BaseModel):
    kind: str
    description: str = Field(max_length=300)

    @field_validator("kind")
    @classmethod
    def _key(cls, v: str) -> str:
        v = v.strip().lower().replace(" ", "_").replace("-", "_")
        if not _KEY.match(v):
            raise ValueError("use lowercase letters, digits and _ (e.g. vendor_pitch)")
        return v


class LeadCriteria(BaseModel):
    who_we_serve: str = Field(min_length=3, max_length=2000)
    strong_signals: str = Field(min_length=3, max_length=3000,
                                description="What makes a lead a strong fit, one per line")
    tier_a: str = Field(min_length=3, max_length=600)
    tier_b: str = Field(min_length=3, max_length=600)
    tier_c: str = Field(min_length=3, max_length=600)
    disqualifiers: list[Disqualifier] = Field(max_length=20)


class Workspace(BaseModel):
    profile: Profile
    product_types: list[ProductType] = Field(max_length=200)
    leads: LeadCriteria
    reviewed: list[str] = Field(default_factory=list, description="Parts the company has saved itself")

    # ---- prompt text ---------------------------------------------------------------------

    def company_line(self) -> str:
        p = self.profile
        return f"{p.company_name}: {p.what_we_sell} Customers: {p.customers}"

    def taxonomy_prompt(self) -> str:
        lines = []
        for t in self.product_types:
            lines.append(f"## {t.key} ({t.label})")
            for a in t.attributes:
                lines.append(f"- {a.name}{' [required]' if a.required else ''}: {a.description}")
            lines.append("")
        return "\n".join(lines)

    def lead_rubric(self) -> str:
        c = self.leads
        dq = "\n".join(f"- {d.kind}: {d.description}" for d in c.disqualifiers)
        return f"""## Who we serve
{c.who_we_serve}

## What makes a strong fit (signals)
{c.strong_signals}
A signal may also count against fit; say so in its detail.

## Tiers
- A: {c.tier_a}
- B: {c.tier_b}
- C: {c.tier_c}
- D: not a fit, or any disqualifier applies.

## Disqualifiers (any one forces tier D)
{dq}
Only list a disqualifier that the sources clearly show.

## Next action
- call_within_24h: tier A.
- reply_and_qualify: tier B.
- nurture: tier C.
- no_action: tier D.
"""


# ---- the template: an industrial distributor (what the eval sets are labeled against) --------

def _a(name: str, description: str, required: bool = False) -> Attribute:
    return Attribute(name=name, description=description, required=required)


TEMPLATE = Workspace(
    profile=Profile(
        company_name="Tradeline Supply",
        what_we_sell="An industrial distributor of valves, hydraulic fittings, bearings, fasteners and "
                     "electric motors.",
        customers="Maintenance teams, contractors, OEMs and plants that buy for business use.",
        sales_signature="Inside Sales",
    ),
    product_types=[
        ProductType(key="ball_valve", label="Ball Valves", attributes=[
            _a("size", "Nominal pipe size, e.g. 1/2 in, DN15", True),
            _a("body_material", "e.g. 316 stainless steel, brass, carbon steel", True),
            _a("end_connection", "e.g. FNPT threaded, socket weld, flanged ANSI 150", True),
            _a("pressure_rating", "e.g. 1000 psi WOG, PN40", True),
            _a("max_temperature", "Maximum service temperature"),
            _a("seat_material", "e.g. PTFE, RPTFE"),
            _a("port", "full port or standard port"),
            _a("operation", "e.g. lever, pneumatic actuator, gear"),
        ]),
        ProductType(key="hydraulic_fitting", label="Hydraulic Fittings", attributes=[
            _a("fitting_type", "e.g. straight adapter, 90 degree elbow, tee", True),
            _a("end_1", "First end: thread type and size, e.g. -08 JIC male", True),
            _a("end_2", "Second end: thread type and size, e.g. -08 ORB male", True),
            _a("material", "e.g. zinc-plated steel, 316 stainless", True),
            _a("max_pressure", "Maximum working pressure"),
        ]),
        ProductType(key="bearing", label="Bearings", attributes=[
            _a("bearing_type", "e.g. deep groove ball, tapered roller, needle", True),
            _a("bore_diameter", "Inner diameter", True),
            _a("outer_diameter", "Outer diameter", True),
            _a("width", "Width", True),
            _a("seal_type", "e.g. 2RS rubber seals, ZZ metal shields, open"),
            _a("dynamic_load_rating", "Basic dynamic load rating, e.g. 14 kN"),
            _a("designation", "Bearing number, e.g. 6205-2RS"),
        ]),
        ProductType(key="fastener", label="Bolts & Screws", attributes=[
            _a("fastener_type", "e.g. hex head cap screw, socket head cap screw", True),
            _a("thread_size", "e.g. M10 x 1.5, 3/8-16 UNC", True),
            _a("length", "Length", True),
            _a("material", "e.g. alloy steel, 18-8 stainless", True),
            _a("grade", "Strength grade or property class, e.g. Grade 8, 10.9"),
            _a("finish", "e.g. zinc plated, black oxide, plain"),
            _a("standard", "e.g. DIN 933, ISO 4017, ASME B18.2.1"),
        ]),
        ProductType(key="electric_motor", label="Electric Motors", attributes=[
            _a("power", "Rated output, e.g. 2 HP, 1.5 kW", True),
            _a("voltage", "e.g. 208-230/460 V", True),
            _a("phase", "single phase or three phase", True),
            _a("speed", "Rated speed, e.g. 1800 rpm", True),
            _a("frame", "e.g. NEMA 56C, IEC 90L"),
            _a("enclosure", "e.g. TEFC, ODP"),
            _a("frequency", "e.g. 60 Hz"),
            _a("efficiency_class", "e.g. NEMA Premium, IE3"),
        ]),
    ],
    leads=LeadCriteria(
        who_we_serve="Businesses that buy industrial parts for their own operations or products: maintenance and "
                     "reliability teams at plants, mechanical and electrical contractors, OEMs building machines, "
                     "and resellers. Best accounts buy repeatedly and value fast, correct quotes.",
        strong_signals="\n".join([
            "- b2b_model: buys for a business (plant, contractor, OEM, reseller), not for personal use.",
            "- product_fit: needs valves, hydraulic fittings, bearings, fasteners or electric motors.",
            "- volume: quantities, recurring or blanket orders, number of plants, lines or machines.",
            "- urgency: a breakdown, shutdown, project start or delivery date.",
            "- account_potential: company size, purchasing team, approved-vendor process or credit application.",
        ]),
        tier_a="clear fit and active demand: a business buying our product lines with a concrete quantity, project "
               "or deadline, or a large account opening.",
        tier_b="clear fit with a real need, but no quantity or timeline yet, or the company cannot be verified.",
        tier_c="weak fit: a one-off small purchase, a vague request for a catalog, or products we mostly don't sell.",
        disqualifiers=[
            Disqualifier(kind="student_or_job_seeker",
                         description="a student project, internship or job application."),
            Disqualifier(kind="vendor_pitch", description="someone selling their own services or products to us."),
            Disqualifier(kind="spam", description="unsolicited bulk content, scams, crypto, link schemes, gibberish."),
            Disqualifier(kind="competitor", description="another distributor fishing for our pricing or customers."),
            Disqualifier(kind="consumer_only", description="a private consumer buying for personal use."),
        ],
    ),
)


# The lead eval set was labeled for an eCommerce agency that serves companies like the one above,
# so the lead eval runs against this workspace, not TEMPLATE. Do not change it without relabeling.
LEADS_EVAL = Workspace(
    profile=Profile(
        company_name="Tradeline Growth",
        what_we_sell="An eCommerce growth agency for B2B manufacturers, distributors and industrial suppliers.",
        customers="B2B manufacturers, distributors and industrial suppliers growing eCommerce revenue.",
        sales_signature="The Tradeline Growth team",
    ),
    product_types=[],
    leads=LeadCriteria(
        who_we_serve="Tradeline Growth, an eCommerce growth agency. We serve B2B manufacturers, distributors "
                     "and industrial suppliers (valves, fasteners, bearings, hydraulics, electrical, MRO, "
                     "packaging, chemicals, components) that sell to other businesses and want to grow eCommerce "
                     "revenue: launching or replatforming a B2B store, dealer/customer portals, catalog and "
                     "product data, quote-to-order, ERP integration, search and conversion.",
        strong_signals="""- b2b_model: sells to businesses (contractors, OEMs, dealers, plants), not consumers.
- company_size: employees, locations, warehouses, revenue band or sales team size.
- catalog_complexity: many SKUs (roughly 1,000+), variants, configurable or spec-heavy products,
  customer-specific pricing.
- platform: current or target platform (Shopify / Shopify Plus, BigCommerce, Magento / Adobe
  Commerce, Salesforce Commerce, WooCommerce, custom) or a replatforming project.
- budget: a budget is set, approved or being planned.
- timeline: a launch date, quarter or deadline.
- pain_point: a concrete problem we solve (slow site, manual quoting, no online ordering, poor search).""",
        tier_a="clear fit and active intent: a B2B manufacturer/distributor/industrial supplier with a "
               "meaningful catalog AND a concrete project (platform or pain point) AND a budget or timeline.",
        tier_b="clear fit with a real need, but no budget/timeline yet, a modest catalog, or the company cannot "
               "be verified (free-mail address, no company page) even though the message is strong.",
        tier_c="weak fit: very small operation, vague \"send info\" request, mostly direct-to-consumer with a "
               "minor wholesale side, or a services business with no product catalog.",
        disqualifiers=[
            Disqualifier(kind="student_or_job_seeker",
                         description="a student project, internship or job application."),
            Disqualifier(kind="vendor_pitch",
                         description="someone selling services or tools to us (SEO, leads, dev outsourcing...)."),
            Disqualifier(kind="spam", description="unsolicited bulk content, scams, crypto, link schemes, gibberish."),
            Disqualifier(kind="competitor",
                         description="another eCommerce or digital agency fishing for our process or clients."),
            Disqualifier(kind="b2c_only",
                         description="sells only to consumers, with no B2B or wholesale business at all. A mostly-B2C "
                                     "company with a real wholesale program is not b2c_only (that is tier C)."),
        ],
    ),
)

# Disqualifiers that make sense for any B2B seller; offered when a company starts from scratch.
COMMON_DISQUALIFIERS = [
    Disqualifier(kind="student_or_job_seeker", description="a student project, internship or job application."),
    Disqualifier(kind="vendor_pitch", description="someone selling their own services or tools to us."),
    Disqualifier(kind="spam", description="unsolicited bulk content, scams, crypto, link schemes, gibberish."),
    Disqualifier(kind="competitor", description="a competitor fishing for our pricing, process or customers."),
    Disqualifier(kind="consumer_only", description="a private consumer buying for personal use, not a business."),
]


# ---- storage ---------------------------------------------------------------------------------------

_DB_KEY = "workspace"


def is_configured() -> bool:
    with connect() as conn:
        return conn.execute("SELECT 1 FROM app_config WHERE key = %s", (_DB_KEY,)).fetchone() is not None


def load() -> Workspace:
    """The company's workspace from the database, or the template if it was never set up."""
    with connect() as conn:
        row = conn.execute("SELECT value FROM app_config WHERE key = %s", (_DB_KEY,)).fetchone()
    return TEMPLATE if row is None else Workspace.model_validate(row["value"])


def save(ws: Workspace, actor: str) -> Workspace:
    keys = [t.key for t in ws.product_types]
    if len(keys) != len(set(keys)):
        raise ValueError("two product types have the same key")
    for t in ws.product_types:
        names = [a.name for a in t.attributes]
        if len(names) != len(set(names)):
            raise ValueError(f"{t.label}: two attributes have the same name")
    with connect() as conn:
        conn.execute(
            """INSERT INTO app_config (key, value, updated_by) VALUES (%s, %s, %s)
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
                   updated_at = now()""", (_DB_KEY, Jsonb(ws.model_dump()), actor))
        conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('core', %s, %s, %s)",
                     (actor, "workspace.save", Jsonb({"company": ws.profile.company_name,
                                                      "product_types": keys})))
    return ws


PARTS = ("profile", "product_types", "leads")


def starter_leads(profile: Profile) -> LeadCriteria:
    """Generic lead criteria for a company that has only described itself so far."""
    return LeadCriteria(
        who_we_serve=f"{profile.company_name}. {profile.what_we_sell} Our customers: {profile.customers}",
        strong_signals="\n".join([
            "- b2b_model: buys for a business, not for personal use.",
            "- need: a concrete product need, project or problem we can solve.",
            "- volume: quantities, recurring orders, number of sites or team size.",
            "- budget: a budget is set, approved or being planned.",
            "- timeline: a date, quarter or deadline.",
        ]),
        tier_a="clear fit and active intent: the kind of business we serve, a concrete need, and a budget or "
               "timeline.",
        tier_b="clear fit with a real need, but no budget or timeline yet, or the company cannot be verified.",
        tier_c="weak fit: very small, a vague request, or only partly the kind of business we serve.",
        disqualifiers=list(COMMON_DISQUALIFIERS),
    )


def patch(part: str, value: Any, actor: str) -> Workspace:
    """Replace one part ('profile', 'product_types' or 'leads') of the current workspace.

    The first save must be the company profile. It starts a blank workspace (no product types,
    generic lead criteria) rather than inheriting the industrial template.
    """
    if part not in PARTS:
        raise ValueError(f"unknown part {part}")
    if not is_configured():
        if part != "profile":
            raise ValueError("describe your company first (Settings → Company)")
        profile = Profile.model_validate(value)
        return save(Workspace(profile=profile, product_types=[], leads=starter_leads(profile),
                              reviewed=["profile"]), actor)
    data = load().model_dump()
    data[part] = value
    data["reviewed"] = sorted({*data.get("reviewed", []), part})
    return save(Workspace.model_validate(data), actor)
