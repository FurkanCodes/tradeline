"""The ideal customer profile (ICP) the scorer applies.

Kept as plain text in one place so sales can read and change the rubric
without touching code, and so the scoring system prompt is a stable prefix
that caches across a batch of leads.
"""

from __future__ import annotations

AGENCY = "Tradeline Growth"  # fictional agency the replies are written for

ICP_RUBRIC = """\
## Who we serve
B2B manufacturers, distributors and industrial suppliers (valves, fasteners, bearings, hydraulics,
electrical, MRO, packaging, chemicals, components) that sell to other businesses and want to grow
eCommerce revenue: launching or replatforming a B2B store, dealer/customer portals, catalog and
product data, quote-to-order, ERP integration, search and conversion.

## What makes a strong fit (signals)
- b2b_model: sells to businesses (contractors, OEMs, dealers, plants, resellers), not consumers.
- company_size: employees, locations, warehouses, revenue band or sales team size.
- catalog_complexity: many SKUs (roughly 1,000+), variants, configurable or spec-heavy products,
  customer-specific pricing.
- platform: current or target platform (Shopify / Shopify Plus, BigCommerce, Magento / Adobe
  Commerce, Salesforce Commerce, WooCommerce, custom) or a replatforming project.
- budget: a budget is set, approved or being planned.
- timeline: a launch date, quarter or deadline.
- pain_point: a concrete problem we solve (slow site, manual quoting, no online ordering, poor search).
A signal may also count against fit (e.g. a tiny catalog); say so in its detail.

## Tiers
- A: clear fit and active intent: a B2B manufacturer/distributor/industrial supplier with a
  meaningful catalog AND a concrete project (platform or pain point) AND a budget or timeline.
- B: clear fit with a real need, but no budget/timeline yet, a modest catalog, or the company cannot
  be verified (free-mail address, no company page) even though the message is strong.
- C: weak fit: very small operation, vague "send info" request, mostly direct-to-consumer with a
  minor wholesale side, or a services business with no product catalog.
- D: not a fit, or any disqualifier applies.

## Disqualifiers (any one forces tier D)
- student_or_job_seeker: a student project, internship or job application.
- vendor_pitch: someone selling services or tools to us (SEO, leads, development outsourcing...).
- spam: unsolicited bulk content, scams, crypto, link schemes, gibberish.
- competitor: another eCommerce or digital agency fishing for our process, pricing or clients.
- b2c_only: sells only to consumers, with no B2B or wholesale business at all.
Only list a disqualifier that the sources clearly show. A mostly-B2C company with a real wholesale
program is not b2c_only (that is tier C).

## Next action
- call_within_24h: tier A.
- reply_and_qualify: tier B.
- nurture: tier C.
- no_action: tier D.
"""

# Consumer mailbox providers: the domain says nothing about the sender's company,
# so there is no company page to fetch.
FREE_MAIL = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com", "hotmail.com", "live.com",
    "msn.com", "aol.com", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com", "gmx.com",
    "gmx.de", "gmx.net", "mail.com", "yandex.com", "yandex.ru", "web.de", "zoho.com", "fastmail.com",
    "hey.com", "qq.com", "163.com",
})
