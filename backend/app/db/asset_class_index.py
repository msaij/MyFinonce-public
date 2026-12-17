"""The Overview's asset-class lines: one daily index per asset class, stored, rebuilt after a sync.

How each class's index moves -- the convention fund-category averages are built on:

  * Every fund counts, from the first month it was priced at the month's start, including
    funds that have since matured or closed: they were the market then. Left out, twenty
    years of history describes only the survivors. Unclaimed, bonus and legacy plans and
    segregated portfolios (side-pockets, not funds anyone picks) are not funds of the class.
  * Equal-weighted at the start of each month and held through it: the class's value on a
    day is the average, over that month's basket, of each fund's NAV relative to its NAV
    at the month's start, a fund that did not publish that day counting at its last NAV.
    A launch joins at the next month's start, with no jump; a closure stops counting at
    its last NAV. Held through the month, a one-day error AMFI publishes and corrects nets
    to nothing.
  * Months chain: each starts where the last ended. A window is the ratio of two levels,
    as with any published index, so every window agrees with every other.

NAVs are split-adjusted (nav_adjusted). A fund-month whose NAV moves more than
ERROR_FACTOR times either way is a figure AMFI got wrong, not a return -- UTI F I I F
Series II published 102410.0 for a Rs 10 plan in April 2009, which on its own put the Debt
line up 4,988% that month -- and is left out of that month's average. Real events are far
inside that bound: a credit write-down (DHFL Medium Term -51%), a recovery (Bank of India
Credit Risk +123%), an FMP's payout.

Days on which under THIN_SHARE of the basket published (weekends for most classes; the day
overseas funds have not yet reported) carry a level like any other but are not shown.

Each Plan/Option filter the page offers is its own stored index (plan_key, option_key); with all
plans shown each fund counts once, as its Direct plan, the Overview's rule everywhere; the
Option filter, as everywhere on the Overview, never mixes IDCW plans into a return average.
"""

from __future__ import annotations

import bisect
import datetime
import logging
import math
import time
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from app.db import bulk
from app.db import queries as db
from app.db.connection import WRITE_LOCK, bump_data_version, get_connection

logger = logging.getLogger(__name__)

#: A fund joins a month's basket only if it was priced within this many days of the month's start.
JOIN_GAP_DAYS = 10
#: A fund-month moving more than this many times, up or down, is a data error (see above).
ERROR_FACTOR = 10.0
#: The share of the basket that must publish for a day to be shown.
THIN_SHARE = 0.6
ALL_PLANS = "All Plans"
ALL_OPTIONS = "All Options"
IDCW = "IDCW"
#: Rebuilding reads every NAV of every fund since 2006; its own timeout, as the split scan has.
REBUILD_TIMEOUT = "20min"

#: A category's period is shown only when its basket held at least this many funds when it began.
MIN_CATEGORY_FUNDS = 3
#: Longest window shown month by month, then quarter by quarter; past that, year by year.
MONTHLY_UP_TO_DAYS = 400
QUARTERLY_UP_TO_DAYS = 1461

_SQL = """
WITH m AS MATERIALIZED (
    SELECT * FROM unnest(%(codes)s::bigint[], %(grp)s::int[], %(cgrp)s::int[]) AS m(scheme_code, grp, cgrp)
),
n AS MATERIALIZED (
    SELECT a.scheme_code, a.nav_date, a.nav, date_trunc('month', a.nav_date)::date AS mon
    FROM nav_adjusted a JOIN m ON m.scheme_code = a.scheme_code
    WHERE a.nav > 0 AND (%(read_from)s::date IS NULL OR a.nav_date >= %(read_from)s::date)
),
-- Each fund's last NAV in each month it published; the next month's basket starts from it.
month_end AS (
    SELECT DISTINCT ON (scheme_code, mon) scheme_code, mon, nav_date AS last_date, nav AS last_nav
    FROM n ORDER BY scheme_code, mon, nav_date DESC
),
base AS MATERIALIZED (
    SELECT scheme_code, (mon + interval '1 month')::date AS mon, last_nav AS base_nav
    FROM month_end
    WHERE last_date >= (mon + interval '1 month')::date - %(gap)s
      AND (%(first_month)s::date IS NULL OR mon + interval '1 month' >= %(first_month)s::date)
),
ratio AS MATERIALIZED (
    SELECT n.scheme_code, n.mon, n.nav_date, n.nav / b.base_nav AS r
    FROM n JOIN base b ON b.scheme_code = n.scheme_code AND b.mon = n.mon
),
-- A fund-month that moved more than ERROR_FACTOR either way: a data error, left out.
bad AS MATERIALIZED (
    SELECT scheme_code, mon FROM ratio GROUP BY 1, 2 HAVING max(abs(ln(r))) > %(bound)s
),
step AS MATERIALIZED (
    SELECT r.scheme_code, r.mon, r.nav_date,
           r.r - COALESCE(lag(r.r) OVER (PARTITION BY r.scheme_code, r.mon ORDER BY r.nav_date), 1.0) AS delta
    FROM ratio r
    WHERE NOT EXISTS (SELECT 1 FROM bad WHERE bad.scheme_code = r.scheme_code AND bad.mon = r.mon)
),
kept AS MATERIALIZED (
    SELECT b.scheme_code, b.mon FROM base b
    WHERE NOT EXISTS (SELECT 1 FROM bad WHERE bad.scheme_code = b.scheme_code AND bad.mon = b.mon)
)
-- The asset classes, by day: each fund's ratio steps, and each month's basket.
SELECT 'day' AS kind, m.grp AS g, s.nav_date AS d, sum(s.delta) AS delta, count(*) AS n
FROM step s JOIN m USING (scheme_code) GROUP BY 2, 3
UNION ALL
SELECT 'basket', m.grp, k.mon, NULL, count(*) FROM kept k JOIN m USING (scheme_code) GROUP BY 2, 3
UNION ALL
-- The categories, by month only: the month's steps summed, and its basket.
SELECT 'cmonth', m.cgrp, s.mon, sum(s.delta), count(*) FROM step s JOIN m USING (scheme_code)
WHERE m.cgrp >= 0 GROUP BY 2, 3
UNION ALL
SELECT 'cbasket', m.cgrp, k.mon, NULL, count(*) FROM kept k JOIN m USING (scheme_code)
WHERE m.cgrp >= 0 GROUP BY 2, 3
"""


def _funds() -> pd.DataFrame:
    """Every fund that may count: asset class, SEBI category, plan and option keys, IDCW flag,
    and `once` -- whether it is the plan that stands for its fund when all plans are shown."""
    from app.classification import classify, is_idcw, sebi_category

    con = get_connection()
    try:
        u = db._fetchdf(con.execute("""
            SELECT scheme_code, scheme_name, category, broad_category, plan_type, option_type
            FROM summary_table
            WHERE plan_variant IS NULL AND scheme_name !~* 'segregat'
        """))
    finally:
        con.close()
    if u.empty:
        return u.assign(asset_class=[], peer_category=[], plan_key=[], option_key=[], idcw=[], once=[])
    names = u["scheme_name"].tolist()
    u["asset_class"] = [classify(c, b, nm) for c, b, nm in zip(u["category"], u["broad_category"], names)]
    u["peer_category"] = [sebi_category(c) for c in u["category"]]
    u["plan_key"] = [db._plan_key(p) for p in u["plan_type"]]
    u["option_key"] = [db._plan_key(o) for o in u["option_type"]]
    u["idcw"] = [bool(is_idcw(o, nm)) for o, nm in zip(u["option_type"], names)]
    # A fund's Direct and Regular plans are one portfolio: with all plans shown it counts once,
    # as its Direct plan -- the Overview's rule everywhere (queries._one_row_per_fund).
    key = u["scheme_name"].map(db.fund_name_key) + "||" + u["option_type"].fillna("").str.lower()
    order = u.assign(_k=key, _d=(u["plan_type"] != "Direct").astype(int)).sort_values(["_k", "_d"])
    u["once"] = u.index.isin(order.drop_duplicates("_k").index)
    # "Other" is the classifier's catch-all, not an asset class anyone holds a view on.
    return u[u["asset_class"] != "Other"].reset_index(drop=True)


def _variant(part: pd.DataFrame, plan: str, option: str) -> pd.DataFrame:
    """The rows of one Plan/Option filter: with all plans, each fund once; IDCW plans only
    when IDCW is asked for, never mixed into a return average otherwise."""
    if plan == ALL_PLANS:
        part = part[part["once"]]
    else:
        part = part[part["plan_key"] == plan]
    if option == IDCW:
        return part[part["idcw"]]
    part = part[~part["idcw"]]
    return part if option == ALL_OPTIONS else part[part["option_key"] == option]


def _levels(day: pd.DataFrame, basket: pd.DataFrame, level0: float = 1.0) -> pd.DataFrame:
    """One class's daily levels from its summed daily NAV-ratio steps and monthly baskets,
    starting from `level0` (the level the previous month ended on, for a partial rebuild)."""
    day = day.sort_values("d").copy()
    day["mon"] = day["d"].values.astype("datetime64[M]").astype("datetime64[ns]")
    day = day.merge(basket.rename(columns={"d": "mon", "n": "basket"})[["mon", "basket"]], on="mon", how="inner")
    if day.empty:
        return day
    # The basket's value through the month: 1 + (the sum of every fund's ratio change so far) / funds.
    day["value"] = 1.0 + day.groupby("mon")["delta"].cumsum() / day["basket"]
    month_end = day.groupby("mon")["value"].last()
    start_level = month_end.shift(1).fillna(1.0).cumprod() * level0
    day["level"] = day["mon"].map(start_level) * day["value"]
    return day[["d", "level", "n", "basket"]]


def _month_levels(steps: pd.DataFrame, basket: pd.DataFrame, level0: float = 1.0) -> pd.DataFrame:
    """One category's month-end levels: each month moves by 1 + its steps' sum / its basket."""
    b = basket.rename(columns={"n": "funds"})[["d", "funds"]]
    m = b.merge(steps[["d", "delta"]], on="d", how="left").fillna({"delta": 0.0}).sort_values("d")
    m["level"] = (1.0 + m["delta"] / m["funds"]).cumprod() * level0
    return m[["d", "level", "funds"]]


def _month_start(d: datetime.date) -> datetime.date:
    return d.replace(day=1)


def rebuild(since: Optional[datetime.date] = None) -> Dict[str, Any]:
    """Recomputes the stored indices -- each asset class by day, each category by month -- from
    nav_adjusted, in one transaction, so a page reads either the old ones or the new, never a
    mixture.

    `since` recomputes only from that date's month on, continuing from the level the month
    before ended on. That is exact, not an approximation: a month's movement depends only on
    NAVs inside it and the one NAV before it, and a split recorded later rescales a fund's
    earlier history uniformly, which leaves every earlier month's ratios as they were. So a
    daily sync, whose new and restated NAVs are all recent, needs only its own window; None
    (every night, and after a history backfill or the restore) recomputes everything."""
    began = time.time()
    first_month = _month_start(since) if since else None
    # The month before, for the NAVs each fund's first month in range starts from.
    read_from = (first_month - datetime.timedelta(days=1)).replace(day=1) if first_month else None
    funds = _funds()
    funds["grp"] = funds.groupby(["asset_class", "plan_key", "option_key", "idcw", "once"]).ngroup()
    has_cat = funds["peer_category"].notna()
    funds["cgrp"] = -1
    if has_cat.any():
        funds.loc[has_cat, "cgrp"] = funds[has_cat].groupby(
            ["asset_class", "peer_category", "plan_key", "option_key", "idcw", "once"]).ngroup()
    with WRITE_LOCK:
        con = get_connection()
        try:
            con.execute(f"SET statement_timeout = '{REBUILD_TIMEOUT}'")
            agg = db._fetchdf(con.execute(_SQL, {
                "codes": [int(c) for c in funds["scheme_code"]], "grp": [int(g) for g in funds["grp"]],
                "cgrp": [int(g) for g in funds["cgrp"]], "gap": JOIN_GAP_DAYS, "bound": math.log(ERROR_FACTOR),
                "read_from": read_from, "first_month": first_month})) if len(funds) else pd.DataFrame()
            level0: Dict[tuple, float] = {}
            cat_level0: Dict[tuple, float] = {}
            if first_month:
                level0 = {(p, o, c): float(v) for p, o, c, v in con.execute("""
                    SELECT DISTINCT ON (plan_key, option_key, asset_class) plan_key, option_key, asset_class, level
                    FROM asset_class_index WHERE nav_date < %s
                    ORDER BY plan_key, option_key, asset_class, nav_date DESC""", (first_month,)).fetchall()}
                cat_level0 = {(p, o, c, k): float(v) for p, o, c, k, v in con.execute("""
                    SELECT DISTINCT ON (plan_key, option_key, asset_class, category)
                           plan_key, option_key, asset_class, category, level
                    FROM category_index_monthly WHERE month < %s
                    ORDER BY plan_key, option_key, asset_class, category, month DESC""", (first_month,)).fetchall()}
            rows: List[tuple] = []
            cat_rows: List[tuple] = []
            if not agg.empty:
                agg["d"] = pd.to_datetime(agg["d"])
                cls_meta = (funds.drop_duplicates("grp").set_index("grp")
                            [["asset_class", "plan_key", "option_key", "idcw", "once"]])
                cat_meta = (funds[has_cat].drop_duplicates("cgrp").set_index("cgrp")
                            [["asset_class", "peer_category", "plan_key", "option_key", "idcw", "once"]])
                by_class = agg[agg["kind"].isin(["day", "basket"])].join(cls_meta, on="g")
                by_cat = agg[agg["kind"].isin(["cmonth", "cbasket"])].join(cat_meta, on="g")
                plans = [ALL_PLANS] + sorted(set(funds["plan_key"]))
                options = [ALL_OPTIONS, IDCW] + sorted(set(funds.loc[~funds["idcw"], "option_key"]) - {IDCW})
                for plan in plans:
                    for option in options:
                        for cls, g in _variant(by_class, plan, option).groupby("asset_class"):
                            sums = g.groupby(["kind", "d"], as_index=False)[["delta", "n"]].sum()
                            lv = _levels(sums[sums["kind"] == "day"], sums[sums["kind"] == "basket"],
                                         level0.get((plan, option, cls), 1.0))
                            rows += [(plan, option, cls, d.date(), float(level), int(n), int(b))
                                     for d, level, n, b in lv.itertuples(index=False)]
                        for (cls, cat), g in _variant(by_cat, plan, option).groupby(["asset_class", "peer_category"]):
                            sums = g.groupby(["kind", "d"], as_index=False)[["delta", "n"]].sum()
                            mv = _month_levels(sums[sums["kind"] == "cmonth"], sums[sums["kind"] == "cbasket"],
                                               cat_level0.get((plan, option, cls, cat), 1.0))
                            cat_rows += [(plan, option, cls, cat, d.date(), float(level), int(n))
                                         for d, level, n in mv.itertuples(index=False)]
            con.begin()
            if first_month:
                con.execute("DELETE FROM asset_class_index WHERE nav_date >= %s", (first_month,))
                con.execute("DELETE FROM category_index_monthly WHERE month >= %s", (first_month,))
            else:
                con.execute("DELETE FROM asset_class_index")
                con.execute("DELETE FROM category_index_monthly")
            bulk.upsert(con, table="asset_class_index",
                        columns=["plan_key", "option_key", "asset_class", "nav_date", "level", "funds_priced", "basket"],
                        conflict_columns=["plan_key", "option_key", "asset_class", "nav_date"],
                        rows=rows, label="asset class index")
            bulk.upsert(con, table="category_index_monthly",
                        columns=["plan_key", "option_key", "asset_class", "category", "month", "level", "funds"],
                        conflict_columns=["plan_key", "option_key", "asset_class", "category", "month"],
                        rows=cat_rows, label="category index")
            con.commit()
        except Exception:
            try:
                con.rollback()
            except Exception:
                pass
            raise
        finally:
            con.close()
    bump_data_version()
    took = time.time() - began
    scope = f"from {first_month}" if first_month else "all history"
    logger.info(f"Asset-class index rebuilt ({scope}): {len(rows):,} daily levels, "
                f"{len(cat_rows):,} category month-ends in {took:.0f}s.")
    return {"rows": len(rows), "category_rows": len(cat_rows), "seconds": round(took, 1), "scope": scope}


def _filter_keys(plan_type: Optional[str], option_type: Optional[str]) -> tuple:
    plan = ALL_PLANS if not plan_type or plan_type == ALL_PLANS else db._plan_key(plan_type)
    option = ALL_OPTIONS if not option_type or option_type == ALL_OPTIONS else (
        IDCW if str(option_type).strip().upper() == IDCW else db._plan_key(option_type))
    return plan, option


def _add_months(d: datetime.date, months: int) -> datetime.date:
    return (pd.Timestamp(d) + pd.DateOffset(months=months)).date()


def category_leadership(start: datetime.date, end: datetime.date, plan_type: str = ALL_PLANS,
                        option_type: str = ALL_OPTIONS) -> Dict[str, Any]:
    """Each category's return relative to its own asset class, period by period over the window:
    the category's index move minus its class's, in percentage points. Months for a window up
    to MONTHLY_UP_TO_DAYS, quarters up to QUARTERLY_UP_TO_DAYS, calendar years beyond -- never
    more than about twenty columns. Only periods that begin inside the window, so none is cut
    short at its start; the last runs to the window's end, and `partial_last` says when it is
    not yet over. A category shows nothing for a period it began with under MIN_CATEGORY_FUNDS.

    Relative to its OWN class, not the market: every equity category falls in a falling
    month and debt rises in almost any, so absolute returns show the market, not who led it.
    `categories` is keyed "asset class|category"."""
    span = (end - start).days
    unit = "month" if span <= MONTHLY_UP_TO_DAYS else ("quarter" if span <= QUARTERLY_UP_TO_DAYS else "year")
    step = {"month": 1, "quarter": 3, "year": 12}[unit]
    plan, option = _filter_keys(plan_type, option_type)

    first = datetime.date(start.year, ((start.month - 1) // step) * step + 1, 1)
    if first < start:  # begins before the window: start with the next whole period
        first = _add_months(first, step)
    periods: List[datetime.date] = []
    p = first
    while p <= end:
        periods.append(p)
        p = _add_months(p, step)
    if not periods:
        return {"unit": unit, "periods": [], "partial_last": False, "categories": {}}
    con = get_connection()
    try:
        cls = db._fetchdf(con.execute("""
            SELECT DISTINCT ON (asset_class, date_trunc('month', nav_date)) asset_class,
                   date_trunc('month', nav_date)::date AS month, level
            FROM asset_class_index
            WHERE plan_key = %s AND option_key = %s AND nav_date <= %s
            ORDER BY asset_class, date_trunc('month', nav_date), nav_date DESC""", (plan, option, end)))
        cat = db._fetchdf(con.execute("""
            SELECT asset_class, category, month, level, funds FROM category_index_monthly
            WHERE plan_key = %s AND option_key = %s AND month <= %s ORDER BY month""",
                                      (plan, option, _month_start(end))))
    finally:
        con.close()
    cls_series = {a: (list(g["month"]), list(g["level"])) for a, g in cls.groupby("asset_class")} if not cls.empty else {}
    cat_series = ({k: (list(g["month"]), list(g["level"]), dict(zip(g["month"], g["funds"])))
                   for k, g in cat.groupby(["asset_class", "category"])} if not cat.empty else {})

    def level_at(months: List[datetime.date], levels: List[float], month: datetime.date) -> Optional[float]:
        """The level at the end of the last month on or before `month` that had one."""
        i = bisect.bisect_right(months, month) - 1
        return levels[i] if i >= 0 else None

    def move(series: Optional[tuple], p: datetime.date, last: datetime.date) -> Optional[float]:
        """The index's move over the period [p, last]: from where it stood when the period began
        (1 if p is its very first month) to its last month-end inside it."""
        if series is None:
            return None
        months, levels = series[0], series[1]
        i_last = bisect.bisect_right(months, last) - 1
        if i_last < 0 or months[i_last] < p:
            return None  # nothing inside the period
        start = level_at(months, levels, _add_months(p, -1))
        if start is None:
            if months[0] != p:
                return None  # it began after the period did
            start = 1.0
        return levels[i_last] / start

    last_month = _month_start(end)
    out: Dict[str, List[Optional[float]]] = {}
    for (a, c), series in sorted(cat_series.items()):
        row: List[Optional[float]] = []
        for p in periods:
            last = min(_add_months(p, step - 1), last_month)
            cm, km = move(series, p, last), move(cls_series.get(a), p, last)
            if cm is None or km is None or series[2].get(p, 0) < MIN_CATEGORY_FUNDS:
                row.append(None)
            else:
                row.append(round((cm - km) * 100.0, 4))
        out[f"{a}|{c}"] = row
    period_end = _add_months(periods[-1], step) - datetime.timedelta(days=1)
    return {"unit": unit, "periods": [p.isoformat() for p in periods], "partial_last": end < period_end,
            "categories": out}


def trend(start: datetime.date, end: datetime.date, plan_type: str = ALL_PLANS,
          option_type: str = ALL_OPTIONS) -> pd.DataFrame:
    """Each class's line over [start, end], 100 at the window's start (its level on the last
    shown day on or before it), shown days only. Columns as the page has always read them."""
    columns = ["nav_date", "Asset Class", "Indexed Performance", "Funds"]
    plan, option = _filter_keys(plan_type, option_type)
    con = get_connection()
    try:
        df = db._fetchdf(con.execute("""
            WITH shown AS (
                SELECT asset_class, nav_date, level, funds_priced
                FROM asset_class_index
                WHERE plan_key = %(plan)s AND option_key = %(option)s AND nav_date <= %(end)s
                  AND funds_priced >= %(thin)s * basket
            ),
            base AS (
                SELECT DISTINCT ON (asset_class) asset_class, level AS base_level, nav_date AS base_date
                FROM shown WHERE nav_date <= %(start)s ORDER BY asset_class, nav_date DESC
            ),
            first_shown AS (
                -- A class whose first fund came later than the window's start begins at 100 on its first day.
                SELECT DISTINCT ON (asset_class) asset_class, level AS base_level, nav_date AS base_date
                FROM shown WHERE nav_date > %(start)s ORDER BY asset_class, nav_date
            ),
            b AS (
                SELECT f.asset_class, COALESCE(b.base_level, f.base_level) AS base_level,
                       COALESCE(b.base_date, f.base_date) AS base_date, b.base_level IS NOT NULL AS anchored
                FROM first_shown f LEFT JOIN base b USING (asset_class)
            )
            SELECT s.nav_date, s.asset_class AS "Asset Class",
                   round((s.level / b.base_level * 100.0)::numeric, 2)::double precision AS "Indexed Performance",
                   s.funds_priced AS "Funds"
            FROM shown s JOIN b USING (asset_class)
            WHERE s.nav_date > %(start)s OR (NOT b.anchored AND s.nav_date = b.base_date)
            UNION ALL
            -- The window's own first day at 100, for every class priced when it opens.
            SELECT %(start)s::date, b.asset_class, 100.0, s.funds_priced
            FROM b JOIN shown s ON s.asset_class = b.asset_class AND s.nav_date = b.base_date
            WHERE b.anchored
            ORDER BY 1, 2
        """, {"plan": plan, "option": option, "start": start, "end": end, "thin": THIN_SHARE}))
    finally:
        con.close()
    return df if not df.empty else pd.DataFrame(columns=columns)


def is_built() -> bool:
    con = get_connection()
    try:
        return con.execute("SELECT EXISTS (SELECT 1 FROM asset_class_index)").fetchone()[0]
    finally:
        con.close()
