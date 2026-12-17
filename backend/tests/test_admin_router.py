"""Tests for app/routers/admin.py: the Data Management page's API."""

import datetime

import pytest
from fastapi.testclient import TestClient

from app.sync import scheduler
from app import amfi_sync
from app.core.config import settings
from app.db import connection
from app.db import queries as db
from app.main import app


@pytest.fixture()
def client(pg_db, monkeypatch):
    # TestClient(app) triggers the real startup event, including
    # scheduler.ensure_sync_daemon_running() -- force this off regardless of the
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
        for key in ("stats", "staleness", "sync_history", "ter_sync_history", "cost_coverage", "ter_portal_url",
                    "schedule_owner", "dagster_ui_url"):
            assert key in body
        # The API's own backfills are gone: the NAV and TER histories are Dagster's.
        assert "backfill_status" not in body and "backfill_progress" not in body
        assert "ter_backfill_status" not in body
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
        monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual", progress=None: (True, "TER sync ok"))
        assert client.post("/api/admin/sync/ter").status_code == 200
        assert _wait_for_job(client)["last"]["ter"]["message"] == "TER sync ok"

    def test_a_full_refresh_from_the_page_is_followed_by_the_ter_sync(self, client, monkeypatch):
        import time

        monkeypatch.setattr(amfi_sync, "sync_all", lambda _trigger="manual", progress=None, **_: {"ok": True, "message": "chain ok"})
        monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual", progress=None: (True, "TER after the chain"))
        assert client.post("/api/admin/sync/all").status_code == 200
        end = time.time() + 10
        last = {}
        while time.time() < end:  # the tracker is briefly idle between the two jobs
            last = client.get("/api/admin/status").json()["sync_job"]["last"]
            if (last.get("ter") or {}).get("message") == "TER after the chain":
                break
            time.sleep(0.05)
        assert last["full"]["message"] == "chain ok"
        assert last["ter"]["message"] == "TER after the chain" and last["ter"]["trigger"] == "manual"
        assert last["ter"]["started_at"] >= last["full"]["finished_at"]

    def test_a_second_sync_is_refused_while_one_runs(self, client, monkeypatch):
        import threading
        release = threading.Event()
        monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual", progress=None: (release.wait(5), (True, "ok"))[1])
        assert client.post("/api/admin/sync/ter").status_code == 200
        busy = client.post("/api/admin/sync/daily")
        assert busy.status_code == 409 and "TER sync (manual)" in busy.json()["detail"]
        # A manual rebuild waits too.
        assert client.post("/api/admin/recompute-summary").status_code == 409
        assert client.get("/api/meta/status").json()["sync_activity"]["kind"] == "ter"
        release.set()
        _wait_for_job(client)

    def test_recompute_summary(self, client):
        resp = client.post("/api/admin/recompute-summary")
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    def test_an_undo_is_refused_while_ter_history_is_written_in_dagster(self, client, monkeypatch):
        """"The newest TER write" would change under the undo. Allowed when Dagster cannot say."""
        from app.services import dagster

        monkeypatch.setattr(dagster, "ter_history_writing", lambda: True)
        resp = client.post("/api/admin/ter/undo-last-write")
        assert resp.status_code == 409 and "Dagster" in resp.json()["detail"]

        def down():
            raise dagster.DagsterUnavailable("Dagster did not answer.")

        monkeypatch.setattr(dagster, "ter_history_writing", down)
        resp = client.post("/api/admin/ter/undo-last-write")
        assert "Dagster" not in resp.json().get("detail", ""), "an unreachable Dagster must not block an undo"

    def test_with_dagster_owning_the_schedule_a_button_launches_a_dagster_run(self, client, monkeypatch):
        """Manual and scheduled runs then share one history in Dagster, and the API runs
        nothing itself."""
        from app.services import dagster
        from app.sync import ownership

        monkeypatch.setattr(ownership, "schedule_owner", lambda strict=False: "dagster")
        launched = []
        monkeypatch.setattr(dagster, "launch_sync", lambda kind: launched.append(kind) or {"run_id": "r1", "url": "http://ui/runs/r1"})
        monkeypatch.setattr(amfi_sync, "sync_daily_nav", lambda **_: pytest.fail("the API must not run it itself"))
        resp = client.post("/api/admin/sync/daily")
        assert resp.status_code == 200 and launched == ["nav"]
        assert resp.json()["run_url"] == "http://ui/runs/r1"

        monkeypatch.setattr(dagster, "launch_sync", lambda kind: (_ for _ in ()).throw(dagster.DagsterBusy("full_refresh is already queued in Dagster.")))
        busy = client.post("/api/admin/sync/all")
        assert busy.status_code == 409 and "already queued" in busy.json()["detail"]

        monkeypatch.setattr(dagster, "launch_sync", lambda kind: (_ for _ in ()).throw(dagster.DagsterUnavailable("Dagster did not answer.")))
        assert client.post("/api/admin/sync/ter").status_code == 503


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

    def test_a_proxy_change_clears_the_cached_results_built_on_the_old_one(self, client):
        """Market-data caches are kept until the next write, and this is one."""
        from app.db.connection import get_data_version

        before = get_data_version()
        assert client.post("/api/admin/factor-proxies", json={"factor_proxy_market": 222}).status_code == 200
        assert get_data_version() > before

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


class TestTerWriteUndo:
    def _write(self, total):
        import pandas as pd
        return db.write_ter_history(pd.DataFrame([{
            "scheme_code": 111, "ter_date": datetime.date(2026, 11, d), "base_expense_ratio_pct": total - 0.1,
            "brokerage_cost_pct": 0.0, "transaction_cost_pct": 0.0, "statutory_levies_pct": 0.1,
            "total_ter_pct": total, "source_url": "https://www.amfiindia.com/ter-of-mf-schemes"} for d in range(1, 6)]),
            label="router test")

    def test_the_write_log_lists_writes_newest_first(self, client):
        self._write(0.5)
        self._write(0.6)
        writes = client.get("/api/admin/ter/writes?limit=5").json()["writes"]
        assert [w["label"] for w in writes] == ["router test", "router test"]
        assert writes[0]["write_id"] > writes[1]["write_id"]
        assert writes[0]["changed_days"] == 5 and writes[0]["journal_kept"] is True

    def test_undo_puts_the_last_write_back_and_says_when_there_is_nothing_left(self, client):
        self._write(0.5)
        resp = client.post("/api/admin/ter/undo-last-write")
        assert resp.status_code == 200 and resp.json()["undone"]
        again = client.post("/api/admin/ter/undo-last-write")
        assert again.status_code == 409 and "no TER write to undo" in again.json()["detail"]

    def test_undo_requires_the_admin_token(self, client, monkeypatch):
        monkeypatch.setattr(settings, "admin_token_optional", False)
        monkeypatch.setattr(settings, "admin_token", "s3cret")
        self._write(0.5)
        assert client.post("/api/admin/ter/undo-last-write").status_code == 401
        assert client.post("/api/admin/ter/undo-last-write", headers={"X-Admin-Token": "s3cret"}).status_code == 200


class TestTerHistoryEndpoints:
    """The TER history is Dagster's, one month per partition; the API reports it and starts
    its backfill. The API's own TER backfill and its routes are gone."""

    def test_the_old_ter_backfill_routes_are_gone(self, client):
        assert client.post("/api/admin/backfill/ter/start", json={"n_months": 12}).status_code in (404, 405)
        assert client.post("/api/admin/backfill/ter/stop").status_code in (404, 405)
        assert client.get("/api/admin/backfill/ter/month-count?start_year=2024").status_code in (404, 405)

    def test_status_says_unavailable_when_dagster_does_not_answer(self, client):
        body = client.get("/api/admin/ter-history").json()
        assert body["available"] is False and "not reachable" in body["reason"]

    def test_status_passes_dagsters_figures_through(self, client, monkeypatch):
        from app.services import dagster

        monkeypatch.setattr(dagster, "ter_history_status", lambda: {"stored": 101, "missing": 0})
        assert client.get("/api/admin/ter-history").json() == {"available": True, "stored": 101, "missing": 0}

    def test_fill_missing_starts_a_backfill(self, client, monkeypatch):
        from app.services import dagster

        monkeypatch.setattr(dagster, "launch_missing_months",
                            lambda: {"months": 2, "backfill_id": "b1", "url": "http://ui/runs/b/b1"})
        body = client.post("/api/admin/ter-history/fill-missing").json()
        assert body == {"success": True, "months": 2, "url": "http://ui/runs/b/b1",
                        "message": "Fetching 2 months of TER history in Dagster."}

    def test_fill_missing_with_nothing_missing_says_so(self, client, monkeypatch):
        from app.services import dagster

        monkeypatch.setattr(dagster, "launch_missing_months", lambda: {"months": 0, "backfill_id": None, "url": None})
        body = client.post("/api/admin/ter-history/fill-missing").json()
        assert body["months"] == 0 and "nothing to fetch" in body["message"]

    def test_fill_missing_while_one_runs_is_409(self, client, monkeypatch):
        from app.services import dagster

        def busy():
            raise dagster.DagsterBusy("A TER-history backfill is already running (3 of 9 months done).")

        monkeypatch.setattr(dagster, "launch_missing_months", busy)
        resp = client.post("/api/admin/ter-history/fill-missing")
        assert resp.status_code == 409 and "already running" in resp.json()["detail"]

    def test_fill_missing_without_dagster_is_503(self, client):
        assert client.post("/api/admin/ter-history/fill-missing").status_code == 503

    def test_fill_missing_needs_the_admin_token(self, client, monkeypatch):
        monkeypatch.setattr(settings, "admin_token_optional", False)
        monkeypatch.setattr(settings, "admin_token", "s3cret")
        assert client.post("/api/admin/ter-history/fill-missing").status_code == 401


class TestNavHistoryEndpoints:
    """The NAV history is Dagster's; the API reports it and starts its backfill. The old
    chunked backfill's routes are gone."""

    def test_the_old_backfill_routes_are_gone(self, client):
        assert client.post("/api/admin/backfill/historical/start", json={"start_year": 2025}).status_code in (404, 405)
        assert client.post("/api/admin/backfill/historical/retry-failed").status_code in (404, 405)
        assert client.post("/api/admin/backfill/historical/stop").status_code in (404, 405)
        assert client.get("/api/admin/backfill/chunk-count?start_year=2024").status_code in (404, 405)

    def test_status_says_unavailable_when_dagster_does_not_answer(self, client):
        body = client.get("/api/admin/nav-history").json()
        assert body["available"] is False and "not reachable" in body["reason"]

    def test_status_passes_dagsters_figures_through(self, client, monkeypatch):
        from app.services import dagster

        monkeypatch.setattr(dagster, "nav_history_status", lambda: {"stored": 10, "missing": 2})
        assert client.get("/api/admin/nav-history").json() == {"available": True, "stored": 10, "missing": 2}

    def test_fill_missing_starts_a_backfill(self, client, monkeypatch):
        from app.services import dagster

        monkeypatch.setattr(dagster, "launch_missing_days", lambda: {"days": 3, "backfill_id": "b1", "url": "http://ui/runs/b/b1"})
        body = client.post("/api/admin/nav-history/fill-missing").json()
        assert body == {"success": True, "days": 3, "url": "http://ui/runs/b/b1", "message": "Fetching 3 days in Dagster."}

    def test_fill_missing_with_nothing_missing_says_so(self, client, monkeypatch):
        from app.services import dagster

        monkeypatch.setattr(dagster, "launch_missing_days", lambda: {"days": 0, "backfill_id": None, "url": None})
        body = client.post("/api/admin/nav-history/fill-missing").json()
        assert body["days"] == 0 and "nothing to fetch" in body["message"]

    def test_fill_missing_while_one_runs_is_409(self, client, monkeypatch):
        from app.services import dagster

        def busy():
            raise dagster.DagsterBusy("A NAV-history backfill is already running (10 of 20 days done).")

        monkeypatch.setattr(dagster, "launch_missing_days", busy)
        resp = client.post("/api/admin/nav-history/fill-missing")
        assert resp.status_code == 409 and "already running" in resp.json()["detail"]

    def test_fill_missing_without_dagster_is_503(self, client):
        assert client.post("/api/admin/nav-history/fill-missing").status_code == 503


class TestNavSplits:
    """Recorded unit splits: listed with their evidence, applied or rejected by hand. A
    decision changes nav_split_events only; AMFI's NAVs stay exactly as published."""

    @staticmethod
    def _seed_review_split():
        # Fund B reappears after a long silence at about twice its NAV: recorded, not applied.
        con = connection.get_connection()
        con.execute("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (222, '2026-03-01', 100.0)")
        con.close()
        assert db.record_nav_split_events() == {"applied": 0, "review": 0}

    @staticmethod
    def _adjusted(code):
        con = connection.get_connection()
        try:
            return [float(r[0]) for r in con.execute(
                "SELECT nav FROM nav_adjusted WHERE scheme_code = %s ORDER BY nav_date", (code,)).fetchall()]
        finally:
            con.close()

    def test_a_recorded_split_is_listed_with_its_evidence_and_reason(self, client):
        self._seed_review_split()
        body = client.get("/api/admin/nav-splits").json()
        assert body["counts"] == {"applied": 0, "review": 0, "rejected": 1}
        e = body["events"][0]
        assert (e["scheme_code"], e["scheme_name"], e["status"]) == (222, "Fund B", "rejected")
        assert (e["prev_nav_date"], e["prev_nav"], e["split_date"], e["nav"]) == ("2026-01-01", 50.0, "2026-03-01", 100.0)
        assert "59 days" in e["reason"]

    def test_applying_it_changes_the_adjusted_reading_and_never_a_nav(self, client):
        self._seed_review_split()
        assert self._adjusted(222) == [50.0, 100.0], "not applied: AMFI's figures stand"

        r = client.post("/api/admin/nav-splits/decide",
                        json={"scheme_code": 222, "split_date": "2026-03-01", "status": "applied"})
        assert r.status_code == 200, r.text
        assert self._adjusted(222) == [100.0, 100.0]
        con = connection.get_connection()
        try:
            raw = [float(r[0]) for r in con.execute("SELECT nav FROM nav_history WHERE scheme_code = 222 ORDER BY nav_date").fetchall()]
        finally:
            con.close()
        assert raw == [50.0, 100.0], "AMFI's figures are untouched"

        client.post("/api/admin/nav-splits/decide", json={"scheme_code": 222, "split_date": "2026-03-01", "status": "rejected"})
        assert self._adjusted(222) == [50.0, 100.0]
        assert db.record_nav_split_events() == {"applied": 0, "review": 0}, "detection leaves a decision alone"
        assert client.get("/api/admin/nav-splits").json()["counts"]["rejected"] == 1

    def test_deciding_needs_the_admin_token_and_a_real_event(self, client, monkeypatch):
        self._seed_review_split()
        assert client.post("/api/admin/nav-splits/decide",
                           json={"scheme_code": 222, "split_date": "2026-02-01", "status": "applied"}).status_code == 404
        assert client.post("/api/admin/nav-splits/decide",
                           json={"scheme_code": 222, "split_date": "2026-03-01", "status": "review"}).status_code == 422
        monkeypatch.setattr(settings, "admin_token_optional", False)
        monkeypatch.setattr(settings, "admin_token", "s3cret")
        assert client.post("/api/admin/nav-splits/decide",
                           json={"scheme_code": 222, "split_date": "2026-03-01", "status": "applied"}).status_code == 401
