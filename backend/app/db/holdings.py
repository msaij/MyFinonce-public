"""SQL for the holdings ledger (portfolios + holding_transactions).

Its own module rather than more of db/queries.py: that file is under a product
freeze until the maintainability refactor splits it by domain, and this is
exactly the per-domain shape that split is heading toward.

Writes here deliberately do NOT take connection.WRITE_LOCK. That lock orders the
AMFI ingest jobs, and a historical backfill holds it for the length of a chunk --
a user saving one transaction must never queue behind that. Ledger writes are
serialized by services/holdings_service's own lock instead.
"""

from __future__ import annotations

import datetime
import json
import logging
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd
import psycopg
from psycopg import sql

from app.core.cache import cached
from app.db.connection import fetchdf, get_connection
from app.db.queries import format_scheme_display_name

logger = logging.getLogger(__name__)

PORTFOLIO_COLUMNS = (
    "id", "name", "owner_label", "benchmark_scheme_code", "color", "notes",
    "archived", "created_at", "updated_at",
)
# scheduled_date: for a row a SIP mandate generated, the instalment date it records (the
# trade date is the NAV date, which a holiday or a NAV gap can push days later).
TXN_COLUMNS = (
    "id", "portfolio_id", "scheme_code", "txn_type", "trade_date", "amount", "units",
    "nav", "nav_source", "stamp_duty", "switch_group", "sip_mandate_id", "scheduled_date",
    "source", "notes", "created_at", "updated_at", "deleted_at",
)
TXN_WRITABLE = (
    "portfolio_id", "scheme_code", "txn_type", "trade_date", "amount", "units", "nav",
    "nav_source", "stamp_duty", "switch_group", "sip_mandate_id", "scheduled_date", "source", "notes",
)
PORTFOLIO_WRITABLE = ("name", "owner_label", "benchmark_scheme_code", "color", "notes", "archived")


def _rows(cur, columns: Sequence[str]) -> List[Dict[str, Any]]:
    return [dict(zip(columns, r)) for r in cur.fetchall()]


# --- Generic helpers ------------------------------------------------------------------
# Table and column names below always come from this module's constants, never
# from request input, so the f-string SQL is safe; values are always bound.

def _select(table: str, columns: Sequence[str], where: str = "", params: Sequence[Any] = (), order: str = "id",
            limit: Optional[int] = None) -> List[Dict[str, Any]]:
    sql = f"SELECT {', '.join(columns)} FROM {table} {('WHERE ' + where) if where else ''} ORDER BY {order}"
    if limit is not None:
        sql, params = sql + " LIMIT %s", [*params, limit]
    with get_connection() as con:
        return _rows(con.execute(sql, list(params)), columns)


def _fetchone(sql: str, params: Sequence[Any], con=None):
    """One row from `sql`, on the caller's connection (inside its transaction) if given."""
    if con is not None:
        return con.execute(sql, list(params)).fetchone()
    with get_connection() as own:
        return own.execute(sql, list(params)).fetchone()


def _insert(table: str, writable: Sequence[str], columns: Sequence[str], fields: Dict[str, Any], con=None) -> Dict[str, Any]:
    """INSERT the writable subset of `fields`, RETURNING the full row."""
    cols = [c for c in writable if c in fields]
    row = _fetchone(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                    f"RETURNING {', '.join(columns)}", [fields[c] for c in cols], con)
    return dict(zip(columns, row))


def _update(table: str, writable: Sequence[str], columns: Sequence[str], row_id: int, fields: Dict[str, Any],
            extra_where: str = "", touch: bool = True, con=None) -> Optional[Dict[str, Any]]:
    """UPDATE the writable subset of `fields` on one row; None if no row matched."""
    cols = [c for c in writable if c in fields]
    if not cols:
        rows = _select(table, columns, f"id = %s {extra_where}", [row_id])
        return rows[0] if rows else None
    sets = ", ".join([f"{c} = %s" for c in cols] + (["updated_at = now()"] if touch else []))
    row = _fetchone(f"UPDATE {table} SET {sets} WHERE id = %s {extra_where} RETURNING {', '.join(columns)}",
                    [fields[c] for c in cols] + [row_id], con)
    return dict(zip(columns, row)) if row else None


# --- Portfolios ---------------------------------------------------------------

def list_portfolios(include_archived: bool = False) -> List[Dict[str, Any]]:
    return _select("portfolios", PORTFOLIO_COLUMNS, "" if include_archived else "NOT archived", order="archived, lower(name)")


def get_portfolio(portfolio_id: int) -> Optional[Dict[str, Any]]:
    rows = _select("portfolios", PORTFOLIO_COLUMNS, "id = %s", [portfolio_id])
    return rows[0] if rows else None


def create_portfolio(fields: Dict[str, Any]) -> Dict[str, Any]:
    return _insert("portfolios", PORTFOLIO_WRITABLE, PORTFOLIO_COLUMNS, fields)


def update_portfolio(portfolio_id: int, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return _update("portfolios", PORTFOLIO_WRITABLE, PORTFOLIO_COLUMNS, portfolio_id, fields)


# --- Transactions -------------------------------------------------------------

def list_transactions(portfolio_ids: Sequence[int], include_deleted: bool = False) -> List[Dict[str, Any]]:
    if not portfolio_ids:
        return []
    where = "portfolio_id = ANY(%s)" + ("" if include_deleted else " AND deleted_at IS NULL")
    return _select("holding_transactions", TXN_COLUMNS, where, [list(portfolio_ids)], order="trade_date, id")


def get_transactions_by_ids(ids: Sequence[int]) -> List[Dict[str, Any]]:
    return _select("holding_transactions", TXN_COLUMNS, "id = ANY(%s)", [list(ids)]) if ids else []


def get_switch_group_ids(switch_group: Any) -> List[int]:
    return [r["id"] for r in _select("holding_transactions", ("id",), "switch_group = %s", [switch_group])]


def insert_transactions(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """All-or-nothing: a switch writes its OUT and IN legs, and SIP generation all
    its instalments, in one database transaction."""
    with get_connection() as con:
        con.begin()
        try:
            out = [_insert("holding_transactions", TXN_WRITABLE, TXN_COLUMNS, r, con=con) for r in rows]
            con.commit()
        except Exception:
            con.rollback()
            raise
    return out


def update_transaction(txn_id: int, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return _update("holding_transactions", TXN_WRITABLE, TXN_COLUMNS, txn_id, fields, extra_where="AND deleted_at IS NULL")

def set_deleted(txn_ids: Sequence[int], deleted: bool) -> int:
    with get_connection() as con:
        cur = con.execute(
            "UPDATE holding_transactions SET deleted_at = CASE WHEN %s THEN now() ELSE NULL END, "
            "updated_at = now() WHERE id = ANY(%s)",
            (deleted, list(txn_ids)),
        )
        return cur.rowcount


# --- Market data the ledger needs ----------------------------------------------

def nav_on_or_before(scheme_code: int, on: datetime.date) -> Optional[Tuple[datetime.date, float]]:
    """The NAV a purchase on `on` would have been allotted at, or the last one
    before it (weekend / market holiday). Returns the date actually used so the
    UI can say so rather than silently shifting the trade."""
    with get_connection() as con:
        row = con.execute(
            "SELECT nav_date, nav FROM nav_adjusted WHERE scheme_code = %s AND nav_date <= %s "
            "ORDER BY nav_date DESC LIMIT 1",
            (scheme_code, on),
        ).fetchone()
    return (row[0], float(row[1])) if row else None


def latest_market_nav_date() -> Optional[datetime.date]:
    """The newest NAV date any scheme has, from the (small) summary table."""
    with get_connection() as con:
        row = con.execute("SELECT max(latest_date) FROM summary_table").fetchone()
    return row[0] if row else None


def first_nav_date(scheme_code: int) -> Optional[datetime.date]:
    with get_connection() as con:
        row = con.execute(
            "SELECT min(nav_date) FROM nav_history WHERE scheme_code = %s", (scheme_code,)
        ).fetchone()
    return row[0] if row else None


def navs_on_dates(pairs: Iterable[Tuple[int, datetime.date]]) -> Dict[Tuple[int, datetime.date], float]:
    """NAV on-or-before each (scheme_code, date) in one round trip -- used to put
    user-typed statement NAVs on AMFI's split-adjusted scale."""
    pairs = sorted(set((int(c), d) for c, d in pairs))
    if not pairs:
        return {}
    codes = [c for c, _ in pairs]
    dates = [d for _, d in pairs]
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT q.code, q.d, n.nav
            FROM unnest(%s::bigint[], %s::date[]) AS q(code, d)
            CROSS JOIN LATERAL (
                SELECT nav FROM nav_adjusted
                WHERE scheme_code = q.code AND nav_date <= q.d
                ORDER BY nav_date DESC LIMIT 1
            ) n
            """,
            (codes, dates),
        ).fetchall()
    return {(int(r[0]), r[1]): float(r[2]) for r in rows}


def navs_on_or_before(on: Dict[int, datetime.date]) -> Dict[int, Tuple[datetime.date, float]]:
    """For each scheme, its last published (date, NAV) on or before the given date -- the
    start of a trailing window that lands on a weekend or holiday."""
    pairs = [(int(c), d) for c, d in on.items() if d is not None]
    if not pairs:
        return {}
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT q.code, n.nav_date, n.nav
            FROM unnest(%s::bigint[], %s::date[]) AS q(code, d)
            CROSS JOIN LATERAL (
                SELECT nav_date, nav FROM nav_adjusted
                WHERE scheme_code = q.code AND nav_date <= q.d
                ORDER BY nav_date DESC LIMIT 1
            ) n
            """,
            ([c for c, _ in pairs], [d for _, d in pairs]),
        ).fetchall()
    return {int(r[0]): (r[1], float(r[2])) for r in rows}


def nav_windows(windows: Dict[int, Tuple[datetime.date, datetime.date]]) -> Dict[int, List[Tuple[datetime.date, float]]]:
    """For each scheme, its (date, NAV) points from `lo` to `hi` in date order, led by its
    last NAV before `lo` when there is one: that point is the base of the first move in the
    window, and its presence says the fund is older than the window."""
    items = [(int(c), lo, hi) for c, (lo, hi) in windows.items() if lo is not None and hi is not None]
    if not items:
        return {}
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT q.code, n.nav_date, n.nav
            FROM unnest(%s::bigint[], %s::date[], %s::date[]) AS q(code, lo, hi)
            CROSS JOIN LATERAL (
                (SELECT nav_date, nav FROM nav_adjusted
                 WHERE scheme_code = q.code AND nav_date < q.lo
                 ORDER BY nav_date DESC LIMIT 1)
                UNION ALL
                (SELECT nav_date, nav FROM nav_adjusted
                 WHERE scheme_code = q.code AND nav_date BETWEEN q.lo AND q.hi)
            ) n
            ORDER BY q.code, n.nav_date
            """,
            ([c for c, _, _ in items], [lo for _, lo, _ in items], [hi for _, _, hi in items]),
        ).fetchall()
    out: Dict[int, List[Tuple[datetime.date, float]]] = defaultdict(list)
    for code, day, nav in rows:
        out[int(code)].append((day, float(nav)))
    return dict(out)


def market_days(start: datetime.date, end: datetime.date) -> List[datetime.date]:
    """The dates in [start, end] the market priced: those carrying at least half the NAVs of
    the busiest recent day (db/freshness.py's rule). Weekends and exchange holidays carry
    only the hundred-odd liquid funds that publish every day, so they drop out without a
    holiday calendar."""
    from app.db.freshness import MARKET_DATE_LOOKBACK_DAYS, MARKET_DATE_MIN_SHARE

    with get_connection() as con:
        rows = con.execute(
            """
            WITH c AS (
                SELECT nav_date, count(*) AS n FROM nav_history
                WHERE nav_date BETWEEN %s::date - %s AND %s GROUP BY nav_date
            )
            SELECT nav_date FROM c
            WHERE nav_date BETWEEN %s AND %s AND n >= %s * (SELECT max(n) FROM c)
            ORDER BY nav_date
            """,
            (start, MARKET_DATE_LOOKBACK_DAYS, end, start, end, MARKET_DATE_MIN_SHARE),
        ).fetchall()
    return [r[0] for r in rows]


def last_navs_on_or_before(codes: Sequence[int], day: datetime.date, n: int) -> Dict[int, List[Tuple[datetime.date, float]]]:
    """Each scheme's last `n` NAVs dated on or before `day`, newest first."""
    if not codes:
        return {}
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT q.code, x.nav_date, x.nav
            FROM unnest(%s::bigint[]) AS q(code)
            CROSS JOIN LATERAL (
                SELECT nav_date, nav FROM nav_adjusted
                WHERE scheme_code = q.code AND nav_date <= %s AND nav > 0
                ORDER BY nav_date DESC LIMIT %s
            ) x
            ORDER BY q.code, x.nav_date DESC
            """,
            ([int(c) for c in codes], day, n),
        ).fetchall()
    out: Dict[int, List[Tuple[datetime.date, float]]] = defaultdict(list)
    for code, d, v in rows:
        out[int(code)].append((d, float(v)))
    return dict(out)


def previous_nav_dates(latest: Dict[int, datetime.date]) -> Dict[int, datetime.date]:
    """For each scheme, the NAV date just before the given (latest) one: the start of the
    move the 1D column reports. Usually the day before; after a holiday or a fund that
    skipped publishing, several days earlier -- which the table says rather than letting a
    three-day move pass as one day's."""
    pairs = [(int(c), d) for c, d in latest.items() if d is not None]
    if not pairs:
        return {}
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT q.code, n.nav_date
            FROM unnest(%s::bigint[], %s::date[]) AS q(code, d)
            CROSS JOIN LATERAL (
                SELECT nav_date FROM nav_history
                WHERE scheme_code = q.code AND nav_date < q.d
                ORDER BY nav_date DESC LIMIT 1
            ) n
            """,
            ([c for c, _ in pairs], [d for _, d in pairs]),
        ).fetchall()
    return {int(r[0]): r[1] for r in rows}


def category_reached_dates(codes: Sequence[int]) -> Dict[int, datetime.date]:
    """For each scheme, the newest NAV date at least half of the live schemes in its AMFI
    category have published: the date the category as a whole has reached. A fund behind
    it is late; a weekday its category has not reached is a market holiday. Half rather
    than any one scheme because a few publish on odd days (14 arbitrage funds put out a NAV
    for Saturday 31 Oct 2026). Empty while summary_table is missing or being rebuilt."""
    codes = sorted(set(int(c) for c in codes))
    if not codes:
        return {}
    try:
        with get_connection() as con:
            rows = con.execute(
                """
                SELECT h.scheme_code, c.reached
                FROM summary_table h
                JOIN (
                    SELECT category, percentile_disc(0.5) WITHIN GROUP (ORDER BY latest_date DESC) AS reached
                    FROM summary_table
                    WHERE is_active AND plan_variant IS NULL
                      AND category IN (SELECT category FROM summary_table WHERE scheme_code = ANY(%s))
                    GROUP BY category
                ) c ON c.category = h.category
                WHERE h.scheme_code = ANY(%s)
                """,
                (codes, codes),
            ).fetchall()
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn) as e:
        logger.warning("summary_table unavailable for category NAV dates (%s)", e)
        return {}
    return {int(r[0]): r[1] for r in rows if r[1] is not None}


SCHEME_META_COLUMNS = (
    "scheme_code", "scheme_name", "fund_house", "category", "broad_category", "plan_type",
    "option_type", "isin", "expense_ratio", "ter_status", "latest_date", "latest_nav",
    # nav_1d_ago, not just change_1d_pct: a position's rupee day change is
    # units x (latest_nav - nav_1d_ago), which needs both NAVs, not a rounded percentage.
    "nav_1d_ago", "is_active", "change_1d_pct", "return_1y_pct",
    "ter_base_expense_ratio", "ter_brokerage_cost_pct", "ter_transaction_cost_pct",
    "ter_statutory_levies_pct", "ter_as_of_date",
)


def scheme_meta(codes: Sequence[int]) -> Dict[int, Dict[str, Any]]:
    """Identity + latest NAV per scheme from summary_table, falling back to
    schemes + nav_history for any code the summary cache doesn't carry (it is a
    rebuildable cache and can briefly lag a brand-new scheme). Fallback rows have no
    previous NAV or staleness flag, so they carry meta_fallback=True for the page to say so.

    Only a summary table that is missing or lacks a column (being rebuilt, or older than
    this code) falls back. Anything else -- a lock timeout behind the rebuild, the database
    going away -- raises, so the request fails as a 503 instead of returning a believable
    Rs 0.00 day change that would then be cached."""
    codes = sorted(set(int(c) for c in codes))
    if not codes:
        return {}
    with get_connection() as con:
        try:
            # The riskometer lives on schemes only; summary_table is a rebuildable price cache.
            df = fetchdf(con.execute(
                f"SELECT {', '.join('st.' + c for c in SCHEME_META_COLUMNS)}, s.riskometer"
                " FROM summary_table st LEFT JOIN schemes s ON s.scheme_code = st.scheme_code"
                " WHERE st.scheme_code = ANY(%s)",
                (codes,),
            ))
        except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn) as e:
            logger.warning("summary_table unavailable for holdings (%s); using schemes + nav_history", e)
            df = pd.DataFrame(columns=[*SCHEME_META_COLUMNS, "riskometer"])
        df["meta_fallback"] = False
        found = set(int(c) for c in df["scheme_code"]) if not df.empty else set()
        missing = [c for c in codes if c not in found]
        if missing:
            extra = fetchdf(con.execute(
                """
                SELECT s.scheme_code, s.scheme_name, s.fund_house, s.category,
                       NULL::text AS broad_category, s.plan_type, s.option_type, s.isin,
                       s.expense_ratio, s.ter_status, l.nav_date AS latest_date,
                       l.nav AS latest_nav, NULL::double precision AS nav_1d_ago,
                       NULL::boolean AS is_active,
                       NULL::double precision AS change_1d_pct,
                       NULL::double precision AS return_1y_pct,
                       s.ter_base_expense_ratio, s.ter_brokerage_cost_pct, s.ter_transaction_cost_pct,
                       s.ter_statutory_levies_pct, s.ter_as_of_date, s.riskometer,
                       TRUE AS meta_fallback
                FROM schemes s
                LEFT JOIN LATERAL (
                    SELECT nav_date, nav FROM nav_adjusted
                    WHERE scheme_code = s.scheme_code ORDER BY nav_date DESC LIMIT 1
                ) l ON TRUE
                WHERE s.scheme_code = ANY(%s)
                """,
                (missing,),
            ))
            df = pd.concat([df, extra], ignore_index=True) if not df.empty else extra
    out: Dict[int, Dict[str, Any]] = {}
    for rec in df.to_dict(orient="records"):
        rec["display_name"] = display_name(rec)
        out[int(rec["scheme_code"])] = rec
    return out


def display_name(rec: Dict[str, Any]) -> str:
    """The app-wide fund label, "Mirae Asset Liquid Fund (Direct - Growth) [118859]", as the charts
    and fund search show it. The stored scheme_name is the base fund, shared by every variant."""
    def text(k: str) -> str:
        v = rec.get(k)
        return v if isinstance(v, str) else ""  # pandas hands back NaN for missing values
    return format_scheme_display_name(text("scheme_name") or f"Scheme {rec['scheme_code']}",
                                      text("plan_type"), text("option_type"), rec["scheme_code"])


def scheme_exists(scheme_code: int) -> bool:
    with get_connection() as con:
        return con.execute("SELECT 1 FROM schemes WHERE scheme_code = %s", (scheme_code,)).fetchone() is not None


def riskometers(codes: Sequence[int]) -> Dict[int, Tuple[Optional[str], Any]]:
    """(SEBI riskometer label, as-of date) per scheme, from the scheme master."""
    if not codes:
        return {}
    with get_connection() as con:
        rows = con.execute("SELECT scheme_code, riskometer, riskometer_as_of FROM schemes WHERE scheme_code = ANY(%s)",
                           ([int(c) for c in codes],)).fetchall()
    return {int(c): (lvl, as_of) for c, lvl, as_of in rows}


def existing_scheme_codes(codes: Iterable[int]) -> set:
    codes = sorted({int(c) for c in codes})
    if not codes:
        return set()
    with get_connection() as con:
        return {int(r[0]) for r in con.execute("SELECT scheme_code FROM schemes WHERE scheme_code = ANY(%s)", (codes,)).fetchall()}


# --- SIP mandates ------------------------------------------------------------------

SIP_COLUMNS = ("id", "portfolio_id", "scheme_code", "amount", "day_of_month", "start_date", "end_date",
               "step_up_pct", "active", "notes", "created_at", "updated_at")
SIP_WRITABLE = ("portfolio_id", "scheme_code", "amount", "day_of_month", "start_date", "end_date",
                "step_up_pct", "active", "notes")


def list_sip_mandates(portfolio_ids: Sequence[int]) -> List[Dict[str, Any]]:
    if not portfolio_ids:
        return []
    return _select("sip_mandates", SIP_COLUMNS, "portfolio_id = ANY(%s)", [list(portfolio_ids)], order="active DESC, id")


def get_sip_mandate(mandate_id: int) -> Optional[Dict[str, Any]]:
    rows = _select("sip_mandates", SIP_COLUMNS, "id = %s", [mandate_id])
    return rows[0] if rows else None


def create_sip_mandate(fields: Dict[str, Any]) -> Dict[str, Any]:
    return _insert("sip_mandates", SIP_WRITABLE, SIP_COLUMNS, fields)


def update_sip_mandate(mandate_id: int, fields: Dict[str, Any],
                       pause: Optional[Tuple[bool, datetime.date]] = None) -> Optional[Dict[str, Any]]:
    """Updates a mandate and, when `pause` is given, opens (True) or closes (False) a pause
    on that date -- in one transaction, so a mandate is never left paused with no pause on
    record (which would offer every later month as pending) or the reverse."""
    with get_connection() as con:
        con.begin()
        try:
            row = _update("sip_mandates", SIP_WRITABLE, SIP_COLUMNS, mandate_id, fields, con=con)
            if row is not None and pause is not None:
                paused, on = pause
                if paused:
                    con.execute("INSERT INTO sip_mandate_pauses (mandate_id, paused_from) VALUES (%s, %s)", (mandate_id, on))
                else:
                    con.execute("UPDATE sip_mandate_pauses SET resumed_on = GREATEST(paused_from, %s) "
                                "WHERE mandate_id = %s AND resumed_on IS NULL", (on, mandate_id))
            con.commit()
        except Exception:
            con.rollback()
            raise
    return row


def active_mandates_for(portfolio_id: int, scheme_code: int) -> List[Dict[str, Any]]:
    return _select("sip_mandates", SIP_COLUMNS, "active AND portfolio_id = %s AND scheme_code = %s",
                   [portfolio_id, scheme_code])


def sip_rows_for(m: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Non-deleted rows that may record this mandate's instalments: the ones it generated,
    and every SIP row of the same fund in the same portfolio -- typed in by hand, or
    generated by another mandate for the same SIP (one described again, say)."""
    return _select(
        "holding_transactions", ("trade_date", "sip_mandate_id", "scheduled_date"),
        "deleted_at IS NULL AND (sip_mandate_id = %s OR "
        "(txn_type = 'SIP' AND portfolio_id = %s AND scheme_code = %s))",
        [m["id"], m["portfolio_id"], m["scheme_code"]], order="trade_date, id",
    )


def mandate_pauses(mandate_id: int) -> List[Tuple[datetime.date, Optional[datetime.date]]]:
    """(paused_from, resumed_on) per pause; resumed_on is None while it is still paused."""
    rows = _select("sip_mandate_pauses", ("paused_from", "resumed_on"), "mandate_id = %s", [mandate_id], order="paused_from, id")
    return [(r["paused_from"], r["resumed_on"]) for r in rows]


def nav_on_or_after(scheme_code: int, on: datetime.date) -> Optional[Tuple[datetime.date, float]]:
    """A SIP debit that falls on a holiday is processed on the next business day."""
    with get_connection() as con:
        row = con.execute(
            "SELECT nav_date, nav FROM nav_adjusted WHERE scheme_code = %s AND nav_date >= %s ORDER BY nav_date LIMIT 1",
            (scheme_code, on),
        ).fetchone()
    return (row[0], float(row[1])) if row else None


# --- Goals ---------------------------------------------------------------------------

GOAL_COLUMNS = ("id", "name", "target_amount", "amount_as_of", "target_date", "inflation_pct", "notes", "archived",
                "created_at", "updated_at")
GOAL_WRITABLE = ("name", "target_amount", "amount_as_of", "target_date", "inflation_pct", "notes", "archived")


def _goals(where: str = "", params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    """Goals with their linked portfolio ids attached as `portfolio_ids`."""
    rows = _select("goals", GOAL_COLUMNS, where, params, order="target_date, id")
    if rows:
        links = _select("goal_portfolios", ("goal_id", "portfolio_id"), "goal_id = ANY(%s)",
                        [[r["id"] for r in rows]], order="portfolio_id")
        for r in rows:
            r["portfolio_ids"] = [link["portfolio_id"] for link in links if link["goal_id"] == r["id"]]
    return rows


def list_goals(include_archived: bool = False) -> List[Dict[str, Any]]:
    return _goals("" if include_archived else "NOT archived")


def get_goal(goal_id: int) -> Optional[Dict[str, Any]]:
    rows = _goals("id = %s", [goal_id])
    return rows[0] if rows else None


def save_goal(goal_id: Optional[int], fields: Dict[str, Any], portfolio_ids: Optional[Sequence[int]]) -> Dict[str, Any]:
    """Create (goal_id None) or update a goal and replace its portfolio links, atomically."""
    with get_connection() as con:
        con.begin()
        try:
            if goal_id is None:
                goal_id = _insert("goals", GOAL_WRITABLE, GOAL_COLUMNS, fields, con=con)["id"]
            else:
                _update("goals", GOAL_WRITABLE, GOAL_COLUMNS, goal_id, fields, con=con)
            if portfolio_ids is not None:
                con.execute("DELETE FROM goal_portfolios WHERE goal_id = %s", (goal_id,))
                for pid in sorted(set(portfolio_ids)):
                    con.execute("INSERT INTO goal_portfolios (goal_id, portfolio_id) VALUES (%s, %s)", (goal_id, pid))
            con.commit()
        except Exception:
            con.rollback()
            raise
    return get_goal(goal_id)  # type: ignore[return-value]


def delete_goal(goal_id: int) -> bool:
    """Goals are planning config, not ledger data; goal_portfolios cascade."""
    with get_connection() as con:
        con.begin()
        try:
            deleted = con.execute("DELETE FROM goals WHERE id = %s", (goal_id,)).rowcount > 0
            if deleted:
                _stamp_delete(con)
            con.commit()
        except Exception:
            con.rollback()
            raise
        return deleted


# --- Alerts --------------------------------------------------------------------------

RULE_COLUMNS = ("id", "portfolio_id", "kind", "threshold", "active", "created_at")
ALERT_COLUMNS = ("id", "rule_id", "dedupe_key", "severity", "message", "fired_at", "ack_at")


def list_alert_rules() -> List[Dict[str, Any]]:
    return _select("holding_alert_rules", RULE_COLUMNS)


def create_alert_rule(fields: Dict[str, Any]) -> Dict[str, Any]:
    return _insert("holding_alert_rules", ("portfolio_id", "kind", "threshold", "active"), RULE_COLUMNS, fields)


def delete_alert_rule(rule_id: int) -> bool:
    """Rules (and their fired alerts) are configuration, not ledger data, so they
    genuinely delete -- unlike portfolios and transactions."""
    with get_connection() as con:
        con.begin()
        try:
            deleted = con.execute("DELETE FROM holding_alert_rules WHERE id = %s", (rule_id,)).rowcount > 0
            if deleted:
                _stamp_delete(con)
            con.commit()
        except Exception:
            con.rollback()
            raise
        return deleted


def fire_alert(rule_id: int, dedupe_key: str, severity: str, message: str) -> bool:
    """True if newly fired; False if this rule already fired for this key."""
    with get_connection() as con:
        return con.execute(
            "INSERT INTO holding_alerts (rule_id, dedupe_key, severity, message) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (rule_id, dedupe_key) DO NOTHING",
            (rule_id, dedupe_key, severity, message),
        ).rowcount > 0


def list_alerts(unacked_only: bool = False, limit: int = 100) -> List[Dict[str, Any]]:
    return _select("holding_alerts", ALERT_COLUMNS, "ack_at IS NULL" if unacked_only else "", order="fired_at DESC, id DESC", limit=limit)


def unacked_alert_count() -> int:
    with get_connection() as con:
        return int(con.execute("SELECT count(*) FROM holding_alerts WHERE ack_at IS NULL").fetchone()[0])


def ack_alerts(ids: Optional[Sequence[int]]) -> int:
    with get_connection() as con:
        if ids is None:
            return con.execute("UPDATE holding_alerts SET ack_at = now() WHERE ack_at IS NULL").rowcount
        return con.execute("UPDATE holding_alerts SET ack_at = now() WHERE id = ANY(%s) AND ack_at IS NULL", (list(ids),)).rowcount


# --- Expense-ratio spread (for the TER sanity check) ----------------------------------------

def category_ter_spread(groups: Sequence[Tuple[str, str]]) -> Dict[Tuple[str, str], Dict[str, float]]:
    """p10 / median / p90 of official TERs per (category, plan_type) among active
    schemes -- the yardstick a single fund's TER is judged against."""
    groups = sorted({(c, p) for c, p in groups if c and p})
    if not groups:
        return {}
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT s.category, s.plan_type, count(*),
                   percentile_cont(0.1) WITHIN GROUP (ORDER BY s.expense_ratio),
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY s.expense_ratio),
                   percentile_cont(0.9) WITHIN GROUP (ORDER BY s.expense_ratio)
            FROM summary_table s
            JOIN unnest(%s::text[], %s::text[]) AS g(category, plan_type)
              ON g.category = s.category AND g.plan_type = s.plan_type
            WHERE s.is_active AND s.plan_variant IS NULL
              AND s.ter_status = 'official' AND s.expense_ratio IS NOT NULL
            GROUP BY s.category, s.plan_type
            """,
            ([c for c, _ in groups], [p for _, p in groups]),
        ).fetchall()
    return {(r[0], r[1]): {"peers": int(r[2]), "p10": float(r[3]), "median": float(r[4]), "p90": float(r[5])} for r in rows}


# --- Peer ranking (for insights) ----------------------------------------------------------

def category_percentiles(codes: Sequence[int], column: str) -> Dict[int, Dict[str, Any]]:
    """Each scheme's percentile rank (0 = worst, 100 = best) on `column` among active schemes
    in the same peer group, asset class and plan type -- the groups Leaders ranks in
    (app.peer_ranking). This partitioned on AMFI's RAW category label, so one SEBI category
    filed under AMFI's two label families was two peer groups, and a Nifty 50 index fund was
    ranked among every index fund. Also returns the `peer_group` it was ranked in."""
    if column not in ("return_1y_pct", "return_3y_pct", "return_5y_pct"):
        raise ValueError(column)
    codes = sorted(set(int(c) for c in codes))
    if not codes:
        return {}
    ranked = _peer_percentiles(column)
    mine = ranked[ranked["scheme_code"].isin(codes)]
    return {
        int(r.scheme_code): {"value": float(r.r), "percentile": float(r.percent_rank) * 100.0, "peers": int(r.peers),
                             "peer_group": r.peer_group}
        for r in mine.itertuples(index=False)
    }


@cached(ttl=600)
def _peer_percentiles(column: str) -> pd.DataFrame:
    """Every active scheme's percent rank on `column` within its peer group: market data, the
    same for every caller, so it is computed once per sync rather than per position."""
    from app.classification import classify
    from app.peer_ranking import percent_rank_among_peers

    with get_connection() as con:
        pool = fetchdf(con.execute(
            f"""SELECT scheme_code, scheme_name, category, broad_category, plan_type, {column} AS r
                FROM summary_table WHERE is_active AND plan_variant IS NULL AND {column} IS NOT NULL"""))
    if pool.empty:
        return pool
    pool["scheme_code"] = pool["scheme_code"].astype(int)
    pool["asset_class"] = [classify(c, b, n) for c, b, n in zip(pool["category"], pool["broad_category"], pool["scheme_name"])]
    ranks = percent_rank_among_peers(pool, "r", pool["plan_type"].fillna(""))
    return pool.assign(percent_rank=ranks["percent_rank"], peers=ranks["peers"])[
        ["scheme_code", "r", "percent_rank", "peers", "peer_group"]]


# --- Backup / restore ------------------------------------------------------------
#
# Every owner-authored table, in foreign-key order (restore inserts top-down).
# The second element is the serial id column whose sequence must be moved past
# restored ids, or None for link tables.

BACKUP_TABLES: List[Tuple[str, Optional[str]]] = [
    ("portfolios", "id"),
    ("holding_transactions", "id"),
    ("portfolio_targets", None),
    ("sip_mandates", "id"),
    ("sip_mandate_pauses", "id"),
    ("goals", "id"),
    ("goal_portfolios", None),
    ("holding_alert_rules", "id"),
    ("holding_alerts", "id"),
]


def dump_all() -> Dict[str, List[Dict[str, Any]]]:
    """Every table read from ONE snapshot, so a portfolio, rule or transaction written
    while the backup runs can't leave child rows whose parent is missing -- a backup that
    would then fail its own restore on a foreign key."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    with get_connection() as con:
        con.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        try:
            for table, id_col in BACKUP_TABLES:
                cur = con.execute(f"SELECT * FROM {table} ORDER BY {id_col or '1, 2'}")
                cols = [d[0] for d in cur.description]
                out[table] = [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            con.rollback()
    return out


#: The automatic backup's record (services/holdings_autobackup.py), as JSON: when and to which
#: file it last copied the ledger, and the last error if the latest attempt failed.
_AUTO_BACKUP_KEY = "holdings_auto_backup"
#: When a goal or an alert rule was last deleted. They delete for real, so no row is left
#: whose timestamp backup_status() could see; this stands in for them.
_LAST_DELETE_KEY = "holdings_last_delete_at"


def _stamp_delete(con) -> None:
    con.execute("INSERT INTO sync_meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (_LAST_DELETE_KEY, datetime.datetime.now(datetime.timezone.utc).isoformat()))


def auto_backup_state() -> Dict[str, Any]:
    with get_connection() as con:
        row = con.execute("SELECT value FROM sync_meta WHERE key = %s", (_AUTO_BACKUP_KEY,)).fetchone()
    try:
        return json.loads(row[0]) if row and row[0] else {}
    except ValueError:
        return {}


def save_auto_backup_state(state: Dict[str, Any]) -> None:
    with get_connection() as con:
        con.execute("INSERT INTO sync_meta (key, value) VALUES (%s, %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (_AUTO_BACKUP_KEY, json.dumps(state)))


def last_ledger_change() -> Optional[datetime.datetime]:
    """When the owner's data last changed. Targets and deletions count: a target edit, or a
    deleted goal or rule, changes what a backup holds."""
    with get_connection() as con:
        deleted = con.execute("SELECT value FROM sync_meta WHERE key = %s", (_LAST_DELETE_KEY,)).fetchone()
        changed = con.execute(
            """
            SELECT max(t) FROM (
                SELECT max(GREATEST(created_at, updated_at, COALESCE(deleted_at, created_at))) AS t FROM holding_transactions
                UNION ALL SELECT max(updated_at) FROM portfolios
                UNION ALL SELECT max(updated_at) FROM portfolio_targets
                UNION ALL SELECT max(updated_at) FROM sip_mandates
                UNION ALL SELECT max(updated_at) FROM goals
                UNION ALL SELECT max(created_at) FROM holding_alert_rules
            ) x
            """
        ).fetchone()[0]
    if deleted and deleted[0]:
        at = datetime.datetime.fromisoformat(deleted[0])
        changed = at if changed is None or at > changed else changed
    return changed


def ledger_is_empty() -> bool:
    with get_connection() as con:
        return all(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0 for t, _ in BACKUP_TABLES)


def table_columns(table: str) -> set:
    """The columns `table` really has: the whitelist a backup row's keys are checked against."""
    with get_connection() as con:
        rows = con.execute("SELECT column_name FROM information_schema.columns "
                           "WHERE table_schema = current_schema() AND table_name = %s", (table,)).fetchall()
    return {r[0] for r in rows}


def restore_all(tables: Dict[str, Sequence[Dict[str, Any]]]) -> Dict[str, int]:
    """Loads a backup into an EMPTY ledger, preserving ids so switch pairs, SIP
    links and goal links survive, then moves each id sequence past them. Tables
    missing from an older backup are simply skipped.

    Column names come from the backup file, so they are quoted as identifiers (and the
    service has already checked each against table_columns); values are bound."""
    counts: Dict[str, int] = {}
    with get_connection() as con:
        con.begin()
        try:
            for table, id_col in BACKUP_TABLES:
                rows = tables.get(table) or []
                for r in rows:
                    cols = list(r.keys())
                    con.execute(
                        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                            sql.Identifier(table),
                            sql.SQL(", ").join(sql.Identifier(c) for c in cols),
                            sql.SQL(", ").join(sql.Placeholder() for _ in cols),
                        ),
                        [r[c] for c in cols],
                    )
                counts[table] = len(rows)
                if id_col:
                    con.execute(
                        f"SELECT setval(pg_get_serial_sequence('{table}', '{id_col}'), "
                        f"GREATEST((SELECT COALESCE(max({id_col}), 0) FROM {table}), 1), "
                        f"(SELECT count(*) > 0 FROM {table}))"
                    )
            con.commit()
        except Exception:
            con.rollback()
            raise
    return counts
