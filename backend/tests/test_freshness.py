"""The market date: the newest day most funds' NAVs have reached, where the pages end their
windows. MAX(nav_date) runs ahead of it whenever liquid funds publish weekend NAVs early."""

import datetime

from fastapi.testclient import TestClient

from app.db import queries as db
from app.db.connection import get_connection
from app.db.freshness import market_date
from app.main import app

THU = datetime.date(2026, 11, 19)
FRI = datetime.date(2026, 11, 20)


def _navs(day: datetime.date, funds: int) -> None:
    con = get_connection()
    try:
        con.execute(
            "INSERT INTO nav_history (scheme_code, nav_date, nav) "
            "SELECT g, %s::date, 10.0 FROM generate_series(1, %s) g",
            (day, funds),
        )
    finally:
        con.close()


def _the_week_of_20_nov() -> None:
    """Shaped like the real database on the evening of Friday 2026-11-20: weekday files with
    most funds, a weekend carrying only the liquid ones, and Friday's file bringing NAVs
    for Saturday and Sunday from a few of them."""
    for day in (THU - datetime.timedelta(days=d) for d in range(1, 8)):
        _navs(day, 600 if day.weekday() >= 5 else 8800)
    _navs(THU, 8800)
    _navs(FRI, 7900)  # late fund houses still to come at 00:05
    _navs(FRI + datetime.timedelta(days=1), 17)
    _navs(FRI + datetime.timedelta(days=2), 5)


def test_days_published_ahead_by_a_few_funds_are_not_the_market_date(pg_db):
    _the_week_of_20_nov()
    stats = db.get_database_stats(force_refresh=True)
    assert stats["max_date"] == datetime.date(2026, 11, 22)
    assert stats["market_date"] == FRI


def test_a_weekend_or_holiday_is_never_the_market_date(pg_db):
    """On a Sunday the newest day most funds have is Friday, though Saturday and Sunday
    carry the liquid funds' NAVs."""
    _navs(FRI, 8800)
    _navs(FRI + datetime.timedelta(days=1), 600)
    _navs(FRI + datetime.timedelta(days=2), 650)
    con = get_connection()
    try:
        assert market_date(con, FRI + datetime.timedelta(days=2)) == FRI
    finally:
        con.close()


def test_an_empty_database_has_no_market_date(pg_db):
    con = get_connection()
    try:
        assert market_date(con, None) is None
    finally:
        con.close()
    assert db.get_database_stats(force_refresh=True)["market_date"] is None


def test_the_status_poll_serves_the_market_date(pg_db):
    _the_week_of_20_nov()
    db.invalidate_database_stats_cache()
    body = TestClient(app).get("/api/meta/status").json()
    assert body["market_date"] == "2026-11-20"
    assert body["max_date"] == "2026-11-22"


def test_database_stats_are_counted_once_per_data_change(pg_db):
    """The date picker polls /api/meta/status every minute; the stats behind it used to expire
    every 2 minutes, re-counting all of nav_history (37.7M rows, ~1 s) with nothing changed."""
    from app.db import connection

    db.invalidate_database_stats_cache()
    _navs(THU, 3)
    assert db.get_database_stats()["nav_count"] == 3
    _navs(FRI, 2)  # written without a version bump: the cached count stands
    assert db.get_database_stats()["nav_count"] == 3
    connection.bump_data_version()  # what every sync, backfill and Dagster write does
    assert db.get_database_stats()["nav_count"] == 5
    assert db.get_data_quality()["nav_count"] == 5
