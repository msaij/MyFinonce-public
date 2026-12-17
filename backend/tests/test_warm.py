"""Warming after a sync: the windows the pages last asked for are recomputed, moved to the new
market date when they ended at the one before the sync, as the pages' date presets do."""

import datetime

import pytest

from app.services import warm

FRI = datetime.date(2026, 11, 20)
MON = datetime.date(2026, 11, 23)


def _setup(monkeypatch, market_date_after):
    warm.forget()
    calls = []
    monkeypatch.setitem(warm._QUERIES, "q", lambda *a: calls.append(a))
    monkeypatch.setattr(warm, "_market_date", lambda: market_date_after)
    return calls


def test_a_preset_window_moves_with_the_market_date(monkeypatch):
    calls = _setup(monkeypatch, MON)
    warm.note("q", datetime.date(2026, 8, 22), FRI, "All Plans")  # 90 days ending at the market date
    assert warm.rewarm(FRI) == 1
    assert calls == [(datetime.date(2026, 8, 25), MON, "All Plans")]

    # The moved window is the one remembered, so the next sync moves it on again.
    calls.clear()
    tue = MON + datetime.timedelta(days=1)
    monkeypatch.setattr(warm, "_market_date", lambda: tue)
    warm.rewarm(MON)
    assert calls == [(datetime.date(2026, 8, 26), tue, "All Plans")]


def test_a_custom_window_is_warmed_as_it_was_asked(monkeypatch):
    calls = _setup(monkeypatch, MON)
    warm.note("q", datetime.date(2026, 1, 1), datetime.date(2026, 6, 30), "All Plans")
    warm.rewarm(FRI)
    assert calls == [(datetime.date(2026, 1, 1), datetime.date(2026, 6, 30), "All Plans")]


def test_noting_a_window_reads_nothing(monkeypatch):
    """It runs inside page requests; the market date's stats count every NAV row when their
    cache has lapsed."""
    warm.forget()
    monkeypatch.setattr(warm, "_market_date", lambda: pytest.fail("a page request read the market date"))
    warm.note("q", FRI, FRI)
    assert warm.pending()


def test_only_the_most_recent_windows_are_kept(monkeypatch):
    calls = _setup(monkeypatch, FRI)
    for days in range(warm.RECENT_PER_QUERY + 2):
        warm.note("q", FRI - datetime.timedelta(days=30 + days), FRI)
    assert warm.rewarm(FRI) == warm.RECENT_PER_QUERY
    assert (FRI - datetime.timedelta(days=30), FRI) not in calls


def test_a_failed_query_is_skipped_not_raised(monkeypatch):
    warm.forget()

    def boom(*_a):
        raise RuntimeError("database gone")

    monkeypatch.setitem(warm._QUERIES, "q", boom)
    monkeypatch.setattr(warm, "_market_date", lambda: FRI)
    warm.note("q", FRI, FRI)
    assert warm.rewarm(FRI) == 0


def test_nothing_asked_for_nothing_warmed(monkeypatch):
    warm.forget()
    monkeypatch.setattr(warm, "_market_date", lambda: pytest.fail("nothing to warm, nothing to read"))
    assert not warm.pending() and warm.market_date_before() is None and warm.rewarm(FRI) == 0
