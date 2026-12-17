"""TER history one month at a time: the units Dagster's `ter_history` partitions are made of
(app/orchestration/ter_history.py).

AMFI's TER portal discloses each scheme's expense ratio as it changes, month by month, from
June 2018. A month is fetched whole from the portal's own export and checked against its API
(amfi_sync.sync_official_ter), so it is the natural unit: about two minutes, most of it the
portal. The nightly TER sync keeps the current month, and the previous one for its first
TER_PREVIOUS_MONTH_DAYS days, for disclosures filed late; after that a month has settled and
is history.

What it replaced (2026-11-23): a backfill thread in the API with its progress in the process's
memory and its done-months in a checkpoint table, started from a form on Data Management.

Plain Python, no Dagster, so the API can compute the same months without it.
"""

import datetime
from typing import Iterable, List

from app.amfi_sync import TER_PREVIOUS_MONTH_DAYS

#: The first partition: AMFI's TER portal holds nothing earlier (FY2018-19's disclosures).
TER_HISTORY_START = datetime.date(2018, 6, 1)


def month_start(d: datetime.date) -> datetime.date:
    return d.replace(day=1)


def previous_month(d: datetime.date) -> datetime.date:
    return (month_start(d) - datetime.timedelta(days=1)).replace(day=1)


def settled_through(today: datetime.date) -> datetime.date:
    """The latest month (its first day) whose disclosures have settled by `today`: last month
    once the nightly sync has stopped fetching it, the month before until then."""
    last = previous_month(today)
    return last if today.day > TER_PREVIOUS_MONTH_DAYS else previous_month(last)


def months(start: datetime.date, end: datetime.date) -> Iterable[datetime.date]:
    """First days of each month from `start` through `end`, both included."""
    m = month_start(start)
    while m <= end:
        yield m
        m = (m + datetime.timedelta(days=32)).replace(day=1)


def portal_month(m: datetime.date) -> str:
    """The portal's spelling of a month, as sync_official_ter takes it: "MM-YYYY"."""
    return m.strftime("%m-%Y")


def month_ranges(ms: List[datetime.date]) -> List[dict]:
    """Sorted months as runs of consecutive months: [{start, end, months}] (ISO first days)."""
    out: List[dict] = []
    for m in ms:
        if out and previous_month(m) == datetime.date.fromisoformat(out[-1]["end"]):
            out[-1]["end"] = m.isoformat()
            out[-1]["months"] += 1
        else:
            out.append({"start": m.isoformat(), "end": m.isoformat(), "months": 1})
    return out
