"""Router-level test for app/routers/quant.py -- specifically the one piece of
logic that lives only in the router, not in services/quant_service.py itself:
stripping the bulky regression_points DataFrame-turned-records out of the
benchmark.metrics response, and mapping a service-level {"error": ...} dict to
a 422 HTTP response. Full metric/figure correctness is covered at the service
level in test_quant_service.py; this only proves the HTTP boundary behaves.
"""

import datetime

import pytest
from fastapi.testclient import TestClient

from app.sync import scheduler
from app.core.config import settings
from app.db import connection
from app.db import queries as db
from app.main import app

N_DAYS = 120
START = datetime.date(2025, 1, 1)
DATES = [START + datetime.timedelta(days=i) for i in range(N_DAYS)]


@pytest.fixture()
def client(pg_db, monkeypatch):
    # TestClient(app) triggers the real startup event, including
    # scheduler.ensure_sync_daemon_running() -- force this off regardless of the
    # container's real ENABLE_SYNC_DAEMON env var (defaults True as of Phase 9), or
    # every test run spins up a real background daemon thread that makes real
    # network calls to live AMFI servers (confirmed the hard way: a 21,124-row TER
    # portal fetch fired mid test-suite-run once the default flipped, dramatically
    # slowing every test in this file down while it happened).
    monkeypatch.setattr(settings, "enable_sync_daemon", False)

    with TestClient(app) as c:  # triggers the startup event (db.init_db(); daemon forced off above)
        con = connection.get_connection()
        con.execute(
            "INSERT INTO schemes (scheme_code, scheme_name, fund_house, category, plan_type, option_type, expense_ratio, ter_status) VALUES "
            "(111, 'Test Large Cap Fund - Direct Plan - Growth', 'AMC1', 'Equity Scheme - Large Cap Fund', 'Direct', 'Growth', 1.1, 'official'),"
            "(222, 'Peer Large Cap Fund - Direct Plan - Growth', 'AMC2', 'Equity Scheme - Large Cap Fund', 'Direct', 'Growth', 1.3, 'official')"
        )
        rows = []
        for i, d in enumerate(DATES):
            rows.append((111, d.isoformat(), round(100.0 * (1.0 + 0.0006 * i), 4)))
            rows.append((222, d.isoformat(), round(50.0 * (1.0 + 0.0004 * i), 4)))
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)", rows)
        con.close()
        db.refresh_summary_table()
        yield c


def test_quant_endpoint_strips_regression_points_from_the_response(client):
    resp = client.get(
        "/api/quant/111",
        params={"start_date": DATES[10].isoformat(), "end_date": DATES[-1].isoformat(), "bench_mode": "Custom Peer Mutual Fund", "custom_peer_code": 222},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["benchmark"]["available"] is True
    assert "regression_points" not in body["benchmark"]["metrics"]
    assert "beta" in body["benchmark"]["metrics"]
    assert "capm_regression" not in body["figures"]  # the scatter chart is gone from the page


def test_quant_endpoint_maps_service_error_to_422(client):
    resp = client.get("/api/quant/999999", params={"start_date": DATES[0].isoformat(), "end_date": DATES[-1].isoformat()})
    assert resp.status_code == 422


@pytest.mark.parametrize("path", ["/api/quant/111", "/api/quant/111/factors", "/api/quant/111/tail-risk"])
def test_the_risk_free_rate_is_bounded_like_compare_and_holdings(client, path):
    """650 for 6.50 used to go straight into Sharpe, alpha and the factor regression."""
    window = {"start_date": DATES[0].isoformat(), "end_date": DATES[-1].isoformat()}
    for bad in (-1, 650):
        resp = client.get(path, params={**window, "risk_free_rate_pct": bad})
        assert resp.status_code == 422, (path, bad)


# --- /factors window contract (ported from the retired adversarial suites) -----------
# Callers rely on these exact 422 messages.

@pytest.mark.parametrize("start,end,message", [
    ("2025-01-01", "2025-01-07", "Insufficient trading days"),   # 7 days of NAVs, 60 required
    ("2015-01-01", "2015-01-10", "No NAV records found"),        # before the scheme's history
    ("2099-01-01", "2099-12-31", "No NAV records found"),        # far future
])
def test_factors_window_errors_are_clear_422s(client, start, end, message):
    resp = client.get("/api/quant/111/factors", params={"start_date": start, "end_date": end})
    assert resp.status_code == 422
    assert message in str(resp.json()["detail"])