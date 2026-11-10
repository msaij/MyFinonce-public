import datetime

from fastapi import APIRouter

from app.core import params
from app.core.serialize import df_to_records, sanitize_floats
from app.db import fund_list
from app.db import queries as db
from app.schemas.overview import OverviewStats, PulseKpis
from app.services import leaders as leaders_service
from app.services import market

router = APIRouter(prefix="/api/overview", tags=["overview"])


@router.get("/stats", response_model=OverviewStats)
def stats(plan_type: str = "All Plans", option_type: str = "All Options") -> OverviewStats:
    s = db.get_market_overview_stats(plan_type=params.plan_type(plan_type), option_type=params.option_type(option_type))
    return OverviewStats(
        total_schemes=s["total_schemes"],
        active_schemes=s["active_schemes"],
        total_amcs=s["total_amcs"],
        min_date=s["min_date"],
        max_date=s["max_date"],
        returns_pool=s["returns_pool"],
        idcw_excluded=s["idcw_excluded"],
        asset_classes=s["asset_classes"],
        asset_dist=df_to_records(s["asset_dist"]),
        amc_aum=df_to_records(s["amc_aum"]),
        amc_scorecard=df_to_records(s["amc_scorecard"]),
        aum_total_cr=s["aum_total_cr"],
        aum_as_of=s["aum_as_of"],
    )


@router.get("/pulse-kpis", response_model=PulseKpis)
def pulse_kpis(
    start_date: datetime.date,
    end_date: datetime.date,
    plan_type: str = "All Plans",
    option_type: str = "All Options",
) -> PulseKpis:
    """The headline tiles, over the whole market for the window -- deliberately independent
    of the Leaders tab's own asset-class and category filters, which used to move them.

    From the same cached ranking the Leaders tab reads (services.market.ranked_market).
    Breadth, medians and the leading category count each fund once; the breadth and median
    tiles lead with equity (`headline`), every class is in `by_asset_class`."""
    plan = params.plan_type(plan_type)
    df = market.ranked_market(params.window_date(start_date, "start_date"), params.window_date(end_date, "end_date"),
                              plan, params.option_type(option_type), "1Y")
    exclusions = dict(df.attrs.get("exclusions", {}))
    window = dict(df.attrs.get("window", {}))
    res = leaders_service.build_leaders_dataset(df)
    pool = market.one_row_per_fund(res["rows"], plan)
    b = market.market_breadth(pool)
    leading, lagging = leaders_service.category_extremes(pool)
    whole = b["market"]
    return PulseKpis(
        ranked_funds=whole["funds"],
        advancers=whole["advancers"],
        decliners=whole["decliners"],
        unchanged=whole["unchanged"],
        median_return=sanitize_floats(whole["median_return"]),
        mean_return=sanitize_floats(whole["mean_return"]),
        headline=sanitize_floats(b["headline"]),
        by_asset_class=sanitize_floats(b["by_asset_class"]),
        top_alpha=sanitize_floats(res["top_alpha"]),
        leading_category=sanitize_floats(leading),
        lagging_category=sanitize_floats(lagging),
        excluded_partial_window=exclusions.get("partial_window", 0),
        excluded_idcw=exclusions.get("idcw", 0),
        first_nav_date=window.get("first_nav_date"),
        last_nav_date=window.get("last_nav_date"),
    )


@router.get("/macro-trend")
def macro_trend(
    start_date: datetime.date,
    end_date: datetime.date,
    plan_type: str = "All Plans",
    option_type: str = "All Options",
) -> list[dict]:
    df = db.get_macro_asset_class_trend(params.window_date(start_date, "start_date"), params.window_date(end_date, "end_date"),
                                        plan_type=params.plan_type(plan_type), option_type=params.option_type(option_type))
    return df_to_records(df)


@router.get("/all-funds")
def all_funds(plan_type: str = "All Plans", option_type: str = "All Options") -> list[dict]:
    return sanitize_floats(fund_list.all_funds(plan_type=params.plan_type(plan_type), option_type=params.option_type(option_type)))


@router.get("/category-matrix")
def category_matrix(broad_category: str = "All", plan_type: str = "All Plans",
                    option_type: str = "All Options") -> list[dict]:
    df = db.get_category_performance_matrix(broad_category=broad_category, plan_type=params.plan_type(plan_type),
                                            option_type=params.option_type(option_type))
    return df_to_records(df)
