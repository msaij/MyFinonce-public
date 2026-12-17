"""The scheduled sync jobs in Dagster (app/orchestration/sync_jobs.py): the schedules and the
catch-up sensor act only while Dagster owns the schedule, decide as the API's scheduler does,
and the jobs run through the same tracker. Run in the Dagster image; skipped elsewhere."""

import datetime
import json

import psycopg
import pytest

dagster = pytest.importorskip("dagster")

from dagster import RunRequest, SkipReason, build_schedule_context, build_sensor_context, instance_for_test  # noqa: E402

from app.orchestration import sync_jobs as sj  # noqa: E402
from app.sync import jobs, ownership, staleness  # noqa: E402

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
NOW_IST = datetime.datetime(2026, 11, 23, 9, 0, tzinfo=IST)
SLOT = datetime.datetime(2026, 11, 23, 0, 5, tzinfo=IST).timestamp()


def _op_config(request: RunRequest):
    (op_name, cfg), = request.run_config["ops"].items()
    return op_name, cfg["config"]


@pytest.fixture(autouse=True)
def _network_up(monkeypatch):
    """No test waits on, or asks, the real DNS."""
    monkeypatch.setattr(sj, "_network_ready", lambda *a, **k: True)


@pytest.mark.parametrize("sched, op_name, trigger", [
    (sj.nightly_full_refresh, "full_refresh_op", "scheduled_00:05"),
    (sj.evening_nav_sync, "nav_sync_op", "scheduled_23:30"),
    (sj.morning_nav_sync, "nav_sync_op", "scheduled_10:30"),
])
def test_the_schedules_run_only_while_dagster_owns_the_schedule(pg_db, sched, op_name, trigger):
    with instance_for_test() as instance:
        assert isinstance(sched(build_schedule_context(instance=instance)), SkipReason)
        ownership.set_schedule_owner("dagster")
        request = sched(build_schedule_context(instance=instance))
    assert _op_config(request) == (op_name, {"trigger": trigger, "variant": "standard"})


def test_the_schedule_times_are_the_apis(pg_db):
    assert sj.nightly_full_refresh.cron_schedule == "5 0 * * *"
    assert sj.evening_nav_sync.cron_schedule == "30 23 * * *"
    assert sj.morning_nav_sync.cron_schedule == "30 10 * * *"
    assert sj.morning_nav_sync.execution_timezone == "Asia/Kolkata"
    assert sj.nightly_full_refresh.execution_timezone == sj.evening_nav_sync.execution_timezone == "Asia/Kolkata"


@pytest.mark.parametrize("stale, current_max, last, expect", [
    # The nightly refresh was missed: the whole chain, filling missed days first.
    (False, datetime.date(2026, 11, 21), {"full": {"ok": True, "finished_at": SLOT - 86400}}, ("full_refresh", "catchup")),
    # The refresh is current but NAVs are behind: the catch-up.
    (True, datetime.date(2026, 11, 21), {"full": {"ok": True, "finished_at": SLOT + 600},
                                         "ter": {"ok": True, "finished_at": SLOT + 900}}, ("catch_up", "standard")),
    # All current, but the night's TER fetch failed hours ago: TER again.
    (False, datetime.date(2026, 11, 21), {"full": {"ok": True, "finished_at": SLOT + 600},
                                          "ter": {"ok": False, "finished_at": SLOT + 900}}, ("ter_sync", "standard")),
    # Nothing behind.
    (False, datetime.date(2026, 11, 21), {"full": {"ok": True, "finished_at": SLOT + 600},
                                          "ter": {"ok": True, "finished_at": SLOT + 900}}, None),
    # A fresh database: NAVs first, never the full chain.
    (True, None, {}, ("catch_up", "standard")),
])
def test_the_catch_up_decides_as_the_apis_scheduler_does(stale, current_max, last, expect):
    request = sj.decide_catch_up(stale, current_max, last, NOW_IST.timestamp(), NOW_IST)
    if expect is None:
        assert request is None
    else:
        assert request.job_name == expect[0]
        assert _op_config(request)[1] == {"trigger": "heartbeat", "variant": expect[1]}


THU = datetime.date(2026, 12, 3)
THU_2310 = datetime.datetime(2026, 12, 3, 23, 10, tzinfo=IST)
THU_SLOT = datetime.datetime(2026, 12, 3, 0, 5, tzinfo=IST).timestamp()
CURRENT = {"full": {"ok": True, "finished_at": THU_SLOT + 600}, "ter": {"ok": True, "finished_at": THU_SLOT + 900}}


@pytest.mark.parametrize("now, current_max, expect", [
    (THU_2310, datetime.date(2026, 12, 2), None),                             # only tonight's: the 23:30 pass's
    (THU_2310, datetime.date(2026, 12, 1), "catch_up"),                       # a day further back is missing
    (datetime.datetime(2026, 12, 3, 23, 55, tzinfo=IST), datetime.date(2026, 12, 2), "catch_up"),  # the pass is late
])
def test_the_catch_up_leaves_tonights_navs_to_the_evening_pass(now, current_max, expect):
    """3 Dec 2026, 23:03: the hourly look fell before 23:30 and fetched 8,314 NAVs, leaving the
    23:30 pass 8. Which of the two did the work depended on when the daemon had started."""
    request = sj.decide_catch_up(True, current_max, CURRENT, now.timestamp(), now, THU)
    assert (request.job_name if request else None) == expect


# --- An automatic run asks again, as it starts, whether its work is still to do ---------------

WAKE = datetime.datetime(2026, 12, 6, 2, 42, tzinfo=IST)            # 12-06: the machine woke at 02:32
NIGHT_SLOT = datetime.datetime(2026, 12, 6, 0, 5, tzinfo=IST).timestamp()
EVENING_SLOT = datetime.datetime(2026, 12, 5, 23, 30, tzinfo=IST).timestamp()


def _ran(kind, ok, started, trigger="heartbeat"):
    return {kind: {"kind": kind, "ok": ok, "trigger": trigger, "started_at": started, "finished_at": started + 500}}


@pytest.mark.parametrize("kind, trigger, last, now, stale, skipped", [
    # The wake's catch-up refresh has run: the late 00:05 tick has nothing left to do.
    ("full", "scheduled_00:05", _ran("full", True, NIGHT_SLOT + 9000), WAKE, None, True),
    # ...and the other order: the late tick ran first, the sensor's refresh behind it.
    ("full", "heartbeat", _ran("full", True, NIGHT_SLOT + 9000, "scheduled_00:05"), WAKE, None, True),
    # Only yesterday's: due.
    ("full", "scheduled_00:05", _ran("full", True, NIGHT_SLOT - 3600), WAKE, None, False),
    # The one before it failed (AMFI unreachable just after the wake): this one is the retry.
    ("full", "scheduled_00:05", _ran("full", False, NIGHT_SLOT + 9000), WAKE, None, False),
    # The 23:30 pass, fired at 02:42: the wake's full refresh has read AMFI's file since.
    ("nav", "scheduled_23:30", _ran("full", True, NIGHT_SLOT + 9000), WAKE, None, True),
    ("nav", "scheduled_23:30", _ran("catchup", True, EVENING_SLOT + 60), WAKE, None, True),
    ("nav", "scheduled_23:30", _ran("nav", True, EVENING_SLOT - 3600), WAKE, None, False),
    # The 10:30 pass still runs after a night's refresh: late AMCs publish by morning.
    ("nav", "scheduled_10:30", _ran("full", True, NIGHT_SLOT + 9000),
     datetime.datetime(2026, 12, 6, 10, 48, tzinfo=IST), None, False),
    ("catchup", "heartbeat", {}, WAKE, False, True),
    ("catchup", "heartbeat", {}, WAKE, True, False),
    ("catchup", "heartbeat", {}, WAKE, None, False),          # could not tell: runs
    # TER fetched within six hours before the slot is the night's.
    ("ter", "heartbeat", {**_ran("full", True, NIGHT_SLOT + 60), **_ran("ter", True, NIGHT_SLOT - 1800)}, WAKE, None, True),
    ("ter", "heartbeat", {**_ran("full", True, NIGHT_SLOT + 60), **_ran("ter", False, NIGHT_SLOT - 20000)}, WAKE, None, False),
])
def test_an_automatic_run_is_skipped_once_its_work_is_done(kind, trigger, last, now, stale, skipped):
    reason = sj.decide_still_needed(kind, trigger, last, now.timestamp(), now, stale)
    assert bool(reason) is skipped, reason


@pytest.mark.parametrize("kind", ["full", "nav", "catchup", "ter"])
def test_a_run_started_by_hand_is_never_skipped(kind):
    done = {**_ran("full", True, WAKE.timestamp()), **_ran("nav", True, WAKE.timestamp()),
            **_ran("ter", True, WAKE.timestamp())}
    assert sj.decide_still_needed(kind, "manual", done, WAKE.timestamp(), WAKE, False) is None


def _count_full_refreshes(monkeypatch, outcome=None):
    ran = []
    outcome = outcome or (lambda: {"ok": True})

    def body(trigger, step):
        ran.append(trigger)
        return outcome()

    monkeypatch.setattr(jobs, "_full_body", body)
    monkeypatch.setattr(jobs, "_catchup_full_body", body)
    monkeypatch.setattr(jobs, "_then_ter", lambda trigger: None)
    return ran


@pytest.mark.parametrize("first, second", [
    (("heartbeat", "catchup"), ("scheduled_00:05", "standard")),   # as seen: the sensor's first
    (("scheduled_00:05", "standard"), ("heartbeat", "catchup")),   # the other order
])
def test_two_refreshes_queued_on_a_wake_run_once(pg_db, monkeypatch, first, second):
    ran = _count_full_refreshes(monkeypatch)
    with instance_for_test() as instance:
        for trigger, variant in (first, second):
            result = sj.full_refresh.execute_in_process(
                instance=instance, run_config=sj._config("full_refresh_op", trigger, variant))
            assert result.success
    assert ran == [first[0]]
    assert jobs.get_sync_job_status()["last"]["full"]["trigger"] == first[0]


def test_a_failed_refresh_is_followed_by_the_one_queued_behind_it(pg_db, monkeypatch):
    outcomes = iter([{"ok": False, "message": "AMFI unreachable"}, {"ok": True}])
    ran = _count_full_refreshes(monkeypatch, lambda: next(outcomes))
    with instance_for_test() as instance:
        failed = sj.full_refresh.execute_in_process(
            instance=instance, run_config=sj._config("full_refresh_op", "heartbeat", "catchup"), raise_on_error=False)
        assert not failed.success
        assert sj.full_refresh.execute_in_process(
            instance=instance, run_config=sj._config("full_refresh_op", "scheduled_00:05")).success
    assert ran == ["heartbeat", "scheduled_00:05"]


def test_an_automatic_run_waits_out_no_network_without_recording_a_failure(pg_db, monkeypatch):
    monkeypatch.setattr(sj, "_network_ready", lambda *a, **k: False)
    monkeypatch.setattr(jobs, "_nav_body", lambda trigger, step: pytest.fail("AMFI is unreachable"))
    with instance_for_test() as instance:
        assert sj.nav_sync.execute_in_process(
            instance=instance, run_config=sj._config("nav_sync_op", "scheduled_10:30")).success
    # Nothing recorded, so the sensor's next look still finds the work due.
    assert jobs.get_sync_job_status()["last"]["nav"] is None


def test_the_sensor_sees_navs_another_process_stored(pg_db, monkeypatch):
    """The sensor runs in the long-lived code server. It read the newest NAV date from a cache
    nothing there invalidated, and ran catch-ups for NAVs already stored (2026-12-03 00:04)."""
    from app.db import connection
    from app.db import queries as db

    expected = datetime.date(2020, 1, 2)
    monkeypatch.setattr(staleness, "get_latest_expected_trading_date", lambda: expected)
    con = connection.get_connection()
    try:
        con.execute("INSERT INTO schemes (scheme_code, scheme_name) VALUES (111, 'Fund')")
        con.execute("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (111, '2020-01-01', 10.0)")
    finally:
        con.close()
    now = datetime.datetime.now().timestamp()
    for kind in ("full", "ter"):
        db.set_sync_meta_value(jobs.SYNC_JOB_META_PREFIX + kind,
                               json.dumps({"kind": kind, "ok": True, "started_at": now, "finished_at": now}))
    ownership.set_schedule_owner("dagster")
    connection.check_for_outside_data_change()   # an earlier tick has looked
    assert db.get_database_stats()["max_date"] is not None   # ...and cached the newest date

    con = connection.get_connection()                # another process stores the day, and says so
    try:
        con.execute("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (111, '2020-01-02', 10.1)")
    finally:
        con.close()
    connection._bump_stored_version()

    with instance_for_test() as instance:
        result = sj.sync_catch_up(build_sensor_context(instance=instance))
    assert isinstance(result, SkipReason) and "Nothing has fallen behind" in result.skip_message


def test_the_catch_up_sensor_waits_for_the_owner_and_for_a_running_job(pg_db, monkeypatch):
    monkeypatch.setattr(staleness, "is_database_stale", lambda: (True, datetime.date(2026, 11, 21), datetime.date(2026, 11, 22)))
    with instance_for_test() as instance:
        assert "API's scheduler" in sj.sync_catch_up(build_sensor_context(instance=instance)).skip_message
        ownership.set_schedule_owner("dagster")
        with psycopg.connect(pg_db, autocommit=True) as other:  # a job running in another process
            other.execute("SELECT pg_advisory_lock(%s)", (jobs.SYNC_JOB_LOCK_KEY,))
            jobs._publish({"is_running": True, "kind": "nav", "trigger": "manual", "step": "x", "started_at": 1,
                           "step_started_at": 1, "step_detail": "", "last_progress_at": 1})
            assert "running" in sj.sync_catch_up(build_sensor_context(instance=instance)).skip_message
        request = sj.sync_catch_up(build_sensor_context(instance=instance))
    # No full refresh has ever run in this database: the whole chain, as the API's catch_up() does.
    assert isinstance(request, RunRequest) and request.job_name == "full_refresh"
    assert _op_config(request)[1] == {"trigger": "heartbeat", "variant": "catchup"}


def test_a_job_runs_through_the_tracker_and_a_failure_turns_the_run_red(pg_db, monkeypatch):
    monkeypatch.setattr(jobs, "_nav_body", lambda trigger, step: {"ok": True, "message": f"NAVs in ({trigger})"})
    with instance_for_test() as instance:
        ok = sj.nav_sync.execute_in_process(instance=instance, run_config=sj._config("nav_sync_op", "scheduled_23:30"))
        assert ok.success
        record = jobs.get_sync_job_status()["last"]["nav"]
        assert (record["ok"], record["trigger"], record["message"]) == (True, "scheduled_23:30", "NAVs in (scheduled_23:30)")

        monkeypatch.setattr(jobs, "_nav_body", lambda trigger, step: {"ok": False, "message": "AMFI down"})
        failed = sj.nav_sync.execute_in_process(instance=instance, raise_on_error=False)
        assert not failed.success
        assert "AMFI down" in failed.get_step_failure_events()[0].event_specific_data.error.to_string()


def test_a_job_turned_away_by_the_claim_is_a_quiet_success(pg_db, monkeypatch):
    ran = []
    monkeypatch.setattr(jobs, "_ter_body", lambda trigger, step: ran.append(1) or {"ok": True})
    with psycopg.connect(pg_db, autocommit=True) as other, instance_for_test() as instance:
        other.execute("SELECT pg_advisory_lock(%s)", (jobs.SYNC_JOB_LOCK_KEY,))
        assert sj.ter_sync.execute_in_process(instance=instance).success
    assert ran == []


def test_the_rebuild_is_refused_while_a_sync_runs(pg_db):
    with psycopg.connect(pg_db, autocommit=True) as other, instance_for_test() as instance:
        other.execute("SELECT pg_advisory_lock(%s)", (jobs.SYNC_JOB_LOCK_KEY,))
        jobs._publish({"is_running": True, "kind": "full", "trigger": "scheduled_00:05", "step": "x", "started_at": 1,
                       "step_started_at": 1, "step_detail": "", "last_progress_at": 1})
        refused = sj.rebuild_performance_table.execute_in_process(instance=instance, raise_on_error=False)
        assert not refused.success
        assert "rebuilds the table itself" in refused.get_step_failure_events()[0].event_specific_data.error.to_string()
    with instance_for_test() as instance:
        assert sj.rebuild_performance_table.execute_in_process(instance=instance).success


def test_dagster_defines_exactly_what_runs():
    """The whole list, so a job added or left behind shows here: Dagster holds only work the
    app depends on (no demos, no finished one-offs)."""
    from app.orchestration import definitions

    repo = definitions.defs.get_repository_def()
    assert sorted(j.name for j in repo.get_all_jobs() if not j.name.startswith("__")) == sorted([
        "nav_history_day", "nav_history_finalize",                    # NAV history
        "ter_history_month",                                          # TER history
        "full_refresh", "nav_sync", "ter_sync", "catch_up",           # the scheduled syncs
        "rebuild_performance_table",                                  # by hand, like the page's button
    ])
    assert sorted(s.name for s in repo.schedule_defs) == [
        "evening_nav_sync", "morning_nav_sync", "nav_history_recent", "nightly_full_refresh", "ter_history_settled"]
    assert sorted(s.name for s in repo.sensor_defs) == ["nav_history_finalize_sensor", "sync_catch_up"]
    assert sorted(k.to_user_string() for k in repo.asset_graph.get_all_asset_keys()) == ["nav_history", "ter_history"]


def test_the_data_audit_has_no_job_of_its_own():
    """Every full refresh and TER sync runs it, and the page's button runs it in the API."""
    assert not hasattr(sj, "data_audit")
