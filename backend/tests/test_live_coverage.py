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
