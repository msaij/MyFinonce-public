"""Tests for the Overview's asset-class lines (indexed, base = 100): the stored asset-class index
(app/db/asset_class_index.py), read through queries.get_macro_asset_class_trend.

What the line must be: the average fund in the class, every fund counting from its first
month. It once averaged raw NAVs, which measured the population (a Rs 10 launch into a pool
averaging Rs 90 read as a fall); then it indexed a fixed basket of the funds priced when the
window opened, which over All Available had no Gold & Commodities or International Equity line
at all and described only funds that existed in 2006.
"""

import datetime

import pytest

from app.core import cache
from app.db import asset_class_index as aci
from app.db import connection
from app.db import queries as db

D = datetime.date
#: Funds are priced every day from here; the index's first month is January (a fund joins a
#: month's basket from its NAV at the month's start, so December is the run-in).
FIRST = D(2025, 12, 20)
JAN, FEB, MAR = D(2026, 1, 1), D(2026, 2, 1), D(2026, 3, 1)
LAST = D(2026, 2, 28)
EQUITY = "Equity Scheme - Large Cap Fund"
GOLD = "Other Scheme - Gold ETF"


@pytest.fixture()
def db_con(pg_db):
    db.init_db()
    yield


def _days(a: datetime.date, b: datetime.date):
    return [a + datetime.timedelta(days=i) for i in range((b - a).days + 1)]


def _path(points):
    """A NAV for every day from FIRST: flat at the first value until each point's date, then
    straight lines between points. `points` is [(date, nav), ...], first at FIRST."""
    out = {}
    for (d0, v0), (d1, v1) in zip(points, points[1:]):
        span = (d1 - d0).days
        for i, d in enumerate(_days(d0, d1)):
            out[d] = v0 + (v1 - v0) * i / span
    return out


def _add(code: int, name: str, navs: dict, category: str = EQUITY, plan: str = "Direct") -> None:
    con = connection.get_connection()
    try:
        con.execute("INSERT INTO schemes (scheme_code, scheme_name, fund_house, category, plan_type, option_type) "
                    "VALUES (%s, %s, 'Test AMC', %s, %s, 'Growth')", (code, name, category, plan))
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)",
                        [(code, d, v) for d, v in navs.items()])
    finally:
        con.close()


def _build():
    db.refresh_summary_table()
    aci.rebuild()
    cache.clear_all_caches()


def _line(start=JAN, end=LAST, cls="Equity", **kw) -> dict:
    rows = db.get_macro_asset_class_trend(start, end, **kw).to_dict("records")
    return {r["nav_date"]: r["Indexed Performance"] for r in rows if r["Asset Class"] == cls}


def test_the_line_starts_at_100_and_tracks_the_average_fund(db_con):
    """A Rs 1000 fund rising 10% and a Rs 10 fund rising 20% over January: the average fund is
    up 15%, whatever the price levels are."""
    _add(101, "Expensive Fund", _path([(FIRST, 1000.0), (JAN, 1000.0), (D(2026, 1, 31), 1100.0), (LAST, 1100.0)]))
    _add(102, "Cheap Fund", _path([(FIRST, 10.0), (JAN, 10.0), (D(2026, 1, 31), 12.0), (LAST, 12.0)]))
    _build()

    line = _line(end=D(2026, 1, 31))
    assert line[JAN] == pytest.approx(100.0)
    assert line[D(2026, 1, 31)] == pytest.approx(115.0, abs=0.01), "mean of +10% and +20%, not of Rs 1100 and Rs 12"


def test_a_launch_joins_at_the_next_month_without_a_jump_and_counts_from_then(db_con):
    """A newcomer is not in January's basket (it was not priced when January opened); from
    February it is, at equal weight, and its own flat February halves the class's rise."""
    _add(103, "Established Fund", _path([(FIRST, 100.0), (JAN, 100.0), (FEB, 110.0), (LAST, 121.0)]))
    _add(104, "New Fund", {d: 10.0 for d in _days(D(2026, 1, 10), LAST)})
    _build()

    line = _line()
    a_jan31 = 100.0 + 10.0 * 30 / 31  # the established fund on 31 Jan (100 on 1 Jan, 110 on 1 Feb)
    jan_end = line[D(2026, 1, 31)]
    assert jan_end == pytest.approx(a_jan31, abs=0.01), "January: the established fund alone"
    # February: the established fund from a_jan31 to 121, the newcomer flat -> half its rise.
    assert line[LAST] == pytest.approx(jan_end * (1 + (121.0 / a_jan31 - 1) / 2), abs=0.01)
    assert abs(line[FEB] / jan_end - 1) < 0.01, "no jump on the day it joins"


def test_a_fund_that_closes_counts_at_its_last_nav_until_the_month_ends_then_leaves(db_con):
    """Its holders hold cash from its last NAV, so the month counts it flat from there; it is
    not in the next month's basket, and it never jumps the line."""
    for code in (105, 106, 107, 108):
        _add(code, f"Live Fund {code}", _path([(FIRST, 100.0), (JAN, 100.0), (LAST, 120.0)]))
    _add(109, "Wound Up Fund", {d: 500.0 for d in _days(FIRST, D(2026, 1, 5))})
    _build()

    line = _line()
    live_jan = 100.0 + 20.0 * 30 / 58  # the live funds' NAV on 31 Jan: 100 on 1 Jan to 120 on 28 Feb
    # January: four live funds up (live_jan / 100), the closed one flat -> 4/5 of the rise.
    assert line[D(2026, 1, 31)] == pytest.approx(100.0 * (1 + 0.8 * (live_jan / 100.0 - 1)), abs=0.01)
    # February: only the live funds.
    # (The page's figures are rounded to 2 places.)
    assert line[LAST] == pytest.approx(100.0 * (1 + 0.8 * (live_jan / 100.0 - 1)) * 120.0 / live_jan, abs=0.01)


def test_a_class_whose_first_fund_came_later_starts_at_100_on_its_first_day(db_con):
    """Over All Available, Gold & Commodities' first fund came a year after the history starts;
    the fixed basket gave it no line at all."""
    _add(110, "Equity Fund", _path([(FIRST, 100.0), (JAN, 100.0), (LAST, 110.0)]))
    _add(111, "Gold ETF", _path([(D(2026, 1, 15), 50.0), (LAST, 55.0)]), category=GOLD)
    _build()

    gold = _line(cls="Gold & Commodities")
    assert min(gold) == FEB and gold[FEB] == pytest.approx(100.0), "from its first month in a basket"
    # Its line starts on its first shown day, 1 Feb (50 on 15 Jan to 55 on 28 Feb, 44 days).
    feb_ratio = 55.0 / (50.0 + 5.0 * 17 / 44)
    assert gold[LAST] == pytest.approx(100.0 * feb_ratio, abs=0.01)


def test_a_figure_amfi_got_wrong_by_thousands_of_times_is_left_out_of_its_month(db_con):
    """UTI F I I F Series II published 102410.0 for a Rs 10 plan: averaged in, it put the Debt
    line up 4,988% in one month. A fund-month moving over 10x either way is a data error."""
    for code in (112, 113, 114):
        _add(code, f"Equity Fund {code}", _path([(FIRST, 100.0), (JAN, 100.0), (LAST, 110.0)]))
    bad = _path([(FIRST, 10.0), (JAN, 10.0), (LAST, 10.5)])
    bad[D(2026, 1, 20)] = 102410.0
    _add(115, "Broken Fund", bad)
    _build()

    line = _line()
    jan_ratio = (100.0 + 10.0 * 30 / 58) / 100.0  # 100 on 1 Jan to 110 on 28 Feb, 58 days
    assert line[D(2026, 1, 31)] == pytest.approx(100.0 * jan_ratio, abs=0.01), "January: the three good funds only"
    assert max(line.values()) < 120.0


def test_a_rebuild_from_a_month_continues_exactly_where_the_full_one_was(db_con):
    for code, end in ((116, 130.0), (117, 90.0)):
        _add(code, f"Fund {code}", _path([(FIRST, 100.0), (JAN, 100.0), (LAST, end)]))
    _build()
    full = _line()

    aci.rebuild(since=D(2026, 2, 10))
    cache.clear_all_caches()
    assert _line() == pytest.approx(full)


def test_the_global_plan_filter_applies(db_con):
    _add(118, "Direct Fund", _path([(FIRST, 100.0), (JAN, 100.0), (LAST, 120.0)]))
    _build()

    assert _line(plan_type="Direct")[LAST] == pytest.approx(120.0, abs=0.05)
    assert db.get_macro_asset_class_trend(JAN, LAST, plan_type="Regular").empty
