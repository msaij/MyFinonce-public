"""Freshness on Data Management's overview, counted per live scheme.

The newest date in nav_history cannot say whether the database is current: the liquid and
overnight funds publish every calendar day, so it read "up to date" on a Sunday whether or
not every other fund's Friday NAV had arrived."""

import datetime

from app.db import connection
from app.db import coverage
from app.db import queries as db

FRIDAY = datetime.date(2026, 11, 6)


def _seed(rows):
    con = connection.get_connection()
    try:
        con.executemany("INSERT INTO schemes (scheme_code, scheme_name) VALUES (%s, %s)",
                        [(c, f"Fund {c}") for c in {r[0] for r in rows}])
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)", rows)
    finally:
        con.close()


def test_freshness_counts_live_schemes_holding_the_latest_trading_days_nav(pg_db):
    _seed([
        (1, FRIDAY, 10.0),                                   # current
        (2, FRIDAY, 20.0),                                   # current
        (3, FRIDAY - datetime.timedelta(days=1), 30.0),      # missed Friday
        (4, FRIDAY + datetime.timedelta(days=2), 40.0),      # liquid fund, Sunday NAV
    ])
    db.refresh_summary_table()

    live = coverage.live_scheme_coverage(FRIDAY)
    assert live["live_schemes"] == 4
    assert live["nav_current"] == 3, "the Sunday NAV counts as current; Thursday's does not"
    assert live["nav_expected_date"] == "2026-11-06"


def test_without_an_expected_date_freshness_is_not_reported(pg_db):
    _seed([(1, FRIDAY, 10.0)])
    db.refresh_summary_table()
    live = coverage.live_scheme_coverage()
    assert live["nav_current"] is None and live["nav_expected_date"] is None


def test_a_label_counts_as_confirmed_only_with_evidence_behind_it(pg_db):
    """'Plan confirmed 99.0%' counted every labelled scheme, including 417 plans with no recorded
    source: leftovers of an old parser that answered 'Regular' for every blank."""
    con = connection.get_connection()
    try:
        con.executemany(
            "INSERT INTO schemes (scheme_code, scheme_name, plan_type, plan_source, option_type, option_source)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            [(1, "A", "Direct", "amfi", "Growth", "amfi"),
             (2, "B", "Regular", "nav_match", "IDCW", "isin"),
             (3, "C", "Regular", None, "Growth", None),          # labelled, origin unknown
             (4, "D - Direct Plan", "Direct", "name", "IDCW", "name"),  # read off the name
             (5, "E", None, None, "Other", None)])                # no label
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)",
                        [(c, FRIDAY, 10.0) for c in range(1, 6)])
    finally:
        con.close()
    db.refresh_summary_table()
    live = coverage.live_scheme_coverage(FRIDAY)
    assert (live["plan_confirmed"], live["plan_unsourced"], live["plan_inferred"], live["unknown_plan"]) == (2, 1, 1, 1)
    assert (live["option_confirmed"], live["option_unsourced"], live["option_inferred"], live["unknown_option"]) == (2, 1, 1, 1)


def test_the_expected_trading_day_skips_weekday_market_holidays(monkeypatch):
    """The morning after a weekday holiday expected the holiday's NAVs, which only the calendar-
    day funds publish, so the NAV card read about 1% current."""
    from app import nse_holiday_client
    from app.sync import staleness

    class FrozenTime(datetime.datetime):
        @classmethod
        def utcnow(cls):  # Wed 11 Nov 2026, 10:00 IST
            return datetime.datetime(2026, 11, 11, 4, 30)

    monkeypatch.setattr(staleness.datetime, "datetime", FrozenTime)
    monkeypatch.setattr(nse_holiday_client, "cached_calendar", lambda: None)
    assert staleness.get_latest_expected_trading_date() == datetime.date(2026, 11, 10), "no calendar: weekends only"

    monkeypatch.setattr(nse_holiday_client, "cached_calendar", lambda: {"days": [
        {"date": "2026-11-10", "trading_closed": True, "settlement_closed": True},   # Diwali-Balipratipada
        {"date": "2026-11-08", "trading_closed": True, "settlement_closed": False},  # a Sunday: no effect
    ]})
    assert staleness.get_latest_expected_trading_date() == datetime.date(2026, 11, 9)


def test_a_settlement_only_holiday_is_not_a_fund_business_day(monkeypatch):
    from app import nse_holiday_client
    from app.sync import staleness

    class FrozenTime(datetime.datetime):
        @classmethod
        def utcnow(cls):  # Fri 20 Feb 2026, 10:00 IST; 19 Feb was a clearing-only holiday
            return datetime.datetime(2026, 2, 20, 4, 30)

    monkeypatch.setattr(staleness.datetime, "datetime", FrozenTime)
    monkeypatch.setattr(nse_holiday_client, "cached_calendar", lambda: {"days": [
        {"date": "2026-02-19", "trading_closed": False, "settlement_closed": True}]})
    assert staleness.get_latest_expected_trading_date() == datetime.date(2026, 2, 18)
