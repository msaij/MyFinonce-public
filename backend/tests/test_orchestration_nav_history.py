"""NAV history in Dagster (app/orchestration/nav_history.py): the daily asset stores each day
on its own, a run of several days fails naming the days that did not arrive, the schedule
asks for the settled day, the finalize sensor waits for a quiet spell, and the one-off import
carries over what earlier backfills stored. Run in the Dagster image; skipped elsewhere."""

import datetime

import pytest

dagster = pytest.importorskip("dagster")

from dagster import (  # noqa: E402
    AssetMaterialization,
    build_schedule_context,
    build_sensor_context,
    instance_for_test,
    materialize,
)
from dagster._core.storage.tags import ASSET_PARTITION_RANGE_END_TAG, ASSET_PARTITION_RANGE_START_TAG  # noqa: E402

from app.amfi_client import EMPTY_HISTORY_REPORT, AmfiClient  # noqa: E402
from app.db import connection  # noqa: E402
from app.orchestration import nav_history as onh  # noqa: E402
from app.sync import nav_history as nh  # noqa: E402

D = datetime.date
HEAD = "Scheme Code;NAV Name;Plan;Option;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Date\n"


def _report(rows):
    return HEAD + "".join(f"{code};Fund {code};Direct Plan;Growth;INF{code};-;{nav};{d:%d-%b-%Y}\n" for code, nav, d in rows)


def _serve(monkeypatch, answer_for_day):
    """AMFI as a function of the day asked for; no sleeping between retries."""
    asked = []

    def download(self, day, deadline_seconds=None):
        asked.append(day)
        return answer_for_day(day)

    monkeypatch.setattr(AmfiClient, "download_history_day", download)
    monkeypatch.setattr(nh.time, "sleep", lambda s: None)
    return asked


def _nav_rows():
    con = connection.get_connection()
    try:
        return con.execute("SELECT scheme_code, nav_date, nav FROM nav_history ORDER BY 1, 2").fetchall()
    finally:
        con.close()


def _range(start, end):
    return {ASSET_PARTITION_RANGE_START_TAG: start, ASSET_PARTITION_RANGE_END_TAG: end}


def test_the_asset_is_daily_batched_and_waits_on_the_amfi_pool():
    a = onh.nav_history
    assert a.op.pool == onh.AMFI_POOL
    assert a.op.retry_policy.max_retries == 1 and a.op.retry_policy.delay == 60
    assert a.backfill_policy.max_partitions_per_run == onh.DAYS_PER_RUN == 15
    keys = onh.NAV_HISTORY_DAYS.get_partition_keys()
    assert keys[0] == "2006-04-01"


def test_a_day_is_stored_and_a_second_fetch_changes_nothing(pg_db, monkeypatch):
    day = D(2018, 1, 2)
    asked = _serve(monkeypatch, lambda d: _report([(111111, 10.5, d), (222222, 20.5, d)]))
    with instance_for_test() as instance:
        first = materialize([onh.nav_history], partition_key=day.isoformat(), instance=instance)
        again = materialize([onh.nav_history], partition_key=day.isoformat(), instance=instance)
    assert asked[0] == day, "not one request for the day"
    meta = first.asset_materializations_for_node("nav_history")[0].metadata
    assert (meta["nav_rows"].value, meta["nav_changed"].value, meta["days"].value) == (2, 2, 1)
    assert again.asset_materializations_for_node("nav_history")[0].metadata["nav_changed"].value == 0
    assert _nav_rows() == [(111111, day, 10.5), (222222, day, 20.5)]


def test_a_run_of_days_stores_every_day_that_arrived_and_names_the_ones_that_did_not(pg_db, monkeypatch):
    bad = D(2018, 1, 3)
    _serve(monkeypatch, lambda d: None if d == bad else _report([(111111, 10.0 + d.day, d)]))
    with instance_for_test() as instance:
        result = materialize([onh.nav_history], instance=instance, raise_on_error=False,
                             tags=_range("2018-01-01", "2018-01-05"))
    assert not result.success
    failure = result.get_step_failure_events()[0].event_specific_data.error.to_string()
    assert "1 of 5 days did not arrive" in failure and "2018-01-03" in failure
    assert [d for _, d, _ in _nav_rows()] == [D(2018, 1, 1), D(2018, 1, 2), D(2018, 1, 4), D(2018, 1, 5)]


def test_a_day_with_no_data_is_done_and_counted(pg_db, monkeypatch):
    _serve(monkeypatch, lambda d: EMPTY_HISTORY_REPORT)
    with instance_for_test() as instance:
        result = materialize([onh.nav_history], partition_key="2006-04-01", instance=instance)
    meta = result.asset_materializations_for_node("nav_history")[0].metadata
    assert (meta["no_data_days"].value, meta["no_data_weekdays"].value, meta["nav_rows"].value) == (1, 0, 0)


def test_rows_dated_outside_the_day_are_not_stored(pg_db, monkeypatch):
    day = D(2018, 1, 2)
    _serve(monkeypatch, lambda d: _report([(111111, 10.5, d), (111111, 99.0, D(2018, 2, 1))]))
    with instance_for_test() as instance:
        meta = materialize([onh.nav_history], partition_key=day.isoformat(), instance=instance) \
            .asset_materializations_for_node("nav_history")[0].metadata
    assert meta["outside_range_dropped"].value == 1
    assert _nav_rows() == [(111111, day, 10.5)]


def test_the_schedule_asks_for_the_day_that_settled(pg_db, monkeypatch):
    monkeypatch.setattr(onh, "_today", lambda: D(2026, 11, 23))
    with instance_for_test(overrides={"concurrency": {"pools": {"default_limit": 2, "granularity": "run"}}}) as instance:
        request = onh.nav_history_recent(build_schedule_context(instance=instance))
        assert instance.event_log_storage.get_concurrency_info("amfi_history").slot_count == 2, "pool not set first"
    assert (request.partition_key, request.run_key) == ("2026-11-20", "nav-history-2026-11-20")


OLD = D(2018, 1, 2)
TODAY = D(2026, 12, 6)


@pytest.mark.parametrize(
    "new, busy, since_change, expect",
    [
        ([], None, 3600, "No NAV history"),
        ([(5, 0.0, False, OLD)], None, 3600, "No NAV history"),          # carried over, or nothing new
        ([(5, 0.0, True, OLD)], "a backfill is still running", 3600, "Waiting: a backfill"),
        ([(5, 0.0, True, OLD)], None, 60, "Waiting for"),                  # not quiet long enough
        ([(5, 0.0, True, OLD)], None, 3600, None),                         # run it
    ],
)
def test_finalize_waits_for_a_change_an_idle_backfill_and_a_quiet_spell(new, busy, since_change, expect):
    state, wait, since = onh.decide_finalize(onh.FinalizeState(), new, busy, now=since_change, quiet_seconds=900,
                                             today=TODAY)
    if expect is None:
        assert wait is None and state.pending is False and state.after == 5 and since == OLD
    else:
        assert expect in wait and since is None
        assert state.after == (5 if new else 0)


def test_a_change_seen_while_busy_is_remembered_until_it_can_run():
    state, wait, _ = onh.decide_finalize(onh.FinalizeState(), [(5, 0.0, True, OLD)], "runs going", now=10_000,
                                         quiet_seconds=900, today=TODAY)
    assert wait and state.pending
    state = onh.FinalizeState.from_cursor(state.to_cursor())  # across a sensor tick
    state, wait, since = onh.decide_finalize(state, [], None, now=10_000, quiet_seconds=900, today=TODAY)
    assert wait is None and since == OLD


@pytest.mark.parametrize("changed_days, since, runs", [
    # The 06:00 settled day: its 8 NAV-0 rows started a 5-7 minute all-history repair on
    # every weekday. The nightly refresh repairs the last 30 days anyway.
    ([D(2026, 12, 3)], None, False),
    ([D(2026, 12, 3), D(2026, 11, 20)], None, False),
    # A backfill of older history: repaired from its oldest day on, not across all of it.
    ([D(2026, 12, 3), D(2015, 6, 1), D(2019, 1, 1)], D(2015, 6, 1), True),
    ([D(2026, 10, 1)], D(2026, 10, 1), True),
    # A change naming no day: all history, as before.
    ([None], None, True),
])
def test_finalize_runs_from_the_oldest_changed_day_unless_the_night_covers_it(changed_days, since, runs):
    new = [(i + 1, 0.0, True, day) for i, day in enumerate(changed_days)]
    state, wait, got = onh.decide_finalize(onh.FinalizeState(), new, None, now=3600, quiet_seconds=900, today=TODAY)
    assert (wait is None) is runs and got == since
    assert not state.pending and state.oldest == ""   # either way, those changes are dealt with


def test_the_finalize_sensor_requests_one_run_after_a_change(monkeypatch):
    monkeypatch.setattr(onh, "FINALIZE_QUIET_SECONDS", 0)
    with instance_for_test() as instance:
        instance.report_runless_asset_event(AssetMaterialization(
            asset_key=onh.NAV_HISTORY_KEY, partition="2018-01-02", metadata={"nav_changed": 3}))
        first = onh.nav_history_finalize_sensor(build_sensor_context(instance=instance))
        assert [r.run_key for r in first.run_requests] and first.cursor
        assert first.run_requests[0].run_config == {
            "ops": {"repair_splits_and_rebuild_summary": {"config": {"since": "2018-01-02"}}}}
        second = onh.nav_history_finalize_sensor(build_sensor_context(instance=instance, cursor=first.cursor))
        assert not second.run_requests


def test_the_finalize_sensor_leaves_the_settled_day_to_the_night(monkeypatch):
    monkeypatch.setattr(onh, "FINALIZE_QUIET_SECONDS", 0)
    recent = (onh._today() - datetime.timedelta(days=3)).isoformat()
    with instance_for_test() as instance:
        instance.report_runless_asset_event(AssetMaterialization(
            asset_key=onh.NAV_HISTORY_KEY, partition=recent, metadata={"nav_changed": 8}))
        result = onh.nav_history_finalize_sensor(build_sensor_context(instance=instance))
    assert not result.run_requests and "nightly full refresh" in result.skip_reason.skip_message


@pytest.mark.parametrize("since, splits_call, index_since", [
    ("2015-06-01", (D(2015, 6, 1), False), D(2015, 6, 1)),
    ("", (None, True), None),                                   # launched from the UI: all history
])
def test_the_finalize_job_repairs_from_the_day_it_is_given(pg_db, monkeypatch, since, splits_call, index_since):
    from app import amfi_sync
    from app.db import queries as db

    calls = {}
    monkeypatch.setattr(amfi_sync, "record_splits", lambda since=None, full=False: calls.update(splits=(since, full))
                        or {"ok": True, "applied": 0, "review": 0, "scope": "x"})
    monkeypatch.setattr(amfi_sync, "refresh_asset_class_index", lambda since=None: calls.update(index=since) or {"ok": True})
    monkeypatch.setattr(db, "refresh_summary_table", lambda: calls.update(summary=True))
    with instance_for_test() as instance:
        assert onh.nav_history_finalize.execute_in_process(instance=instance, run_config={
            "ops": {"repair_splits_and_rebuild_summary": {"config": {"since": since}}}}).success
    assert calls == {"splits": splits_call, "index": index_since, "summary": True}


def test_the_module_exports_only_what_runs():
    assert [j.name for j in onh.NAV_HISTORY_JOBS] == ["nav_history_day", "nav_history_finalize"]
    assert [s.name for s in onh.NAV_HISTORY_SCHEDULES] == ["nav_history_recent"]
    assert [s.name for s in onh.NAV_HISTORY_SENSORS] == ["nav_history_finalize_sensor"]
    assert [a.key.to_user_string() for a in onh.NAV_HISTORY_ASSETS] == ["nav_history"]
