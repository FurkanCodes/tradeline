"""Lead-scoring constants that do not depend on the company.

The ideal customer profile (ICP) itself is per company: ``Workspace.leads``, rendered by
``Workspace.lead_rubric()`` (Settings → Company in the console).
"""

from __future__ import annotations

from tradeline.core.workspace import LEADS_EVAL

# The rubric used to live here as fixed text. It now comes from the company's workspace
# (``Workspace.lead_rubric()``); these names keep the template's rendering for old imports.
AGENCY = LEADS_EVAL.profile.company_name
ICP_RUBRIC = LEADS_EVAL.lead_rubric()

# Consumer mailbox providers: the domain says nothing about the sender's company,
# so there is no company page to fetch.
FREE_MAIL = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com", "hotmail.com", "live.com",
    "msn.com", "aol.com", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com", "gmx.com",
    "gmx.de", "gmx.net", "mail.com", "yandex.com", "yandex.ru", "web.de", "zoho.com", "fastmail.com",
    "hey.com", "qq.com", "163.com",
})
