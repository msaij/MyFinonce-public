"""The sync job tracker: one job at a time, every trigger visible, the last run of each kind
kept across restarts, and a missed nightly refresh caught up with the full chain."""

import datetime
import json
import threading

import pytest

from app.sync import jobs, scheduler, staleness
from app import amfi_sync

IST_MIDNIGHT = datetime.datetime(2026, 9, 28, 0, 0)


def _at(ist: datetime.datetime):
    """(epoch, IST datetime) pair for full_refresh_due, anchored on a fixed epoch."""
    base_epoch = 1_800_000_000.0
    return base_epoch + (ist - IST_MIDNIGHT).total_seconds(), ist


def test_a_refresh_is_due_until_one_succeeds_after_the_nightly_slot():
    now_epoch, now_ist = _at(datetime.datetime(2026, 9, 28, 9, 0))
    slot_epoch = now_epoch - (now_ist - datetime.datetime(2026, 9, 28, 0, 5)).total_seconds()
    assert scheduler.full_refresh_due(None, now_epoch, now_ist) is True
    # Yesterday's success is not enough once today's 00:05 has passed (the machine was off).
    assert scheduler.full_refresh_due({"ok": True, "finished_at": slot_epoch - 3600}, now_epoch, now_ist) is True
    assert scheduler.full_refresh_due({"ok": True, "finished_at": slot_epoch + 60}, now_epoch, now_ist) is False


def test_a_failed_refresh_is_retried_but_not_hammered():
    now_epoch, now_ist = _at(datetime.datetime(2026, 9, 28, 9, 0))
    assert scheduler.full_refresh_due({"ok": False, "finished_at": now_epoch - 600}, now_epoch, now_ist) is False
    assert scheduler.full_refresh_due({"ok": False, "finished_at": now_epoch - 4 * 3600}, now_epoch, now_ist) is True


def test_before_five_past_midnight_yesterdays_slot_counts():
    now_epoch, now_ist = _at(datetime.datetime(2026, 9, 28, 0, 2))
    yesterday_slot = now_epoch - (now_ist - datetime.datetime(2026, 9, 27, 0, 5)).total_seconds()
    assert scheduler.full_refresh_due({"ok": True, "finished_at": yesterday_slot + 10}, now_epoch, now_ist) is False


def test_a_restart_refetches_ter_only_when_the_last_fetch_is_hours_old():
    now = 1_800_000_000.0
    hour = 3600
    assert scheduler.startup_ter_due({}, now) is True
    assert scheduler.startup_ter_due({"ter": {"ok": True, "finished_at": now - hour}}, now) is False
    # The nightly full refresh ends with a TER fetch, so it counts too -- when that step worked.
    good_full = {"ok": True, "finished_at": now - 2 * hour, "result": {"ter": {"ok": True}}}
    assert scheduler.startup_ter_due({"full": good_full}, now) is False
    assert scheduler.startup_ter_due({"ter": {"ok": True, "finished_at": now - 7 * hour}}, now) is True
    # A failed fetch is no reason to skip one.
    assert scheduler.startup_ter_due({"ter": {"ok": False, "finished_at": now - 60}}, now) is True


def test_a_full_refresh_whose_ter_step_failed_does_not_count_as_a_fetch():
    """The run's own `ok` is its NAVs'. Trusting it skipped the startup TER after a night the
    TER step failed, so nothing fetched TER until the next 00:05."""
    now = 1_800_000_000.0
    failed_ter = {"ok": True, "finished_at": now - 3600, "result": {"ter": {"ok": False, "message": "portal down"}}}
    assert scheduler.startup_ter_due({"full": failed_ter}, now) is True
    # A record from older code with no per-step result proves nothing either.
    assert scheduler.startup_ter_due({"full": {"ok": True, "finished_at": now - 3600}}, now) is True


def test_only_one_job_runs_and_its_outcome_is_kept(pg_db):
    seen = {}

    def body(trigger, step):
        step("Working")
        seen["activity"] = jobs.current_sync_activity()
        # A second job while this one runs is skipped, not stacked.
        seen["second"] = jobs.run_sync_job("nav", "scheduled_23:30", lambda t, s: {"ok": True})
        return {"ok": True, "message": "done"}

    assert jobs.run_sync_job("ter", "startup", body) == {"ok": True, "message": "done"}
    assert seen["activity"]["kind"] == "ter" and seen["activity"]["step"] == "Working"
    assert seen["second"] is None
    assert jobs.current_sync_activity() is None
    last = jobs.get_sync_job_status()["last"]
    assert last["ter"]["ok"] is True and last["ter"]["trigger"] == "startup" and last["ter"]["message"] == "done"
    assert last["nav"] is None


def test_a_job_that_raises_is_recorded_and_releases_the_tracker(pg_db):
    def boom(trigger, step):
        raise RuntimeError("AMFI down")

    assert jobs.run_sync_job("full", "scheduled_00:05", boom) == {"ok": False, "message": "AMFI down"}
    assert jobs.current_sync_activity() is None
    assert jobs.get_sync_job_status()["last"]["full"]["ok"] is False


def test_catch_up_runs_the_full_chain_when_the_nightly_refresh_was_missed(pg_db, monkeypatch):
    ran = []
    monkeypatch.setattr(staleness, "is_database_stale", lambda: (False, datetime.date(2026, 9, 25), datetime.date(2026, 9, 25)))
    monkeypatch.setattr(amfi_sync, "sync_all", lambda _trigger="manual", progress=None, **_: (ran.append(("full", _trigger)), {"ok": True})[1])
    monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual", progress=None: (ran.append(("ter", _trigger)), (True, "ok"))[1])
    assert scheduler.catch_up("startup") == "full"
    # TER follows as its own job, after the chain has landed the NAVs.
    assert ran == [("full", "startup"), ("ter", "startup")]
    # Once it has succeeded, the next heartbeat has nothing to do.
    assert scheduler.catch_up("heartbeat") is None


def test_a_refresh_right_after_a_ter_sync_does_not_fetch_ter_again(pg_db, monkeypatch):
    """21 Nov 2026: the 00:05 refresh came due straight after a startup TER sync that had
    taken AMFI's throttled portal two hours. A refresh started by hand still fetches it."""
    ran = []
    monkeypatch.setattr(amfi_sync, "sync_all", lambda _trigger="manual", progress=None, **_: (ran.append("full"), {"ok": True})[1])
    monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual", progress=None: (ran.append("ter"), (True, "ok"))[1])

    jobs.run_sync_job("ter", "startup", jobs._ter_body)
    ran.clear()
    jobs.run_full_refresh("scheduled_00:05")
    assert ran == ["full"]

    ran.clear()
    jobs.run_full_refresh("manual")
    assert ran == ["full", "ter"]


def test_the_full_refreshs_log_says_how_its_ter_sync_ended(pg_db, monkeypatch, caplog):
    """The run is green once its NAVs land, so its log is where a failed TER fetch must show."""
    import logging

    monkeypatch.setattr(amfi_sync, "sync_all", lambda _trigger="manual", progress=None, **_: {"ok": True})
    monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual", progress=None: (False, "portal answered 503"))
    with caplog.at_level(logging.INFO, logger="amfi_sync"):
        jobs.run_full_refresh("manual")
    failed = [r for r in caplog.records if r.getMessage().startswith("TER sync after the full refresh failed")]
    assert len(failed) == 1 and failed[0].levelno == logging.WARNING
    assert "portal answered 503" in failed[0].getMessage() and "catch-up retries it" in failed[0].getMessage()

    caplog.clear()
    monkeypatch.setattr(amfi_sync, "sync_official_ter", lambda _trigger="manual", progress=None: (True, "Matched 9,191 schemes."))
    with caplog.at_level(logging.INFO, logger="amfi_sync"):
        jobs.run_full_refresh("manual")
    assert "TER sync after the full refresh: Matched 9,191 schemes." in [r.getMessage() for r in caplog.records]


def test_catch_up_does_only_navs_when_the_refresh_is_current(pg_db, monkeypatch):
    jobs.run_sync_job("full", "scheduled_00:05", lambda t, s: {"ok": True})
    monkeypatch.setattr(staleness, "is_database_stale", lambda: (True, datetime.date(2026, 9, 25), datetime.date(2026, 9, 26)))
    monkeypatch.setattr(amfi_sync, "sync_daily_nav", lambda _trigger="manual", **_: (True, "NAVs in"))
    assert scheduler.catch_up("heartbeat") == "catchup"
    assert jobs.get_sync_job_status()["last"]["catchup"]["message"] == "NAVs in"


def test_tonights_nav_gap_is_pending_until_the_evening_sync_has_had_its_slot(monkeypatch):
    """1 Oct 2026, 23:01: AMFI had published the day's NAVs and the top bar told the owner
    to catch up in Data Management -- half an hour before the scheduled 23:30 sync would."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "enable_sync_daemon", True)
    at = lambda day, h, m: datetime.datetime(2026, 10, day, h, m)
    pending = staleness.evening_sync_pending
    assert not pending(at(1, 22, 59))        # nothing published yet: not stale at all
    assert pending(at(1, 23, 1)) and pending(at(1, 23, 49))
    assert not pending(at(1, 23, 51))        # slot + grace gone: behind means overdue
    assert not pending(at(3, 23, 10))        # Saturday: nothing new is expected tonight
    monkeypatch.setattr(settings, "enable_sync_daemon", False)
    assert not pending(at(1, 23, 10))        # no daemon, no scheduled sync to wait for
    # The window itself does not ask about this process: Dagster's sensor runs with the
    # API's daemon flag off, and still has the 23:30 pass to wait for.
    assert staleness.in_evening_window(at(1, 23, 10)) and not staleness.in_evening_window(at(1, 23, 51))


def test_behind_only_tonight_means_everything_to_the_last_business_day_is_stored():
    """What the catch-up sensor leaves to the 23:30 pass: tonight's NAVs and nothing older."""
    thu, wed, mon, fri = (datetime.date(2026, 12, d) for d in (3, 2, 7, 4))
    at = lambda day, h, m: datetime.datetime.combine(day, datetime.time(h, m))
    only = staleness.behind_only_tonight
    assert only(wed, thu, at(thu, 23, 10))
    assert not only(datetime.date(2026, 12, 1), thu, at(thu, 23, 10))   # Tuesday missing too
    assert not only(wed, thu, at(thu, 23, 55))                           # the pass's slot is gone
    assert not only(wed, thu, at(thu, 22, 30))                           # not published yet
    assert only(fri, mon, at(mon, 23, 5))                                # Monday: Friday is the last day
    assert not only(None, thu, at(thu, 23, 10))


# --- split scan scope -----------------------------------------------------------------------


def test_the_nightly_split_scan_is_windowed_once_a_full_scan_is_recent(pg_db, monkeypatch):
    from app.db import queries as db

    db.init_db()
    calls = []
    monkeypatch.setattr(db, "record_nav_split_events", lambda since=None: (calls.append(since), {"applied": 0, "review": 0})[1])

    first = amfi_sync.record_splits()          # no full scan on record: run one
    second = amfi_sync.record_splits()         # one just ran: the window is enough
    assert first["scope"] == "full history" and calls[0] is None
    assert second["scope"].startswith("since ") and calls[1] is not None
    assert (amfi_sync._now_ist().date() - calls[1]).days == amfi_sync.NAV_SPLIT_SCAN_DAYS

    # A catch-up that filled older days widens the window to cover them.
    old = amfi_sync._now_ist().date() - datetime.timedelta(days=200)
    amfi_sync.record_splits(since=old)
    assert calls[2] == old


def test_a_failed_full_scan_still_scans_the_recent_window(pg_db, monkeypatch):
    """09 Nov 2026: the full scan timed out and no split was adjusted that night -- not even
    one from the day before -- and the unwritten meta key meant the same full scan again."""
    from app.db import queries as db

    db.init_db()
    calls = []

    def scan(since=None):
        calls.append(since)
        if since is None:
            raise RuntimeError("canceling statement due to statement timeout")
        return {"applied": 3, "review": 0}

    monkeypatch.setattr(db, "record_nav_split_events", scan)
    result = amfi_sync.record_splits()
    assert calls[0] is None and calls[1] is not None
    assert (result["ok"], result["recent_ok"], result["applied"]) == (False, True, 3)
    assert "statement timeout" in result["reason"]
    # Not recorded as a full scan, so the next night tries one again.
    assert db.get_sync_meta_values([amfi_sync.NAV_SPLIT_FULL_SCAN_META_KEY]) == {}


def test_a_failed_schedule_read_does_not_start_a_full_scan(monkeypatch):
    """Reading "never scanned" off a failed query started a 15-minute full scan."""
    from app.db import queries as db

    def broken(keys, strict=False):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(db, "get_sync_meta_values", broken)
    monkeypatch.setattr(db, "record_nav_split_events", lambda since=None: pytest.fail("must not scan"))
    with pytest.raises(RuntimeError):
        amfi_sync.record_splits()


def test_the_evening_sync_repairs_recent_splits_before_judging_alerts(monkeypatch):
    """The 23:30 sync rebuilt and judged the owner's alerts with no split repair at all, so a
    split that day read as a -90% fall until 00:05 -- and the alert it tripped was kept."""
    calls = []
    monkeypatch.setattr(amfi_sync, "_sync_daily_nav_impl",
                        lambda refresh_summary=True: (calls.append(f"nav(refresh={refresh_summary})"), (True, "ok"))[1])
    monkeypatch.setattr(amfi_sync, "_record_sync_result", lambda *a: None)
    monkeypatch.setattr(amfi_sync.db, "record_nav_split_events", lambda since=None: (calls.append(f"splits({since is not None})"), {"applied": 0, "review": 0})[1])
    monkeypatch.setattr(amfi_sync.db, "refresh_summary_table", lambda: calls.append("rebuild"))
    monkeypatch.setattr(amfi_sync, "_evaluate_holdings_alerts", lambda: calls.append("alerts"))

    assert amfi_sync.sync_daily_nav(refresh_summary=True) == (True, "ok")
    # The window only (since is set): never the 15-minute full scan at 23:30.
    assert calls == ["nav(refresh=False)", "splits(True)", "rebuild", "alerts"]

    calls.clear()

    def boom(since=None):
        raise RuntimeError("statement timeout")

    monkeypatch.setattr(amfi_sync.db, "record_nav_split_events", boom)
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


def test_each_daily_ter_fetch_is_logged_for_the_skip_decision(pg_db, monkeypatch):
    """Evidence for skipping an unchanged month: page 1's metadata beside a fingerprint of
    the month's contents, which must not depend on the order the pages arrived in."""
    from app.amfi_ter_client import AmfiTerClient

    client = AmfiTerClient()
    client.first_page_meta["11-2026"] = {"pageCount": 389}
    client.month_pages["11-2026"] = {"total": 389, "failed": 2, "first_failed": 0}

    def digest(*rows):
        d = amfi_sync._MonthDigest()
        for row in rows:
            d.add(row)
        return d

    one = amfi_sync._ter_probe_entry(client, "11-2026", digest({"a": 1}, {"b": 2}))
    other_order = amfi_sync._ter_probe_entry(client, "11-2026", digest({"b": 2}, {"a": 1}))
    changed = amfi_sync._ter_probe_entry(client, "11-2026", digest({"a": 1}, {"b": 3}))
    twice = amfi_sync._ter_probe_entry(client, "11-2026", digest({"a": 1}, {"a": 1}, {"b": 2}))
    assert one["digest"] == other_order["digest"] != changed["digest"]
    assert twice["digest"] != one["digest"], "a duplicated row is a change"
    assert (one["meta"], one["pages"], one["pages_failed"], one["rows"]) == ({"pageCount": 389}, 389, 2, 2)

    monkeypatch.setattr(amfi_sync, "TER_PROBE_KEEP", 2)
    for entry in (one, other_order, changed):
        amfi_sync._record_ter_probe([entry])
    key = amfi_sync.TER_PROBE_META_KEY
    log = json.loads(amfi_sync.db.get_sync_meta_values([key])[key])
    assert [e["digest"] for e in log] == [other_order["digest"], changed["digest"]], "the newest, capped"


def test_a_lost_month_is_not_diluted_by_a_clean_one():
    """Summed across months, 30 lost pages of 100 beside a clean 200-page month read as 30 of
    300 and passed. Each month is judged on its own."""
    from app.amfi_ter_client import AmfiTerClient

    client = AmfiTerClient()
    client.month_pages = {"11-2026": {"total": 100, "failed": 30, "first_failed": 0},
                          "10-2026": {"total": 200, "failed": 0, "first_failed": 0}}
    (short,) = client.month_shortfalls(amfi_sync.TER_INCOMPLETE_FRACTION)
    assert short == {"month": "11-2026", "blocking": True,
                     "text": "11-2026 is missing 30 of 100 pages (the portal refused them or timed out)"}
    client.month_pages["11-2026"]["failed"] = 9
    assert client.month_shortfalls(amfi_sync.TER_INCOMPLETE_FRACTION)[0]["blocking"] is False


def test_a_week_old_full_scan_is_repeated(pg_db, monkeypatch):
    from app.db import queries as db

    db.init_db()
    stale = amfi_sync.time.time() - amfi_sync.NAV_SPLIT_FULL_SCAN_EVERY_SECONDS - 60
    db.set_sync_meta_value(amfi_sync.NAV_SPLIT_FULL_SCAN_META_KEY, str(stale))
    monkeypatch.setattr(db, "record_nav_split_events", lambda since=None: {"applied": 0, "review": 0})
    assert amfi_sync.record_splits()["scope"] == "full history"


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


def test_a_missed_day_downloads_before_it_takes_the_lock(monkeypatch):
    from app.sync.nav_history import DayFetchFailed

    downloaded = threading.Event()

    def fetch(client, day, **_):
        downloaded.set()
        raise DayFetchFailed(f"no report for {day}")  # nothing to write

    monkeypatch.setattr(amfi_sync, "fetch_day", fetch)
    release, holder = _hold_write_lock()
    results = []
    worker = threading.Thread(target=lambda: results.append(
        amfi_sync._fill_missing_days(lambda *_: None, datetime.date(2026, 1, 1), datetime.date(2026, 1, 3))))
    worker.start()
    try:
        assert downloaded.wait(3), "the day's download waited behind a lock only the merge needs"
    finally:
        release.set()
        worker.join(10)
        holder.join(10)
    assert results == [(0, ["2026-01-01", "2026-01-02"])]


# --- TER health record ------------------------------------------------------------------------


def test_a_ter_history_month_stays_out_of_the_ter_sync_health_record(monkeypatch):
    monkeypatch.setattr(amfi_sync, "_TER_SYNC_HISTORY", dict(amfi_sync._TER_SYNC_HISTORY))
    monkeypatch.setattr(amfi_sync, "_sync_official_ter_impl", lambda months=None, stats=None, progress=None, trigger=None: (False, "2019 month failed"))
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
        seen["claimed"] = jobs.current_sync_activity()["step_started_at"]
        step("Second step")
        seen["second"] = jobs.current_sync_activity()
        return {"ok": True}

    monkeypatch.setattr(amfi_sync.db, "set_sync_meta_value", lambda *a: None)
    jobs.run_sync_job("nav", "test", body)
    assert seen["claimed"] is not None
    assert seen["second"]["step"] == "Second step"
    assert seen["second"]["step_started_at"] >= seen["claimed"]
    assert jobs.current_sync_activity() is None


def test_a_ter_download_reports_progress_without_restarting_its_step(monkeypatch):
    """The page judges a stall by last_progress_at. Judged by the step's start, a TER
    download still fetching pages read as "no progress for 81 min" (2026-11-20)."""
    seen = {}

    def fake_ter(_trigger="manual", progress=None):
        seen["before"] = dict(jobs.SYNC_JOB_STATE)
        progress("Nov 2026: 52 of 148 pages fetched")
        seen["after"] = dict(jobs.SYNC_JOB_STATE)
        return True, "ok"

    monkeypatch.setattr(amfi_sync, "sync_official_ter", fake_ter)
    monkeypatch.setattr(amfi_sync.db, "set_sync_meta_value", lambda *a: None)
    jobs.run_sync_job("ter", "test", jobs._ter_body)

    before, after = seen["before"], seen["after"]
    assert after["step"] == jobs.TER_STEP and after["step_detail"] == "Nov 2026: 52 of 148 pages fetched"
    assert after["step_started_at"] == before["step_started_at"]
    assert after["last_progress_at"] >= before["last_progress_at"]
    assert jobs.SYNC_JOB_STATE["last_progress_at"] is None and jobs.SYNC_JOB_STATE["step_detail"] == ""


def test_the_record_keeps_how_long_each_step_took(monkeypatch):
    """Per-step timings lived only in log lines, which go with the container: the one way to
    see that TER took 17 of a full refresh's 19 minutes was to read the logs back."""
    now = [100.0]
    monkeypatch.setattr(amfi_sync.time, "time", lambda: now[0])
    stored = {}
    monkeypatch.setattr(amfi_sync.db, "set_sync_meta_value", lambda key, value: stored.__setitem__(key, value))

    def body(trigger, step):
        now[0] = 101.0
        step("Syncing today's NAVs")
        now[0] = 104.0
        step("Syncing official TER")
        now[0] = 120.0
        step("Syncing official TER", "Nov 2026: 2 of 3 pages fetched")  # progress, same step
        now[0] = 131.5
        step("Rebuilding the performance table")
        return {"ok": True}

    jobs.run_sync_job("full", "test", body)
    record = json.loads(stored[jobs.SYNC_JOB_META_PREFIX + "full"])
    assert record["steps"] == [
        {"step": "Syncing today's NAVs", "seconds": 3.0},
        {"step": "Syncing official TER", "seconds": 27.5},
        {"step": "Rebuilding the performance table", "seconds": 0.0},
    ]


def test_each_step_is_logged_as_it_starts(monkeypatch, caplog):
    """The run's log in Dagster is where a running job is watched: a line per step, with how
    long the one before took, and none for progress within a step."""
    import logging

    now = [100.0]
    monkeypatch.setattr(amfi_sync.time, "time", lambda: now[0])
    monkeypatch.setattr(amfi_sync.db, "set_sync_meta_value", lambda key, value: None)

    def body(trigger, step):
        step("Syncing today's NAVs")
        now[0] = 103.0
        step("Re-checking recent NAVs")
        step("Re-checking recent NAVs", "half way")
        now[0] = 190.0
        step("Rebuilding the performance table")
        return {"ok": True}

    with caplog.at_level(logging.INFO, logger="amfi_sync"):
        jobs.run_sync_job("full", "test", body)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Full refresh: ")]
    assert lines == [
        "Full refresh: Syncing today's NAVs",
        "Full refresh: Re-checking recent NAVs (Syncing today's NAVs took 3s)",
        "Full refresh: Rebuilding the performance table (Re-checking recent NAVs took 87s)",
    ]


def test_a_sync_that_changed_data_warms_the_pages_before_it_ends(monkeypatch):
    """The pages refetch once no job is running, so the warm-up has to finish first."""
    from app.db.connection import bump_data_version
    from app.services import warm

    seen = {}
    before = datetime.date(2026, 11, 20)
    monkeypatch.setattr(warm, "pending", lambda: True)
    monkeypatch.setattr(warm, "_market_date", lambda: before)  # read once, before the body runs
    monkeypatch.setattr(warm, "rewarm", lambda market_before: (
        seen.update(during=jobs.current_sync_activity(), before=market_before), 2)[1])
    monkeypatch.setattr(amfi_sync.db, "set_sync_meta_value", lambda *a: None)

    jobs.run_sync_job("nav", "test", lambda trigger, step: (bump_data_version(), {"ok": True})[1])
    assert seen["during"]["step"] == "Preparing the pages"
    assert seen["before"] == before

    seen.clear()
    jobs.run_sync_job("nav", "test", lambda trigger, step: {"ok": True})  # changed nothing
    assert seen == {}


def test_the_schedule_is_in_place_before_the_startup_work(monkeypatch):
    """The startup catch-up and TER fetch run in the daemon's own thread. Registered after
    them, a 23:30 slot that passed during a slow startup TER fetch went to the next day,
    and that night's NAV pass never ran (2026-11-20)."""
    import schedule

    class _Stop(BaseException):  # not an Exception: the daemon's loop catches those
        pass

    def fake_sleep(seconds):
        if seconds >= 30:  # the loop's tick: the startup is over
            raise _Stop

    jobs_seen = {}
    monkeypatch.setattr(amfi_sync.time, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "catch_up", lambda trigger: jobs_seen.__setitem__("catch_up", len(schedule.get_jobs())))
    monkeypatch.setattr(jobs, "_load_last_jobs", lambda strict=False: {})
    monkeypatch.setattr(jobs, "run_sync_job",
                        lambda kind, trigger, body: jobs_seen.__setitem__(f"{kind}:{trigger}", len(schedule.get_jobs())))
    schedule.clear()
    try:
        with pytest.raises(_Stop):
            scheduler.run_scheduled_sync_daemon()
    finally:
        schedule.clear()
    assert jobs_seen == {"catch_up": 4, "ter:startup": 4}


def test_a_scheduled_job_that_fails_keeps_its_next_slot_and_does_not_block_the_others(monkeypatch):
    """The schedule library reschedules a job only after its function returns. The hourly
    catch-up raising (sync_meta unreadable while Postgres was down) stayed due and ran again
    on every 30 s tick, and its exception skipped the other jobs due on that tick."""
    import schedule

    runs = []

    def failing_catch_up(trigger):
        runs.append(trigger)
        raise RuntimeError("sync_meta unreadable")

    monkeypatch.setattr(scheduler, "catch_up", failing_catch_up)
    monkeypatch.setattr(jobs, "run_full_refresh", lambda trigger, *a: runs.append(trigger))
    monkeypatch.setattr(jobs, "run_sync_job", lambda kind, trigger, body: runs.append(trigger))
    schedule.clear()
    try:
        scheduler._register_scheduled_jobs(schedule)
        for job in schedule.get_jobs():
            job.next_run = datetime.datetime.now() - datetime.timedelta(seconds=1)   # all due now
        schedule.run_pending()
        assert sorted(runs) == ["heartbeat", "scheduled_00:05", "scheduled_10:30", "scheduled_23:30"]

        schedule.run_pending()                                  # the next tick
        assert runs.count("heartbeat") == 1, "the failed job is not due again straight away"
        assert all(job.next_run > datetime.datetime.now() for job in schedule.get_jobs())
    finally:
        schedule.clear()
