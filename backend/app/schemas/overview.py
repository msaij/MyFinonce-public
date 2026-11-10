import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel


class OverviewStats(BaseModel):
    """Backs GET /api/overview/stats -- db.get_market_overview_stats()."""

    #: Every scheme ever listed, including matured and wound-up ones.
    total_schemes: int
    #: Those still publishing NAVs -- what "the market" means on this page today.
    active_schemes: int
    total_amcs: int
    min_date: Optional[datetime.date]
    max_date: Optional[datetime.date]
    #: Schemes whose returns are averaged (Growth-type plans), and the IDCW plans left out.
    returns_pool: int
    idcw_excluded: int
    asset_classes: List[str]
    asset_dist: List[Dict[str, Any]]  # asset_class, count, avg_/med_/n_ per horizon, aum_cr, aum_share_pct
    amc_aum: List[Dict[str, Any]]  # fund_house, aum_cr, share_pct, funds -- AMFI's reported assets
    amc_scorecard: List[Dict[str, Any]]  # fund_house, ranked_schemes, median_alpha_1y, beat_peers_pct, ...
    aum_total_cr: Optional[float]
    aum_as_of: Optional[datetime.date]


class Breadth(BaseModel):
    """How many funds rose and fell over the window, one row per fund, and the median and
    mean fund's return. `asset_class` is None for the whole market."""

    asset_class: Optional[str] = None
    funds: int
    advancers: int
    decliners: int
    unchanged: int
    median_return: Optional[float]
    mean_return: Optional[float]


class PulseKpis(BaseModel):
    """Backs GET /api/overview/pulse-kpis: the page-wide headline tiles for the date window,
    over the same fair pool the Leaders tab ranks (whole window, no IDCW payouts). Breadth
    and medians count each fund once (services.market.one_row_per_fund)."""

    #: The whole market, every asset class.
    ranked_funds: int
    advancers: int
    decliners: int
    unchanged: int
    median_return: Optional[float]
    mean_return: Optional[float]
    #: The class the breadth and median tiles lead with (Equity), and every class.
    headline: Breadth
    by_asset_class: List[Breadth]
    top_alpha: Optional[Dict[str, Any]]
    leading_category: Optional[Dict[str, Any]]
    lagging_category: Optional[Dict[str, Any]]
    excluded_partial_window: int
    excluded_idcw: int
    first_nav_date: Optional[datetime.date]
    last_nav_date: Optional[datetime.date]
