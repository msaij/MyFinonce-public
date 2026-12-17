"""app/sync/ter_history.py: the months TER history is made of, and which have settled."""

import datetime

import pytest

from app import amfi_sync
from app.sync import ter_history as th

D = datetime.date


@pytest.mark.parametrize("today, settled", [
    # The nightly TER sync re-fetches last month through the 3rd, so it settles on the 4th.
    (D(2026, 11, 3), D(2026, 9, 1)),
    (D(2026, 11, 4), D(2026, 10, 1)),
    (D(2026, 11, 30), D(2026, 10, 1)),
    (D(2026, 1, 2), D(2025, 11, 1)),     # across a year end
    (D(2026, 1, 4), D(2025, 12, 1)),
])
def test_a_month_settles_once_the_nightly_sync_stops_refetching_it(today, settled):
    assert th.settled_through(today) == settled


def test_settling_follows_the_nightly_syncs_own_rule():
    assert th.TER_PREVIOUS_MONTH_DAYS == amfi_sync.TER_PREVIOUS_MONTH_DAYS


def test_months_counts_every_month_once_from_june_2018():
    every = list(th.months(th.TER_HISTORY_START, D(2026, 10, 1)))
    assert every[0] == D(2018, 6, 1) and every[-1] == D(2026, 10, 1)
    assert len(every) == len(set(every)) == 101
    assert all(m.day == 1 for m in every)


def test_the_portal_spells_a_month_mm_yyyy():
    assert th.portal_month(D(2019, 3, 1)) == "03-2019"


def test_months_group_into_runs_of_consecutive_months():
    ms = [D(2025, 11, 1), D(2025, 12, 1), D(2026, 1, 1), D(2026, 3, 1)]
    assert th.month_ranges(ms) == [
        {"start": "2025-11-01", "end": "2026-01-01", "months": 3},
        {"start": "2026-03-01", "end": "2026-03-01", "months": 1},
    ]
