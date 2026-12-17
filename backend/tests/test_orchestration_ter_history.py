"""TER history in Dagster (app/orchestration/ter_history.py): one month per partition, one
month per run on a pool of one, a month that fails or arrives short shows red, and the
schedule asks for the month that has just settled. Run in the Dagster image; skipped elsewhere."""

import datetime

import pytest

dagster = pytest.importorskip("dagster")

from dagster import build_schedule_context, instance_for_test, materialize  # noqa: E402

from app import amfi_sync  # noqa: E402
from app.orchestration import pools  # noqa: E402
from app.orchestration import ter_history as oth  # noqa: E402

D = datetime.date


def _ter(monkeypatch, answer):
    """sync_official_ter as `answer(months, stats) -> (ok, message)`; records what was asked."""
    asked = []

    def sync(_trigger="manual", months=None, stats=None, progress=None):
        asked.append((_trigger, months))
        return answer(months, stats if stats is not None else {})

    monkeypatch.setattr(amfi_sync, "sync_official_ter", sync)
    return asked


def test_the_asset_is_monthly_from_june_2018_and_waits_on_the_ter_pool():
    a = oth.ter_history
    assert a.op.pool == oth.TER_POOL == "amfi_ter"
    keys = oth.TER_HISTORY_MONTHS.get_partition_keys(current_time=datetime.datetime(2026, 11, 23))
    assert keys[0] == "2018-06-01" and keys[-1] == "2026-10-01" and len(keys) == 101
    assert a.backfill_policy is None, "one month per run: a failure costs only that month"


def test_the_ter_pool_starts_at_one_and_a_stored_limit_is_left_alone():
    with instance_for_test(overrides={"concurrency": {"pools": {"default_limit": 5, "granularity": "run"}}}) as instance:
        made = pools.ensure_pools(instance)
        storage = instance.event_log_storage
        assert set(made) == {"amfi_history", "amfi_ter"}
        assert storage.get_concurrency_info("amfi_ter").slot_count == 1
        assert storage.get_concurrency_info("amfi_history").slot_count == 5
        storage.set_concurrency_slots("amfi_ter", 2)  # changed in the UI
        assert pools.ensure_pools(instance) == []
        assert storage.get_concurrency_info("amfi_ter").slot_count == 2


def test_a_month_is_fetched_as_history_in_the_portals_spelling(monkeypatch):
    asked = _ter(monkeypatch, lambda months, stats: (stats.update(rows_written=1200, pages_total=30, pages_failed=0),
                                                     (True, "1,200 rows"))[1])
    with instance_for_test() as instance:
        result = materialize([oth.ter_history], partition_key="2019-03-01", instance=instance)
    assert result.success
    assert asked == [(amfi_sync.TER_BACKFILL_TRIGGER, ["03-2019"])]
    meta = result.asset_materializations_for_node("ter_history")[0].metadata
    assert meta["rows_written"].value == 1200 and meta["month"].value == "03-2019"


def test_a_month_the_portal_refused_fails(monkeypatch):
    _ter(monkeypatch, lambda months, stats: (False, "portal answered 503"))
    with instance_for_test() as instance:
        result = materialize([oth.ter_history], partition_key="2019-03-01", instance=instance, raise_on_error=False)
    assert not result.success


def test_a_month_with_pages_missing_fails_so_it_is_fetched_again(monkeypatch):
    _ter(monkeypatch, lambda months, stats: (stats.update(pages_total=30, pages_failed=2, rows_written=1100),
                                             (True, "1,100 rows"))[1])
    with instance_for_test() as instance:
        result = materialize([oth.ter_history], partition_key="2019-03-01", instance=instance, raise_on_error=False)
    assert not result.success


def test_the_schedule_asks_for_the_month_that_has_just_settled(monkeypatch):
    monkeypatch.setattr(oth, "_today", lambda: D(2026, 11, 4))
    with instance_for_test(overrides={"concurrency": {"pools": {"default_limit": 5, "granularity": "run"}}}) as instance:
        request = oth.ter_history_settled(build_schedule_context(instance=instance))
        assert instance.event_log_storage.get_concurrency_info("amfi_ter").slot_count == 1, "pool not set first"
    assert (request.partition_key, request.run_key) == ("2026-10-01", "ter-history-2026-10-01")


def test_the_month_job_carries_the_ter_writes_tag():
    assert oth.ter_history_month.tags == {"myfinonce/writes": "ter"}


def test_the_module_exports_only_what_runs():
    assert [j.name for j in oth.TER_HISTORY_JOBS] == ["ter_history_month"]
    assert [s.name for s in oth.TER_HISTORY_SCHEDULES] == ["ter_history_settled"]
    assert [a.key.to_user_string() for a in oth.TER_HISTORY_ASSETS] == ["ter_history"]
