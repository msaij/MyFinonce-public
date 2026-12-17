"""Docker's healthcheck polls every 10 s, so its endpoint must stay cheap: /api/health
also gathers diagnostics, and polling it was the backend's costliest traffic."""

import pytest
from fastapi.testclient import TestClient

from app.db import queries as db
from app.main import app


def test_liveness_reaches_the_database_without_gathering_diagnostics(pg_db, monkeypatch):
    def diagnostics(*_a, **_k):
        pytest.fail("the liveness probe must not gather diagnostics")

    monkeypatch.setattr(db, "get_data_quality", diagnostics)
    monkeypatch.setattr(db, "get_database_stats", diagnostics)
    response = TestClient(app).get("/api/health/live")
    assert response.status_code == 200 and response.json() == {"status": "ok"}


def test_the_full_health_report_does_not_count_all_of_nav_history(pg_db, monkeypatch):
    """/api/health ran get_data_quality(), whose count(*) over 27M NAV rows is uncached,
    for three fields it can read with two indexed lookups."""
    def diagnostics(*_a, **_k):
        pytest.fail("/api/health must not run get_data_quality()")

    monkeypatch.setattr(db, "get_data_quality", diagnostics)
    body = TestClient(app).get("/api/health").json()
    assert body["status"] == "ok"
    assert set(body["factor_proxy_codes"]) >= {"factor_proxy_market", "factor_proxy_momentum"}
    assert "factor_market_last_nav" in body


def test_data_quality_still_reports_the_factor_proxies(pg_db):
    q = db.get_data_quality()
    assert q["factor_proxy_codes"] == db.factor_proxy_freshness()["factor_proxy_codes"]
    assert {"factor_market_last_nav", "factor_momentum_last_nav", "nav_count"} <= set(q)


def test_the_nav_gap_rate_counts_business_days_only(pg_db, monkeypatch):
    """Holidays counted as missing days, and liquid funds' weekend NAVs counted as sessions --
    one overstated the gap, the other hid it."""
    import datetime
    from app import nse_holiday_client
    from app.db import connection

    today = datetime.date.today()
    window = [today - datetime.timedelta(days=i) for i in range(91)]
    weekdays = [d for d in window if d.weekday() < 5]
    holiday = weekdays[len(weekdays) // 2]
    missing = weekdays[len(weekdays) // 3]                       # a real gap
    published = [d for d in weekdays if d not in (holiday, missing)] + [d for d in window if d.weekday() >= 5]
    con = connection.get_connection()
    try:
        con.execute("INSERT INTO schemes (scheme_code, scheme_name) VALUES (1, 'Liquid Fund')")
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (1, %s, 10)", [(d,) for d in published])
    finally:
        con.close()

    calendar = {"days": [{"date": holiday.isoformat(), "weekend": False, "trading_closed": True, "settlement_closed": True}]}
    monkeypatch.setattr(nse_holiday_client, "_good", (0.0, calendar))
    assert db.get_data_quality()["nav_gap_rate"] == pytest.approx(round(1 / (len(weekdays) - 1), 4))

    monkeypatch.setattr(nse_holiday_client, "_good", None)       # no calendar held: weekdays only
    assert db.get_data_quality()["nav_gap_rate"] == pytest.approx(round(2 / len(weekdays), 4))
