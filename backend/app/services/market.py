"""The ranked market: every fund ranked against its peers over one window, computed once and
shared by every reader -- the headline tiles and the Leaders and quadrant tabs.

Before, each reader re-ran the ranking and AMFI's official-returns merge, and every change of
the Leaders tab's asset-class or category filter ran them again (grill report O16), although
peer medians never depend on those filters: they are computed over the whole market first.

Also the market's BREADTH, counted the one way (O14): one row per fund (its Direct plan,
when the page shows all plans), and per asset class, equity first. Counted over every class
at once, a sell-off read as mild: debt and cash funds, about a third of the pool, rise in
almost any window, so breadth could hardly fall below a third whatever equities did.
"""

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from app.classification import ASSET_CLASSES
from app.core.cache import MARKET_DATA_TTL_SECONDS, cached
from app.db import queries as db
from app.services import warm

#: The asset class the headline breadth and median tiles lead with.
HEADLINE_CLASS = "Equity"


def ranked_market(start: Optional[datetime.date], end: Optional[datetime.date], plan_type: str = "All Plans",
                  option_type: str = "All Options", vol_lookback: str = "1Y") -> pd.DataFrame:
    """The whole market (every asset class and category) ranked over the window, with AMFI's
    official returns merged in. Shared: callers filter it, never modify it. Its attrs carry
    the ranking's exclusions, window and categories_by_class.

    Noted for services.warm, which recomputes the windows in use after each sync: ~5 s each."""
    warm.note("ranked_market", start, end, plan_type, option_type, vol_lookback)
    return _ranked_market(start, end, plan_type, option_type, vol_lookback)


#: A ranked frame is ~10k rows x ~60 columns, several MB: a handful of windows and plans
#: in use at once is the real working set, not the cache's default 256. Always called with
#: all five arguments positionally, so a window has one cache key whoever asks.
@cached(ttl=MARKET_DATA_TTL_SECONDS, maxsize=16)
def _ranked_market(start: Optional[datetime.date], end: Optional[datetime.date], plan_type: str,
                   option_type: str, vol_lookback: str) -> pd.DataFrame:
    df = db.get_advanced_leaders_dataframe(plan_type=plan_type, option_type=option_type,
                                           start_date=start, end_date=end, vol_lookback=vol_lookback)
    attrs = dict(df.attrs)
    official = db.get_official_returns_by_scheme()
    if not df.empty and not official.empty:
        df = df.merge(official, on="scheme_code", how="left")
    df.attrs = attrs
    return df


warm.register("ranked_market", _ranked_market)


def filter_ranked(df: pd.DataFrame, broad_cat: Optional[str] = None, sub_cat: Optional[str] = None) -> pd.DataFrame:
    """The Leaders tab's asset-class and category filters, applied to the ranked market. The
    same rule as db.get_advanced_leaders_dataframe's own: the asset classes this page shows,
    or the older SEBI broad buckets; the SEBI category, or AMFI's raw label."""
    if df.empty:
        return df
    mask = pd.Series(True, index=df.index)
    if broad_cat and broad_cat != "All Categories":
        mask &= (df["asset_class"] == broad_cat) | (df["broad_category"] == broad_cat)
    if sub_cat and sub_cat != "All Sub-Categories":
        mask &= (df["peer_category"] == sub_cat) | (df["category"] == sub_cat)
    out = df[mask].reset_index(drop=True)
    out.attrs = dict(df.attrs)
    return out


def one_row_per_fund(df: pd.DataFrame, plan_type: Optional[str]) -> pd.DataFrame:
    """A fund's Direct and Regular plans are one portfolio. When the page shows all plans,
    each fund counts once (its Direct plan), as Category Rotation counts it; filtered to one
    plan, every row already is one fund."""
    if df.empty or (plan_type and plan_type != "All Plans"):
        return df
    return db._one_row_per_fund(df)


def breadth(part: pd.DataFrame) -> Dict[str, Any]:
    """How many funds rose and fell over the window, and the median and mean fund's return."""
    r = part["period_return_pct"].dropna() if not part.empty else pd.Series(dtype=float)
    return {
        "funds": int(len(r)),
        "advancers": int((r > 0).sum()),
        "decliners": int((r < 0).sum()),
        "unchanged": int((r == 0).sum()),
        "median_return": float(r.median()) if len(r) else None,
        "mean_return": float(r.mean()) if len(r) else None,
    }


def market_breadth(pool: pd.DataFrame) -> Dict[str, Any]:
    """Breadth over the whole market, over the headline class, and per asset class (in the
    page's order). `pool` is one row per fund (one_row_per_fund)."""
    classes: List[Dict[str, Any]] = []
    if not pool.empty:
        present = set(pool["asset_class"].dropna())
        for cls in [c for c in ASSET_CLASSES if c in present]:
            classes.append({"asset_class": cls, **breadth(pool[pool["asset_class"] == cls])})
    headline = pool[pool["asset_class"] == HEADLINE_CLASS] if not pool.empty else pool
    return {"market": breadth(pool), "headline": {"asset_class": HEADLINE_CLASS, **breadth(headline)},
            "by_asset_class": classes}
