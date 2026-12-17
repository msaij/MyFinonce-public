"""The conventions the 2026-11-23 cross-check of every page against raw NAVs found broken.

Each page's arithmetic was right; these are the rules underneath it, where two pages could
disagree about the same fund:
  * 1Y/3Y/5Y/10Y trailing returns start on the same calendar date N years back (AMFI's rule),
    not a fixed day count that a leap day pushes a day late;
  * a window opening on a day with no NAV starts from the last NAV before it, on the Overview
    as in Compare;
  * the Screener's Max TER filter reads the total TER the page shows;
  * Compare ranks a fund against the same peer group as the Leaders page.
"""

import datetime

import pytest
from fastapi.testclient import TestClient

from app.db import asset_class_index
from app.db import queries as db
from app.main import app
from app.services import compare as compare_svc
from tests.holdings_support import seed

d = datetime.date


def _days(start, end):
    out, x = [], start
    while x <= end:
        out.append(x)
        x += datetime.timedelta(days=1)
    return out


def _stored(code, column):
    from app.db.connection import get_connection
    con = get_connection()
    try:
        return con.execute(f"SELECT {column} FROM summary_table WHERE scheme_code = %s", (code,)).fetchone()[0]
    finally:
        con.close()


def test_three_year_return_starts_on_the_same_calendar_date(pg_db):
    # 2023-11-20 -> 2026-11-20 spans 29 Feb 2024: 1,096 days. The NAV moves only on the
    # base day, so a base taken a day late (2023-11-21) shows a different return.
    days = _days(d(2023, 11, 1), d(2026, 11, 20))
    navs = [(x, 100.0 if x <= d(2023, 11, 20) else 110.0) for x in days]
    navs[-1] = (d(2026, 11, 20), 121.0)
    seed([(9001, "Leap Fund - Direct Plan - Growth", "AMC", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth")],
         {9001: navs})
    assert _stored(9001, "return_3y_pct") == pytest.approx(21.0, abs=1e-4), \
        "121 over the NAV of 20 Nov 2023 (100), not of 21 Nov (110)"


@pytest.fixture()
def two_funds(pg_db):
    # Saturday 2026-10-24 opens the window; Friday 23rd's NAV is 100, Monday 26th's is 110.
    # From September: the asset-class index counts a fund from its first month-start, so October
    # needs September behind it.
    days = [x for x in _days(d(2026, 9, 1), d(2026, 11, 20)) if x.weekday() < 5]
    a = [(x, 100.0 if x <= d(2026, 10, 23) else 110.0) for x in days]
    b = [(x, 50.0 if x <= d(2026, 10, 23) else 55.0) for x in days]
    seed([(9101, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Alpha", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth"),
          (9102, "Beta Flexi Cap Fund - Direct Plan - Growth", "Beta", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth")],
         {9101: a, 9102: b})
    asset_class_index.rebuild()
    return TestClient(app)


def test_a_window_opening_on_a_weekend_starts_from_the_last_nav_before_it(two_funds):
    rows = two_funds.get("/api/leaders", params={"start": "2026-10-24", "end": "2026-11-20",
                                                 "plan_type": "Direct", "option_type": "Growth"}).json()["rows"]
    got = {r["scheme_code"]: r["period_return_pct"] for r in rows}
    assert got == {9101: pytest.approx(10.0), 9102: pytest.approx(10.0)}, "Monday's 10% move is inside the window"
    # The Compare tab says the same for the same window.
    c = two_funds.get("/api/schemes/compare", params={"codes": "9101", "start": "2026-10-24", "end": "2026-11-20"}).json()
    assert c["funds"][0]["own_window"]["return_pct"] == pytest.approx(10.0)


def test_the_market_trend_line_starts_at_100_on_the_day_asked_for(two_funds):
    pts = two_funds.get("/api/overview/macro-trend", params={"start_date": "2026-10-24", "end_date": "2026-11-20",
                                                              "plan_type": "Direct", "option_type": "Growth"}).json()
    first, last = pts[0], pts[-1]
    assert first["nav_date"] == "2026-10-24" and first["Indexed Performance"] == pytest.approx(100.0)
    assert last["Indexed Performance"] == pytest.approx(110.0)


def test_a_window_opening_on_a_trading_day_is_unchanged(two_funds):
    rows = two_funds.get("/api/leaders", params={"start": "2026-10-26", "end": "2026-11-20",
                                                 "plan_type": "Direct", "option_type": "Growth"}).json()["rows"]
    assert len(rows) == 2 and all(r["period_return_pct"] == pytest.approx(0.0) for r in rows)


def test_the_max_ter_filter_reads_the_total_ter(pg_db):
    days = _days(d(2026, 11, 1), d(2026, 11, 20))
    seed([(9201, "Cheap Fund - Direct Plan - Growth", "A", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth", 0.8, "official"),
          (9202, "Dear Fund - Direct Plan - Growth", "B", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth", 1.6, "official")],
         {9201: [(x, 10.0) for x in days], 9202: [(x, 10.0) for x in days]})
    from app.db.connection import get_connection
    con = get_connection()
    try:  # the dear fund's base ratio is under the cap; its total TER is not
        con.execute("UPDATE schemes SET ter_base_expense_ratio = 0.9 WHERE scheme_code = 9202")
    finally:
        con.close()
    db.refresh_summary_table()
    codes = set(db.get_screener_dataframe(max_expense_ratio=1.0)["scheme_code"].astype(int))
    assert codes == {9201}


def test_compare_ranks_against_the_whole_peer_group(pg_db):
    # Three Nifty 50 trackers: two index funds and one ETF. Compare used to load peers by the
    # selected fund's category only, so the ETF never counted.
    days = _days(d(2025, 11, 1), d(2026, 11, 20))
    funds = [(9301, "Alpha Nifty 50 Index Fund - Direct Plan - Growth", "Other Scheme - Index Funds", 1.10),
             (9302, "Beta Nifty 50 Index Fund - Direct Plan - Growth", "Other Scheme - Index Funds", 1.05),
             (9303, "Gamma Nifty 50 ETF", "Other Scheme - Other ETFs", 1.20)]
    seed([(c, n, "AMC", cat, "Direct", "Growth") for c, n, cat, _ in funds],
         {c: [(x, 100.0 if x < d(2025, 11, 21) else 100.0 * g) for x in days] for c, _, _, g in funds})
    peer = compare_svc.compare_funds([9302], d(2025, 11, 20), d(2026, 11, 20))["funds"][0]["peer"]
    assert peer["n_1y"] == 3 and peer["rank_1y"] == 3
