"""Whether the stored NAVs are behind what AMFI has published, and the evening slot that
decides when "behind" is only tonight's sync not having run yet. Split out of amfi_sync,
which keeps the sync work itself; app/sync/jobs runs that work as jobs and
app/sync/scheduler decides when."""

import datetime
import logging
from typing import Optional, Tuple

import pandas as pd

from app.core.config import settings
from app.db import queries as db

logger = logging.getLogger("amfi_sync")


def _now_ist() -> datetime.datetime:
    return datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)


def get_latest_expected_trading_date() -> datetime.date:
    """
    Computes the most recent business date for which official AMFI closing NAVs should already be published.
    Considers the 23:00 IST publication window and weekend market closures.
    """
    now_ist = datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)
    today = now_ist.date()
    # Before 23:00 IST today's NAVs are not out yet, so the latest is the day before.
    day = today if now_ist.hour >= 23 else today - datetime.timedelta(days=1)
    # Back to the latest weekday that was a mutual-fund business day. Weekday market holidays
    # come from NSE's calendar as the holiday tile already holds it; without that, the morning
    # after Diwali expected the holiday's NAVs, which only the ~100 calendar-day funds publish,
    # and Data Management read "1% current".
    closed = _closed_days()
    while day.weekday() >= 5 or day in closed:
        day -= datetime.timedelta(days=1)
    return day


def _closed_days() -> set:
    """Weekdays NSE's calendar marks closed for trading or settlement -- either way no mutual
    fund business day. Only what is already in memory: this is read on every status poll,
    and must never wait on NSE. Empty when the calendar has not been loaded."""
    try:
        from app import nse_holiday_client
        calendar = nse_holiday_client.cached_calendar()
    except Exception:  # noqa: BLE001 -- a missing calendar only means weekends alone are skipped
        return set()
    out = set()
    for d in (calendar or {}).get("days") or []:
        if d.get("trading_closed") or d.get("settlement_closed"):
            try:
                out.add(datetime.date.fromisoformat(d["date"]))
            except (KeyError, TypeError, ValueError):
                continue
    return out


#: The evening NAV pass. AMFI's file carries the day's NAVs from about 23:00 (when
#: get_latest_expected_trading_date starts expecting them); the sync waits half an hour so
#: the late AMCs are in it.
EVENING_SYNC = datetime.time(23, 30)
#: How long that pass may take after its slot before "behind" means overdue.
EVENING_SYNC_GRACE = datetime.timedelta(minutes=20)
PUBLISH_FROM = datetime.time(23, 0)
#: The morning NAV pass.
MORNING_SYNC = datetime.time(10, 30)


def evening_sync_pending(now_ist: Optional[datetime.datetime] = None) -> bool:
    """True from 23:00 on a weekday until the evening sync's slot (plus grace) has passed,
    while the background daemon is on: the database is a day behind AMFI then, but only
    because the scheduled sync has not had its turn -- nothing for the owner to do. The
    top bar used to tell them to "catch up in Data Management" every weekday night from
    23:00 to 23:30."""
    if not settings.enable_sync_daemon:
        return False
    return in_evening_window(now_ist or _now_ist())


def in_evening_window(now: datetime.datetime) -> bool:
    """From 23:00 on a weekday until the evening sync's slot plus grace: today's NAVs are out
    and the evening pass is about to fetch them. Whoever runs the schedule; see
    evening_sync_pending for the top bar's use, which also asks whether this process does."""
    if now.weekday() >= 5:
        return False
    deadline = datetime.datetime.combine(now.date(), EVENING_SYNC, tzinfo=now.tzinfo) + EVENING_SYNC_GRACE
    return now.time() >= PUBLISH_FROM and now < deadline


def previous_business_day(day: datetime.date) -> datetime.date:
    """The mutual-fund business day before `day`: weekends and known closed days skipped."""
    closed = _closed_days()
    day -= datetime.timedelta(days=1)
    while day.weekday() >= 5 or day in closed:
        day -= datetime.timedelta(days=1)
    return day


def behind_only_tonight(current_max: Optional[datetime.date], expected: Optional[datetime.date],
                        now: datetime.datetime) -> bool:
    """Whether the stored NAVs lack only today's, which the evening pass is about to fetch:
    in the evening window, with everything up to the previous business day stored. A gap
    further back is not the evening pass's to fill (it reads only today's file)."""
    if current_max is None or expected is None or not in_evening_window(now):
        return False
    return expected == now.date() and current_max >= previous_business_day(expected)


def is_database_stale() -> Tuple[bool, Optional[datetime.date], Optional[datetime.date]]:
    """
    Checks whether the database is behind the latest expected AMFI publication date.
    Returns (is_stale, current_max_date, expected_date).

    Judged by the newest NAV stored, not the market date the pages use: on a market holiday
    only the liquid funds publish, and their rows are what show the day as covered (see
    db/freshness.py).
    """
    try:
        stats = db.get_database_stats()
        max_dt = stats.get("max_date")
        if not max_dt:
            return True, None, get_latest_expected_trading_date()
        if isinstance(max_dt, str):
            max_d = pd.to_datetime(max_dt).date()
        elif isinstance(max_dt, datetime.datetime):
            max_d = max_dt.date()
        else:
            max_d = max_dt
        expected = get_latest_expected_trading_date()
        is_stale = max_d < expected
        return is_stale, max_d, expected
    except Exception as e:
        logger.warning(f"Could not check database staleness: {e}")
        return False, None, None
