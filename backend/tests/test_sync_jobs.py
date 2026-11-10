"""The sync job tracker: one job at a time, every trigger visible, the last run of each kind
kept across restarts, and a missed nightly refresh caught up with the full chain."""

import datetime
import threading
import types

import pytest

from app import amfi_sync

IST_MIDNIGHT = datetime.datetime(2026, 9, 28, 0, 0)


def _at(ist: datetime.datetime):
    """(epoch, IST datetime) pair for full_refresh_due, anchored on a fixed epoch."""
    base_epoch = 1_800_000_000.0
    return base_epoch + (ist - IST_MIDNIGHT).total_seconds(), ist


def test_a_refresh_is_due_until_one_succeeds_after_the_nightly_slot():
    now_epoch, now_ist = _at(datetime.datetime(2026, 9, 28, 9, 0))
    slot_epoch = now_epoch - (now_ist - datetime.datetime(2026, 9, 28, 0, 5)).total_seconds()
    assert amfi_sync.full_refresh_due(None, now_epoch, now_ist) is True
    # Yesterday's success is not enough once today's 00:05 has passed (the machine was off).
    assert amfi_sync.full_refresh_due({"ok": True, "finished_at": slot_epoch - 3600}, now_epoch, now_ist) is True
    assert amfi_sync.full_refresh_due({"ok": True, "finished_at": slot_epoch + 60}, now_epoch, now_ist) is False


def test_a_failed_refresh_is_retried_but_not_hammered():
    now_epoch, now_ist = _at(datetime.datetime(2026, 9, 28, 9, 0))
    assert amfi_sync.full_refresh_due({"ok": False, "finished_at": now_epoch - 600}, now_epoch, now_ist) is False
    assert amfi_sync.full_refresh_due({"ok": False, "finished_at": now_epoch - 4 * 3600}, now_epoch, now_ist) is True


def test_before_five_past_midnight_yesterdays_slot_counts():
    now_epoch, now_ist = _at(datetime.datetime(2026, 9, 28, 0, 2))
    yesterday_slot = now_epoch - (now_ist - datetime.datetime(2026, 9, 27, 0, 5)).total_seconds()
    assert amfi_sync.full_refresh_due({"ok": True, "finished_at": yesterday_slot + 10}, now_epoch, now_ist) is False


def test_a_restart_refetches_ter_only_when_the_last_fetch_is_hours_old():
    now = 1_800_000_000.0
    hour = 3600
    assert amfi_sync.startup_ter_due({}, now) is True
    assert amfi_sync.startup_ter_due({"ter": {"ok": True, "finished_at": now - hour}}, now) is False
    # The nightly full refresh ends with a TER fetch, so it counts too -- when that step worked.
    good_full = {"ok": True, "finished_at": now - 2 * hour, "result": {"ter": {"ok": True}}}
    assert amfi_sync.startup_ter_due({"full": good_full}, now) is False
    assert amfi_sync.startup_ter_due({"ter": {"ok": True, "finished_at": now - 7 * hour}}, now) is True
    # A failed fetch is no reason to skip one.
    assert amfi_sync.startup_ter_due({"ter": {"ok": False, "finished_at": now - 60}}, now) is True


def test_a_full_refresh_whose_ter_step_failed_does_not_count_as_a_fetch():
    """The run's own `ok` is its NAVs'. Trusting it skipped the startup TER after a night the
    TER step failed, so nothing fetched TER until the next 00:05."""
    now = 1_800_000_000.0
    failed_ter = {"ok": True, "finished_at": now - 3600, "result": {"ter": {"ok": False, "message": "portal down"}}}
    assert amfi_sync.startup_ter_due({"full": failed_ter}, now) is True
    # A record from older code with no per-step result proves nothing either.
    assert amfi_sync.startup_ter_due({"full": {"ok": True, "finished_at": now - 3600}}, now) is True


def test_only_one_job_runs_and_its_outcome_is_kept(pg_db):
    seen = {}

    def body(trigger, step):
        step("Working")
        seen["activity"] = amfi_sync.current_sync_activity()
        # A second job while this one runs is skipped, not stacked.
        seen["second"] = amfi_sync.run_sync_job("nav", "scheduled_23:30", lambda t, s: {"ok": True})
        return {"ok": True, "message": "done"}

    assert amfi_sync.run_sync_job("ter", "startup", body) == {"ok": True, "message": "done"}
    assert seen["activity"]["kind"] == "ter" and seen["activity"]["step"] == "Working"
    assert seen["second"] is None
    assert amfi_sync.current_sync_activity() is None
    last = amfi_sync.get_sync_job_status()["last"]
    assert last["ter"]["ok"] is True and last["ter"]["trigger"] == "startup" and last["ter"]["message"] == "done"
    assert last["nav"] is None


def test_a_job_that_raises_is_recorded_and_releases_the_tracker(pg_db):
    def boom(trigger, step):
        raise RuntimeError("AMFI down")

    assert amfi_sync.run_sync_job("full", "scheduled_00:05", boom) == {"ok": False, "message": "AMFI down"}
    assert amfi_sync.current_sync_activity() is None
    assert amfi_sync.get_sync_job_status()["last"]["full"]["ok"] is False


def test_catch_up_runs_the_full_chain_when_the_nightly_refresh_was_missed(pg_db, monkeypatch):
    ran = []
    monkeypatch.setattr(amfi_sync, "is_database_stale", lambda: (False, datetime.date(2026, 9, 25), datetime.date(2026, 9, 25)))
    monkeypatch.setattr(amfi_sync, "sync_all", lambda _trigger="manual", progress=None, **_: (ran.append(("full", _trigger)), {"ok": True})[1])
    assert amfi_sync.catch_up("startup") == "full"
    assert ran == [("full", "startup")]
    # Once it has succeeded, the next heartbeat has nothing to do.
    assert amfi_sync.catch_up("heartbeat") is None


def test_catch_up_does_only_navs_when_the_refresh_is_current(pg_db, monkeypatch):
    amfi_sync.run_sync_job("full", "scheduled_00:05", lambda t, s: {"ok": True})
    monkeypatch.setattr(amfi_sync, "is_database_stale", lambda: (True, datetime.date(2026, 9, 25), datetime.date(2026, 9, 26)))
    monkeypatch.setattr(amfi_sync, "sync_daily_nav", lambda _trigger="manual", **_: (True, "NAVs in"))
    assert amfi_sync.catch_up("heartbeat") == "catchup"
    assert amfi_sync.get_sync_job_status()["last"]["catchup"]["message"] == "NAVs in"


def test_tonights_nav_gap_is_pending_until_the_evening_sync_has_had_its_slot(monkeypatch):
    """1 Oct 2026, 23:01: AMFI had published the day's NAVs and the top bar told the owner
    to catch up in Data Management -- half an hour before the scheduled 23:30 sync would."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "enable_sync_daemon", True)
    at = lambda day, h, m: datetime.datetime(2026, 10, day, h, m)
    pending = amfi_sync.evening_sync_pending
    assert not pending(at(1, 22, 59))        # nothing published yet: not stale at all
    assert pending(at(1, 23, 1)) and pending(at(1, 23, 49))
    assert not pending(at(1, 23, 51))        # slot + grace gone: behind means overdue
    assert not pending(at(3, 23, 10))        # Saturday: nothing new is expected tonight
    monkeypatch.setattr(settings, "enable_sync_daemon", False)
    assert not pending(at(1, 23, 10))        # no daemon, no scheduled sync to wait for


# --- split scan scope -----------------------------------------------------------------------


def test_the_nightly_split_scan_is_windowed_once_a_full_scan_is_recent(pg_db, monkeypatch):
    from app.db import queries as db

    db.init_db()
    calls = []
    monkeypatch.setattr(db, "normalize_nav_splits", lambda since=None: (calls.append(since), 0)[1])

    first = amfi_sync.normalize_splits()          # no full scan on record: run one
    second = amfi_sync.normalize_splits()         # one just ran: the window is enough
    assert first["scope"] == "full history" and calls[0] is None
    assert second["scope"].startswith("since ") and calls[1] is not None
    assert (amfi_sync._now_ist().date() - calls[1]).days == amfi_sync.NAV_SPLIT_SCAN_DAYS

    # A catch-up that filled older days widens the window to cover them.
    old = amfi_sync._now_ist().date() - datetime.timedelta(days=200)
    amfi_sync.normalize_splits(since=old)
    assert calls[2] == old


def test_a_failed_full_scan_still_adjusts_the_recent_window(pg_db, monkeypatch):
    """09 Nov 2026: the full scan timed out and no split was adjusted that night -- not even
    one from the day before -- and the unwritten meta key meant the same full scan again."""
    from app.db import queries as db

    db.init_db()
    calls = []

    def scan(since=None):
        calls.append(since)
        if since is None:
            raise RuntimeError("canceling statement due to statement timeout")
        return 3

    monkeypatch.setattr(db, "normalize_nav_splits", scan)
    result = amfi_sync.normalize_splits()
    assert calls[0] is None and calls[1] is not None
    assert (result["ok"], result["recent_ok"], result["rows_adjusted"]) == (False, True, 3)
    assert "statement timeout" in result["reason"]
    # Not recorded as a full scan, so the next night tries one again.
    assert db.get_sync_meta_values([amfi_sync.NAV_SPLIT_FULL_SCAN_META_KEY]) == {}


def test_a_failed_schedule_read_does_not_start_a_full_scan(monkeypatch):
    """Reading "never scanned" off a failed query started a 15-minute full scan."""
    from app.db import queries as db

    def broken(keys, strict=False):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(db, "get_sync_meta_values", broken)
    monkeypatch.setattr(db, "normalize_nav_splits", lambda since=None: pytest.fail("must not scan"))
    with pytest.raises(RuntimeError):
        amfi_sync.normalize_splits()


def test_the_evening_sync_repairs_recent_splits_before_judging_alerts(monkeypatch):
    """The 23:30 sync rebuilt and judged the owner's alerts with no split repair at all, so a
    split that day read as a -90% fall until 00:05 -- and the alert it tripped was kept."""
    calls = []
    monkeypatch.setattr(amfi_sync, "_sync_daily_nav_impl",
                        lambda refresh_summary=True: (calls.append(f"nav(refresh={refresh_summary})"), (True, "ok"))[1])
    monkeypatch.setattr(amfi_sync, "_record_sync_result", lambda *a: None)
    monkeypatch.setattr(amfi_sync.db, "normalize_nav_splits", lambda since=None: (calls.append(f"splits({since is not None})"), 0)[1])
    monkeypatch.setattr(amfi_sync.db, "refresh_summary_table", lambda: calls.append("rebuild"))
    monkeypatch.setattr(amfi_sync, "_evaluate_holdings_alerts", lambda: calls.append("alerts"))

    assert amfi_sync.sync_daily_nav(refresh_summary=True) == (True, "ok")
    # The window only (since is set): never the 15-minute full scan at 23:30.
    assert calls == ["nav(refresh=False)", "splits(True)", "rebuild", "alerts"]

    calls.clear()

    def boom(since=None):
        raise RuntimeError("statement timeout")

    monkeypatch.setattr(amfi_sync.db, "normalize_nav_splits", boom)
    ok, msg = amfi_sync.sync_daily_nav(refresh_summary=True)
    assert ok and "alerts were not checked" in msg
    assert calls == ["nav(refresh=False)", "rebuild"], "the NAVs landed; the alerts wait"


def test_a_current_ter_month_that_never_arrived_is_not_covered_by_the_previous_one(pg_db, monkeypatch):
    """The fallback to last month used to run whatever emptied the current month -- its first
    page failing included -- and then 1 lost page of 124 passed as near-complete: green, with
    the month the sync exists for missing entirely."""
    from app.amfi_ter_client import AmfiTerClient
    from app.db import queries as db

    db.init_db()
    con = amfi_sync.db.get_connection()
    try:  # A recent TER on record, so the daily sync asks for the current month only.
        con.execute("INSERT INTO ter_history (scheme_code, ter_date, total_ter_pct) VALUES (1, CURRENT_DATE, 1.0)")
    finally:
        con.close()
    monkeypatch.setattr(amfi_sync, "TER_PREVIOUS_MONTH_DAYS", 0)
    asked = []

    class RefusingClient(AmfiTerClient):
        def __init__(self, *a, **k):
            super().__init__(retry_cooldown_seconds=0)

        def _fetch_page(self, month, page, attempts=3, final=True):
            asked.append(month)
            if final:
                self._record_failure(month, page, "refused")
            return None

    monkeypatch.setattr(amfi_sync, "AmfiTerClient", RefusingClient)
    ok, msg = amfi_sync._sync_official_ter_impl()
    current = AmfiTerClient.current_month_str()
    assert ok is False
    assert set(asked) == {current}, "no fallback to the previous month"
    assert f"{current} could not be fetched at all" in msg


def test_a_lost_month_is_not_diluted_by_a_clean_one():
    """Summed across months, 30 lost pages of 100 beside a clean 200-page month read as 30 of
    300 and passed. Each month is judged on its own."""
    from app.amfi_ter_client import AmfiTerClient

    client = AmfiTerClient()
    client.month_pages = {"11-2026": {"total": 100, "failed": 30, "first_failed": 0},
                          "10-2026": {"total": 200, "failed": 0, "first_failed": 0}}
    (short,) = client.month_shortfalls(amfi_sync.TER_INCOMPLETE_FRACTION)
    assert short == {"month": "11-2026", "blocking": True,
                     "text": "11-2026 is missing 30 of 100 pages (AMFI rate limit)"}
    client.month_pages["11-2026"]["failed"] = 9
    assert client.month_shortfalls(amfi_sync.TER_INCOMPLETE_FRACTION)[0]["blocking"] is False


def test_a_week_old_full_scan_is_repeated(pg_db, monkeypatch):
    from app.db import queries as db

    db.init_db()
    stale = amfi_sync.time.time() - amfi_sync.NAV_SPLIT_FULL_SCAN_EVERY_SECONDS - 60
    db.set_sync_meta_value(amfi_sync.NAV_SPLIT_FULL_SCAN_META_KEY, str(stale))
    monkeypatch.setattr(db, "normalize_nav_splits", lambda since=None: 0)
    assert amfi_sync.normalize_splits()["scope"] == "full history"


# --- writes wait for WRITE_LOCK; downloads do not ---------------------------------------------


def _hold_write_lock():
    """Holds WRITE_LOCK on another thread, as a backfill merge or rebuild would."""
    held, release = threading.Event(), threading.Event()

    def holder():
        with amfi_sync.db.WRITE_LOCK:
            held.set()
            release.wait(10)

    t = threading.Thread(target=holder)
    t.start()
    assert held.wait(5)
    return release, t


def test_the_daily_download_does_not_wait_for_another_writers_lock(monkeypatch):
    downloaded = threading.Event()

    class FakeClient:
        def download_daily_report(self):
            downloaded.set()
            return None   # ends the sync before any write

    monkeypatch.setattr(amfi_sync, "AmfiClient", FakeClient)
    release, holder = _hold_write_lock()
    worker = threading.Thread(target=amfi_sync._sync_daily_nav_impl)
    worker.start()
    try:
        assert downloaded.wait(3), "the NAV download waited behind a lock only writes need"
    finally:
        release.set()
        worker.join(10)
        holder.join(10)


def test_a_backfill_chunk_downloads_before_it_takes_the_lock(monkeypatch):
    downloaded = threading.Event()

    class FakeClient:
        def download_bulk_historical_report(self, from_date, to_date):
            downloaded.set()
            return ""     # unusable: raises ChunkDownloadError before any write

    monkeypatch.setattr(amfi_sync, "AmfiClient", FakeClient)
    release, holder = _hold_write_lock()
    errors = []

    def run():
        try:
            amfi_sync.backfill_single_chunk(datetime.date(2026, 1, 1), datetime.date(2026, 3, 30))
        except amfi_sync.ChunkDownloadError as e:
            errors.append(e)

    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert downloaded.wait(3), "the chunk download waited behind a lock only the merge needs"
    finally:
        release.set()
        worker.join(10)
        holder.join(10)
    assert errors


# --- one backfill at a time -------------------------------------------------------------------


class _NoThread:
    started = 0

    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        _NoThread.started += 1


def _restore(state):
    saved = dict(state)
    return lambda: (state.clear(), state.update(saved))


def test_a_second_start_is_refused_before_the_first_worker_has_run(monkeypatch):
    """The run used to be claimed by the worker after a database read, so two quick Starts
    could both pass the check. Claimed in start_*, the second is refused at once."""
    restore_nav, restore_ter = _restore(amfi_sync.BACKFILL_STATE), _restore(amfi_sync.TER_BACKFILL_STATE)
    # Only amfi_sync sees the fake: patching threading.Thread itself would reach every
    # thread the process starts during the test.
    monkeypatch.setattr(amfi_sync, "threading", types.SimpleNamespace(Thread=_NoThread))
    _NoThread.started = 0
    try:
        amfi_sync.BACKFILL_STATE["is_running"] = False
        amfi_sync.TER_BACKFILL_STATE["is_running"] = False
        assert amfi_sync.start_historical_backfill(2015) is True
        assert amfi_sync.start_historical_backfill(2015) is False
        assert amfi_sync.start_ter_backfill(12) is True
        assert amfi_sync.start_ter_backfill(12) is False
        assert _NoThread.started == 2
    finally:
        restore_nav()
        restore_ter()


# --- TER health record ------------------------------------------------------------------------


def test_a_ter_backfill_month_stays_out_of_the_ter_sync_health_record(monkeypatch):
    monkeypatch.setattr(amfi_sync, "_TER_SYNC_HISTORY", dict(amfi_sync._TER_SYNC_HISTORY))
    monkeypatch.setattr(amfi_sync, "_sync_official_ter_impl", lambda months=None, stats=None: (False, "2019 month failed"))
    before = amfi_sync.get_ter_sync_history()

    amfi_sync.sync_official_ter(_trigger=amfi_sync.TER_BACKFILL_TRIGGER, months=["03-2019"])
    assert amfi_sync.get_ter_sync_history() == before

    amfi_sync.sync_official_ter(_trigger="manual")
    assert amfi_sync.get_ter_sync_history()["last_error"] == "2019 month failed"


def test_each_step_records_when_it_began(monkeypatch):
    """So the page can tell a slow step from a stuck one, rather than showing "running" with
    no way to see either."""
    seen = {}

    def body(trigger, step):
        seen["claimed"] = amfi_sync.current_sync_activity()["step_started_at"]
        step("Second step")
        seen["second"] = amfi_sync.current_sync_activity()
        return {"ok": True}

    monkeypatch.setattr(amfi_sync.db, "set_sync_meta_value", lambda *a: None)
    amfi_sync.run_sync_job("nav", "test", body)
    assert seen["claimed"] is not None
    assert seen["second"]["step"] == "Second step"
    assert seen["second"]["step_started_at"] >= seen["claimed"]
    assert amfi_sync.current_sync_activity() is None
