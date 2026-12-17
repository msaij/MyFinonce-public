"""Tests for app/core/cache.py: pure, no database."""

import random
import threading
import time

import pandas as pd

from app.core import cache


def test_a_result_is_served_from_the_cache():
    calls = []

    @cache.cached(ttl=60)
    def f(x):
        calls.append(x)
        return pd.DataFrame({"x": [x]})

    assert f(1).equals(f(1))
    assert calls == [1]


def test_an_empty_frame_is_recomputed_not_cached():
    """Several queries turn a database error into an empty frame; cached, one timeout
    blanked a panel for the whole TTL after Postgres recovered."""
    calls = []

    @cache.cached(ttl=60)
    def frame():
        calls.append(1)
        return pd.DataFrame()

    @cache.cached(ttl=60)
    def series():
        calls.append(2)
        return pd.Series(dtype=float)

    frame(), frame(), series(), series()
    assert calls == [1, 1, 2, 2]


def test_a_result_computed_across_a_clear_is_not_stored():
    """A sync that lands mid-compute must not leave the pre-sync answer cached for 600 s."""
    calls = []

    @cache.cached(ttl=60)
    def f():
        calls.append(1)
        if len(calls) == 1:
            cache.clear_all_caches()  # a sync finishing while this computes
        return {"n": len(calls)}

    assert f() == {"n": 1}
    assert f() == {"n": 2}, "the first result was computed before the clear, so it was not kept"
    assert f() == {"n": 2}
    assert calls == [1, 1]


def test_cache_clear_empties_one_cache():
    calls = []

    @cache.cached(ttl=60)
    def f():
        calls.append(1)
        return "v"

    f()
    f.cache_clear()
    f()
    assert calls == [1, 1]


def test_many_threads_on_a_small_cache_raise_nothing():
    """TTLCache is not thread-safe; unlocked, concurrent evictions raised KeyError."""

    @cache.cached(ttl=60, maxsize=4)
    def f(x):
        return x * 2

    errors = []

    def hammer(seed):
        rng = random.Random(seed)
        try:
            for _ in range(2000):
                x = rng.randrange(50)
                assert f(x) == x * 2
                if rng.random() < 0.01:
                    f.cache_clear()
        except Exception as exc:  # noqa: BLE001 -- any failure fails the test below
            errors.append(exc)

    threads = [threading.Thread(target=hammer, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_an_unhashable_argument_is_computed_not_an_error():
    @cache.cached(ttl=60)
    def f(x):
        return len(x)

    assert f([1, 2, 3]) == 3


def _run_together(target, n):
    results, threads = [], []
    start = threading.Barrier(n)

    def run():
        start.wait()
        try:
            results.append(target())
        except Exception as e:  # noqa: BLE001 -- recorded for the assertion
            results.append(e)

    threads = [threading.Thread(target=run) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    return results


def test_requests_missing_the_same_key_at_once_compute_it_once():
    """After a ledger write the page refetches several views at once, and each used to
    build the same timeseries in parallel."""
    calls = []

    @cache.cached(ttl=60)
    def slow(key):
        calls.append(key)
        time.sleep(0.2)
        return {"key": key}

    results = _run_together(lambda: slow("view"), 5)
    assert calls == ["view"]
    assert results == [{"key": "view"}] * 5


def test_a_failed_computation_is_not_handed_to_the_requests_that_waited():
    calls = []

    @cache.cached(ttl=60)
    def flaky():
        calls.append(1)
        time.sleep(0.2)
        if len(calls) == 1:
            raise RuntimeError("database blip")
        return "ok"

    results = _run_together(flaky, 3)
    # One request saw the failure it caused; the others each computed for themselves.
    assert sum(isinstance(r, RuntimeError) for r in results) == 1
    assert results.count("ok") == 2


def test_a_module_cache_registered_on_clear_is_dropped_with_the_rest(monkeypatch):
    """factor_model and quant_analytics keep caches keyed on a series' length and end points;
    they outlived a NAV restatement in the middle of the series until a restart."""
    monkeypatch.setattr(cache, "_clear_hooks", [])
    calls = []
    cache.on_clear(lambda: calls.append("a"))

    def broken():
        raise RuntimeError("boom")

    cache.on_clear(broken)
    cache.on_clear(lambda: calls.append("b"))
    cache.clear_all_caches()
    assert calls == ["a", "b"], "a failing hook does not stop the others"


def test_the_analytics_caches_follow_a_data_change():
    from app import factor_model, quant_analytics
    from app.db.connection import bump_data_version

    quant_analytics._ts_cache[("k",)] = (pd.DataFrame(), {})
    factor_model._attr_cache[("k",)] = {}
    factor_model._figs_cache[("k", "")] = {}
    factor_model._cached_base_factor_df = pd.DataFrame({"mkt": [0.01]})
    bump_data_version()
    assert quant_analytics._ts_cache == {} and factor_model._attr_cache == {} and factor_model._figs_cache == {}
    assert factor_model._cached_base_factor_df is None


def test_the_factor_panel_survives_a_clear_landing_as_its_lock_is_released(monkeypatch):
    """The panel was returned by reading the global after the lock: a data change that set it
    to None in between made the factor endpoints fail with None.copy()."""
    from app import factor_model

    panel = pd.DataFrame({"mkt": [0.01, 0.02]})

    class ClearOnRelease:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            factor_model._cached_base_factor_df = None        # the clear lands right here
            return False

    monkeypatch.setattr(factor_model, "_factor_lock", ClearOnRelease())
    monkeypatch.setattr(factor_model, "_cached_base_factor_df", None)
    monkeypatch.setattr(factor_model, "_compute_base_factor_returns", lambda rf_daily: (panel, {"n_obs": 2}))
    got, source = factor_model._load_base_factor_panel()
    assert got.equals(panel) and source == {"n_obs": 2}


def test_a_timeseries_computed_across_a_data_change_is_not_stored(monkeypatch):
    import datetime
    import numpy as np
    from app import quant_analytics as qa

    monkeypatch.setattr(qa, "_ts_cache", {})
    raw = pd.DataFrame({"nav_date": pd.date_range("2024-01-01", periods=120, freq="D"),
                        "nav": 10.0 * np.cumprod(np.full(120, 1.001))})
    real = qa.cadence_obs_per_year

    def changing(*a, **k):
        cache.clear_all_caches()                              # a sync lands mid-computation
        return real(*a, **k)

    monkeypatch.setattr(qa, "cadence_obs_per_year", changing)
    qa.prepare_fund_timeseries(raw, datetime.date(2024, 2, 1), datetime.date(2024, 4, 29))
    assert qa._ts_cache == {}, "a pre-change result must not be stored after the change"

    monkeypatch.setattr(qa, "cadence_obs_per_year", real)
    qa.prepare_fund_timeseries(raw, datetime.date(2024, 2, 1), datetime.date(2024, 4, 29))
    assert len(qa._ts_cache) == 1, "and without a change it is"
