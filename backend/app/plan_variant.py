"""Plans of a fund that are not the fund as an investor can buy it today.

AMFI lists, beside a fund's Direct/Regular x Growth/IDCW plans, plans that hold other
money: unclaimed dividends and redemptions the AMC must park (with an "Investor Education"
share), bonus options that pay gains as bonus units, and the Retail and Institutional plans
closed before the 2012 restructuring. Their NAVs are real, but they are not peers: an
"Above 3 Years" unclaimed plan sits at a fixed 1000 (a 0% return in every median it joins),
and a bonus option's NAV drops on every bonus issue.

AMFI's daily file names them only by the fund's base name ("Invesco India Liquid Fund"),
often with Plan "Direct Plan" and Option "Growth", so the name alone cannot tell them from
the fund itself. The history report's full name can ("Invesco India Liquid Fund - Unclaimed
Dividend Plan - Above 3 Years"); the variant is read from whatever text a row carries and
kept on the scheme (schemes.plan_variant), so the daily file's short name cannot lose it.

Every name containing "retail" or "institutional" in the scheme master (1,347 on
2026-11-24) is one of those legacy plans, so the words are matched as they stand.
"""

from __future__ import annotations

import re
from typing import Optional

UNCLAIMED = "unclaimed"
BONUS = "bonus"
LEGACY = "legacy"

# Checked in this order: an "Unclaimed ... Retail Plan" is unclaimed money first.
_RULES = (
    (UNCLAIMED, re.compile(r"\bunclaimed\b|investor\s*education", re.I)),
    (BONUS, re.compile(r"\bbonus\b", re.I)),
    (LEGACY, re.compile(r"\bretail\b|\binstitutional\b", re.I)),
)

#: The same rules in PostgreSQL's regex dialect (\m and \M are its word boundaries), for
#: the migration that labels names already stored in full. Kept beside the Python ones so
#: the two cannot drift apart unnoticed (tests/test_plan_variant.py compares them).
SQL_RULES = (
    (UNCLAIMED, r"\munclaimed\M|investor\s*education"),
    (BONUS, r"\mbonus\M"),
    (LEGACY, r"\mretail\M|\minstitutional\M"),
)

#: How a variant reads after the fund's name, where one is shown.
LABELS = {
    UNCLAIMED: "Unclaimed plan",
    BONUS: "Bonus option",
    LEGACY: "Legacy plan",
}


def detect(*texts: Optional[str]) -> Optional[str]:
    """The variant the given texts (a scheme name, AMFI's Plan and Option columns) name,
    or None for an ordinary plan."""
    text = " ".join(t for t in texts if t)
    if not text:
        return None
    return next((variant for variant, rx in _RULES if rx.search(text)), None)
