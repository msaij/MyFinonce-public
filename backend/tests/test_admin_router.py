"""Tests for app/routers/admin.py (Phase 9 -- Data Management page) and
app/app_logging.py's ring-buffer + SSE pub/sub mechanics.

The live SSE endpoint itself (GET /api/admin/logs/stream) is deliberately NOT
exercised through TestClient here: its generator loops forever (by design --
it's a long-lived push connection), and a plain client.get() on a streaming
response consumes it to completion, which would hang the test suite. Instead,
app_logging's subscribe()/broadcast()/entry_matches() are tested directly
(the actual logic the endpoint is a thin wrapper over), and the endpoint's
mere presence/registration is covered indirectly by every other test in this
file importing app.main successfully.
"""

import asyncio
import datetime

import pytest
from fastapi.testclient import TestClient

from app import amfi_sync, app_logging
from app.core.config import settings
from app.db import connection
from app.db import queries as db
from app.main import app


@pytest.fixture()
def client(pg_db, monkeypatch):
    # TestClient(app) triggers the real startup event, including
    # amfi_sync.ensure_sync_daemon_running() -- force this off regardless of the
    # container's real ENABLE_SYNC_DAEMON env var (defaults True as of Phase 9), or
    # every test run spins up a real background daemon thread making real network
    # calls to live AMFI servers. See test_api_quant.py's matching fixture comment
    # for the concrete incident this guards against.
    monkeypatch.setattr(settings, "enable_sync_daemon", False)
    monkeypatch.setattr(settings, "admin_token_optional", True)
    with TestClient(app) as c:
        con = connection.get_connection()
        con.execute(
            "INSERT INTO schemes (scheme_code, scheme_name, fund_house, category, plan_type, option_type, ter_status) VALUES "
            "(111, 'Fund A', 'AMC1', 'Equity Scheme - Large Cap Fund', 'Direct', 'Growth', 'official'),"
            "(222, 'Fund B', 'AMC2', 'Debt Scheme - Liquid Fund', 'Direct', 'Growth', 'legacy_unverified')"
        )
        con.execute("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (111, '2026-01-01', 100.0), (222, '2026-01-01', 50.0)")
        con.close()
        db.refresh_summary_table()
        yield c


class TestStatus:
    def test_status_returns_all_expected_sections(self, client):
        resp = client.get("/api/admin/status")
        assert resp.status_code == 200
        body = resp.json()
        for key in ("stats", "staleness", "sync_history", "ter_sync_history", "cost_coverage", "ter_backfill_status", "backfill_status", "ter_portal_url"):
            assert key in body
        assert body["stats"]["schemes_count"] == 2
        assert body["cost_coverage"]["total_schemes"] == 2
        # The server's own clock, which the page measures the browser's against.
        import time
        assert abs(body["server_time"] - time.time()) < 60


def _wait_for_job(client, timeout=10.0):
    """Manual syncs run in the background; wait for the tracker to go idle."""
    import time
    end = time.time() + timeout
    while time.time() < end:
        job = client.get("/api/admin/status").json()["sync_job"]
        if not job["is_running"]:
            return job
        time.sleep(0.05)
    raise AssertionError("sync job did not finish")


class TestManualActions:
    def test_trigger_daily_sync_runs_in_the_background_and_records_its_outcome(self, client, monkeypatch):
        monkeypatch.setattr(amfi_sync, "sync_daily_nav", lambda _trigger="manual": (True, "Synced 5 schemes"))
        resp = client.post("/api/admin/sync/daily")
        assert resp.status_code == 200 and resp.json()["success"] is True
        last = _wait_for_job(client)["last"]["nav"]
        assert last["ok"] is True and last["message"] == "Synced 5 schemes" and last["trigger"] == "manual"

    def test_a_failed_daily_sync_is_recorded_as_failed(self, client, monkeypatch):
        monkeypatch.setattr(amfi_sync, "sync_daily_nav", lambda _trigger="manual": (False, "AMFI portal unreachable"))
        assert client.post("/api/admin/sync/daily").status_code == 200
        last = _wait_for_job(client)["last"]["nav"]
        assert last["ok"] is False and "AMFI portal unreachable" in last["message"]

    def test_trigger_ter_sync(self, client, monkeypatch):
        monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual": (True, "TER sync ok"))
        assert client.post("/api/admin/sync/ter").status_code == 200
        assert _wait_for_job(client)["last"]["ter"]["message"] == "TER sync ok"

    def test_a_second_sync_is_refused_while_one_runs(self, client, monkeypatch):
        import threading
        release = threading.Event()
        monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual": (release.wait(5), (True, "ok"))[1])
        assert client.post("/api/admin/sync/ter").status_code == 200
        busy = client.post("/api/admin/sync/daily")
        assert busy.status_code == 409 and "TER sync (manual)" in busy.json()["detail"]
        # Backfills and a manual rebuild wait too; stopping a backfill never does.
        assert client.post("/api/admin/backfill/historical/start", json={"start_year": 2025}).status_code == 409
        assert client.post("/api/admin/backfill/ter/start", json={"n_months": 12}).status_code == 409
        assert client.post("/api/admin/recompute-summary").status_code == 409
        assert client.post("/api/admin/backfill/historical/stop").status_code == 200
        assert client.get("/api/meta/status").json()["sync_activity"]["kind"] == "ter"
        release.set()
        _wait_for_job(client)

    def test_recompute_summary(self, client):
        resp = client.post("/api/admin/recompute-summary")
        assert resp.status_code == 200
        assert resp.json()["success"] is True


class TestFactorProxies:
    """The Data Management page's factor-proxy editor. Quant's factor attribution and
    Holdings' risk tab both name this screen when a proxy has no NAVs for the window."""

    def test_get_returns_current_values_and_defaults(self, client):
        body = client.get("/api/admin/factor-proxies").json()
        assert set(body) == {"proxies", "defaults"}
        assert "factor_proxy_market" in body["proxies"]

    def test_setting_a_proxy_to_a_real_scheme_sticks(self, client):
        resp = client.post("/api/admin/factor-proxies", json={"factor_proxy_market": 222})
        assert resp.status_code == 200, resp.text
        assert resp.json()["proxies"]["factor_proxy_market"] == 222
        assert client.get("/api/admin/factor-proxies").json()["proxies"]["factor_proxy_market"] == 222

    def test_a_code_with_no_scheme_is_refused(self, client):
        """Accepting it would only surface much later, as 'proxy funds lack NAV data'
        on a different page, with nothing pointing back at the typo."""
        resp = client.post("/api/admin/factor-proxies", json={"factor_proxy_market": 999999})
        assert resp.status_code == 422 and "999999" in resp.json()["detail"]
        assert client.get("/api/admin/factor-proxies").json()["proxies"]["factor_proxy_market"] != 999999

    def test_an_unknown_proxy_name_is_refused_not_silently_ignored(self, client):
        before = client.get("/api/admin/factor-proxies").json()["proxies"]
        resp = client.post("/api/admin/factor-proxies", json={"factor_proxy_typo": 111})
        assert resp.status_code == 422
        assert client.get("/api/admin/factor-proxies").json()["proxies"] == before


class TestDataAudit:
    """The row-level audit's HTTP surface; the checks themselves are in test_data_audit.py."""

    def test_latest_is_empty_before_the_first_run(self, client):
        resp = client.get("/api/admin/audit/latest")
        assert resp.status_code == 200
        body = resp.json()
        assert body["empty"] is True and body["checks"] == []

    def test_run_then_latest_returns_the_same_stored_run(self, client):
        resp = client.post("/api/admin/audit")
        assert resp.status_code == 200, resp.text
        run = resp.json()
        assert run["empty"] is False and run["trigger"] == "manual"
        names = [c["name"] for c in run["checks"]]
        assert "option_vs_isin" in names and "orphan_history" in names
        # The fixture's two schemes are internally consistent: nothing must be flagged as an error.
        assert run["summary"]["errors"] == 0 and run["summary"]["check_failures"] == 0

        latest = client.get("/api/admin/audit/latest").json()
        assert latest["run_id"] == run["run_id"]
        assert [c["count"] for c in latest["checks"]] == [c["count"] for c in run["checks"]]

    def test_running_the_audit_requires_the_admin_token(self, client, monkeypatch):
        monkeypatch.setattr(settings, "admin_token_optional", False)
        monkeypatch.setattr(settings, "admin_token", "s3cret")
        assert client.post("/api/admin/audit").status_code == 401
        assert client.post("/api/admin/audit", headers={"X-Admin-Token": "wrong"}).status_code == 401
        assert client.post("/api/admin/audit", headers={"X-Admin-Token": "s3cret"}).status_code == 200
        # Reading the stored result is open, like /verify and /status.
        assert client.get("/api/admin/audit/latest").status_code == 200


class TestBackfillCounts:
    """Both "since <year>" buttons must state what the engine will actually do. The TER
    estimate used to be computed in the browser and was wrong twice over: a stray constant
    (a nine-month "since 2026" was offered as 18 months) and no awareness of AMFI's 2018
    floor (a "since 2015" claimed 150 months for a range holding 105)."""

    def test_ter_month_count_spans_january_of_that_year_to_this_month(self, client):
        today = datetime.date.today()
        body = client.get(f"/api/admin/backfill/ter/month-count?start_year={today.year}").json()
        assert body["total_months"] == today.month
        assert body["oldest_month"] == f"01-{today.year}"
        assert body["newest_month"] == today.strftime("%m-%Y")

    def test_ter_month_count_stops_at_the_portals_own_earliest_year(self, client):
        deep = client.get("/api/admin/backfill/ter/month-count?start_year=2005").json()
        floor = client.get("/api/admin/backfill/ter/month-count?start_year=2018").json()
        assert deep["total_months"] == floor["total_months"]
        assert deep["oldest_month"] == "01-2018"

    def test_nav_chunk_count_matches_the_chunks_the_worker_would_run(self, client):
        body = client.get("/api/admin/backfill/chunk-count?start_year=2024").json()
        assert body["total_chunks"] == len(amfi_sync.generate_backfill_chunks(2024))


class TestBackfillControls:
    def test_start_ter_backfill(self, client, monkeypatch):
        captured = {}

        def fake_start(n_months, resume):
            captured.update(n_months=n_months, resume=resume)
            return True

        monkeypatch.setattr(amfi_sync, "start_ter_backfill", fake_start)
        resp = client.post("/api/admin/backfill/ter/start", json={"n_months": 6})
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert captured == {"n_months": 6, "resume": True}, "resume defaults to resuming"

    def test_start_ter_backfill_can_be_told_to_refetch_completed_months(self, client, monkeypatch):
        """Repairing stored data needs the months that are already marked done, since being
        wrong is not the same as being absent -- the default would skip exactly those."""
        captured = {}

        def fake_start(n_months, resume):
            captured.update(n_months=n_months, resume=resume)
            return True

        monkeypatch.setattr(amfi_sync, "start_ter_backfill", fake_start)
        resp = client.post("/api/admin/backfill/ter/start", json={"n_months": 6, "resume": False})
        assert resp.status_code == 200
        assert captured == {"n_months": 6, "resume": False}

    def test_start_ter_backfill_conflict_is_409(self, client, monkeypatch):
        monkeypatch.setattr(amfi_sync, "start_ter_backfill", lambda n_months, resume: False)
        resp = client.post("/api/admin/backfill/ter/start", json={"n_months": 6})
        assert resp.status_code == 409

    def test_stop_ter_backfill(self, client, monkeypatch):
        called = {}
        monkeypatch.setattr(amfi_sync, "stop_ter_backfill", lambda: called.setdefault("stopped", True))
        resp = client.post("/api/admin/backfill/ter/stop")
        assert resp.status_code == 200
        assert called.get("stopped") is True

    def test_start_historical_backfill_defaults(self, client, monkeypatch):
        captured = {}

        def fake_start(start_year, max_chunks, resume):
            captured["start_year"] = start_year
            captured["max_chunks"] = max_chunks
            captured["resume"] = resume
            return True

        monkeypatch.setattr(amfi_sync, "start_historical_backfill", fake_start)
        resp = client.post("/api/admin/backfill/historical/start", json={})
        assert resp.status_code == 200
        # resume defaults to True: an omitted flag must never silently trigger a
        # full re-download of every date range the user already has.
        assert captured == {"start_year": 2020, "max_chunks": None, "resume": True}

    def test_start_historical_backfill_forwards_resume_false(self, client, monkeypatch):
        captured = {}
        monkeypatch.setattr(amfi_sync, "start_historical_backfill",
                            lambda start_year, max_chunks, resume: captured.setdefault("resume", resume) or True)
        resp = client.post("/api/admin/backfill/historical/start", json={"resume": False})
        assert resp.status_code == 200
        assert captured["resume"] is False

    def test_start_historical_backfill_conflict_is_409(self, client, monkeypatch):
        monkeypatch.setattr(amfi_sync, "start_historical_backfill",
                            lambda start_year, max_chunks, resume: False)
        resp = client.post("/api/admin/backfill/historical/start", json={"start_year": 2025, "max_chunks": 4})
        assert resp.status_code == 409


class TestLogsEndpoint:
    def test_get_logs_returns_captured_entries(self, client):
        import logging

        app_logging.ensure_log_capture_installed()
        logging.getLogger("test_admin_router").info("a distinctive test log line")
        resp = client.get("/api/admin/logs", params={"contains": "distinctive test log line"})
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["entries"]) >= 1
        assert body["entries"][0]["message"] == "a distinctive test log line"
        assert body["total_captured"] >= 1


class TestAppLoggingCore:
    """Direct tests of app_logging.py's buffer/filter/SSE-broadcast mechanics --
    see this file's module docstring for why the SSE HTTP endpoint itself isn't
    exercised via TestClient."""

    def test_entry_matches_level_filter(self):
        entry = {"time": datetime.datetime.now(), "level": "INFO", "logger": "x", "message": "hello"}
        assert app_logging.entry_matches(entry, "INFO", "") is True
        assert app_logging.entry_matches(entry, "WARNING", "") is False

    def test_an_exception_reaches_the_log_with_its_traceback(self):
        """Without it, the Data Management log said only that something failed; the reason
        was in `docker logs`."""
        import logging

        app_logging.ensure_log_capture_installed()
        try:
            raise ValueError("a distinctive failure reason")
        except ValueError:
            logging.getLogger("test_admin_router").exception("evaluation failed")
        entry = app_logging.get_recent_logs(limit=5, contains="evaluation failed")[0]
        assert "ValueError: a distinctive failure reason" in entry["traceback"]
        assert "raise ValueError" in entry["traceback"]
        # The filter box finds a failure by its reason, not only by its message.
        assert app_logging.get_recent_logs(limit=5, contains="distinctive failure reason")[0] is entry
        logging.getLogger("test_admin_router").info("no exception here")
        assert app_logging.get_recent_logs(limit=1)[0]["traceback"] is None

    def test_entry_matches_text_filter_checks_message_and_logger(self):
        entry = {"time": datetime.datetime.now(), "level": "INFO", "logger": "amfi_sync", "message": "hello world"}
        assert app_logging.entry_matches(entry, "INFO", "world") is True
        assert app_logging.entry_matches(entry, "INFO", "amfi") is True
        assert app_logging.entry_matches(entry, "INFO", "nomatch") is False

    def test_broadcast_delivers_to_subscribed_queue(self):
        async def run():
            loop = asyncio.get_running_loop()
            app_logging.set_main_loop(loop)
            queue = await app_logging.subscribe()
            try:
                app_logging.ensure_log_capture_installed()
                import logging

                logging.getLogger("test_admin_router").warning("broadcast probe message")
                entry = await asyncio.wait_for(queue.get(), timeout=2.0)
                assert entry["message"] == "broadcast probe message"
                assert entry["level"] == "WARNING"
            finally:
                app_logging.unsubscribe(queue)

        asyncio.run(run())

    def test_unsubscribed_queue_receives_nothing_further(self):
        async def run():
            loop = asyncio.get_running_loop()
            app_logging.set_main_loop(loop)
            queue = await app_logging.subscribe()
            app_logging.unsubscribe(queue)
            app_logging.ensure_log_capture_installed()
            import logging

            logging.getLogger("test_admin_router").info("post-unsubscribe message")
            await asyncio.sleep(0.05)
            assert queue.empty()

        asyncio.run(run())
