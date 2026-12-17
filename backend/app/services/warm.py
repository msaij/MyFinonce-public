"""After a sync, re-runs the heaviest page queries for the windows the pages last asked for,
so the first visit after a sync does not wait for them.

A sync clears every cache, and the next visit paid for the rebuild: the Overview's market
ranking took a median 5.1 s (2026-11-20's access log), the macro trend about 2 s. The sync
job warms them before it ends. The pages refetch once they see no job running, so by then
the answers are cached.

A window that ended at the market date moves with it. The pages' date presets end at the
market date (db/freshness.py), so after Monday's sync they ask for the same span ending a
day later; warming the old window would compute an answer nobody asks for. Any other
window, a custom range, is warmed as it was asked.

The market date is read by the job, before and after it runs, never by a page request:
noting a window must cost nothing, and the stats behind the market date count every NAV
row whenever their two-minute cache has lapsed.
"""

import collections
import datetime
import logging
import threading
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("warm")

#: Distinct windows remembered per query: the Overview, Leaders and Quant each ask for
#: their own, in a plan or two.
RECENT_PER_QUERY = 6

_LOCK = threading.Lock()
#: query name -> the windows asked for, as (start, end, *rest), oldest first
_RECENT: Dict[str, "collections.OrderedDict[tuple, None]"] = {}
_QUERIES: Dict[str, Callable[..., Any]] = {}


def register(name: str, query: Callable[..., Any]) -> None:
    """`query(start, end, *rest)` must call the cached function exactly the way its route
    does: positional and keyword arguments make different cache keys."""
    _QUERIES[name] = query


def _market_date() -> Optional[datetime.date]:
    from app.db import queries as db

    return db.get_database_stats().get("market_date")


def note(name: str, start: Any, end: Any, *rest: Any) -> None:
    """Records that a page asked for this window. A dict update; never raises."""
    key = (start, end, *rest)
    with _LOCK:
        recent = _RECENT.setdefault(name, collections.OrderedDict())
        recent.pop(key, None)
        recent[key] = None
        while len(recent) > RECENT_PER_QUERY:
            recent.popitem(last=False)


def pending() -> bool:
    with _LOCK:
        return any(_RECENT.values())


def market_date_before() -> Optional[datetime.date]:
    """For a job about to run: the market date its windows were asked against, or None when
    nothing is remembered (or it cannot be read). Never raises."""
    if not pending():
        return None
    try:
        return _market_date()
    except Exception:  # noqa: BLE001
        logger.warning("Could not read the market date before the sync", exc_info=True)
        return None


def newest_window_end() -> Optional[datetime.date]:
    """The latest end date among the remembered windows: the market date they were asked
    against, for a change this process did not make itself and so could not read the market
    date before (a sync in a Dagster run). Presets end at the market date and no window ends
    after it, so the newest end is that date. None when nothing dated is remembered."""
    with _LOCK:
        ends = [key[1] for recent in _RECENT.values() for key in recent]
    dates = [e for e in ends if isinstance(e, datetime.date)]
    return max(dates) if dates else None


def _moved(key: tuple, before: Optional[datetime.date], now: Optional[datetime.date]) -> tuple:
    start, end, *rest = key
    if before and now and end == before and now != before:
        shift = now - before
        return (start + shift if start else start, now, *rest)
    return key


def rewarm(before: Optional[datetime.date]) -> int:
    """Recomputes the remembered windows, moved from the market date `before` the sync to
    the one after it where they ended there. Returns how many were computed; never raises."""
    with _LOCK:
        todo = {name: list(recent) for name, recent in _RECENT.items()}
    if not any(todo.values()):
        return 0
    try:
        now = _market_date()
    except Exception:  # noqa: BLE001
        logger.warning("Could not read the market date; nothing warmed.", exc_info=True)
        return 0
    computed = 0
    for name, keys in todo.items():
        query = _QUERIES.get(name)
        if query is None:
            continue
        for key in keys:
            moved = _moved(key, before, now)
            try:
                query(*moved)
                computed += 1
            except Exception:  # noqa: BLE001 -- the page computes it on demand instead
                logger.warning(f"Warming {name}{moved} failed", exc_info=True)
                continue
            if moved != key:
                with _LOCK:
                    recent = _RECENT.get(name)
                    if recent is not None and key in recent:
                        del recent[key]
                        recent[moved] = None
    return computed


def forget() -> None:
    """For tests."""
    with _LOCK:
        _RECENT.clear()
