"""NAV history one day at a time, every kind of scheme at once: the units Dagster's
`nav_history` partitions are made of (app/orchestration/nav_history.py).

One request per day, `frmdt=<day>&todt=<day>` with no scheme type: AMFI then sends every
open-ended, close-ended and interval scheme's NAV for that day in one report, about 1-1.5 MB.
Checked on 2026-11-23 against the three per-type reports on ten days from 2006 to 2026: the
same rows, NAVs and scheme fields, nothing missing or extra. A day is the smallest report AMFI
serves, so it is the one least likely to be refused -- every refusal seen on 22 Nov was a
report too large to build -- and a failure costs one day.

What it replaced: per-type windows of 10-89 days (one evening in production), and before them
the API's chunk backfill, which fetched all three types for 89 days and stored the lot or
nothing, so one refused piece threw away the other ten.

Plain Python, no Dagster: the days and the fetch are tested on their own.
"""

import datetime
import logging
import time
from dataclasses import dataclass
from typing import Callable, Optional

from app.amfi_client import EMPTY_HISTORY_REPORT, HISTORY_RETRY_PAUSE_SECONDS

logger = logging.getLogger("amfi_sync")

#: The first partition. AMFI's NAV history starts in April 2006 (open-ended NAVs from 3 Apr
#: 2006, checked 2026-11-22); a day before that, like any day nobody published, gets AMFI's
#: "No data found" page, which fetch_day counts as done with no rows once said twice.
NAV_HISTORY_START = datetime.date(2006, 4, 1)

#: Days after a date before it is fetched as history: AMFI sometimes publishes a day's NAVs
#: a day or more late. The nightly sync and its 30-day re-check cover the recent days.
SETTLE_DAYS = 3

#: Requests for one day before it fails, refusals and "no data" confirmations included. The
#: pause before each retry grows (HISTORY_RETRY_PAUSE_SECONDS times the attempt), so a busy
#: portal gets room rather than a burst.
MAX_REQUESTS_PER_DAY = 4

#: The longest one day may take, every request and pause included. A request may wait 3
#: minutes for its first byte and 10 for its body; past this the day fails and frees its
#: download slot, to be fetched again later.
MAX_SECONDS_PER_DAY = 15 * 60


class DayFetchFailed(RuntimeError):
    """AMFI did not send a usable report for the day. Nothing of the day was stored."""


@dataclass
class FetchedDay:
    day: datetime.date
    text: str
    #: Requests made, retries and "no data" confirmations included.
    requests: int
    #: AMFI said, twice, that it has no data for the day.
    no_data: bool = False

    @property
    def weekday(self) -> bool:
        return self.day.weekday() < 5


def fetch_day(client, day: datetime.date, *,
              pause_seconds: float = HISTORY_RETRY_PAUSE_SECONDS,
              max_requests: int = MAX_REQUESTS_PER_DAY,
              max_seconds: float = MAX_SECONDS_PER_DAY,
              sleep: Optional[Callable[[float], None]] = None,
              clock: Optional[Callable[[], float]] = None,
              log: Optional[logging.Logger] = None) -> FetchedDay:
    """Every scheme's NAV for `day`, in one report.

    `client.download_history_day` answers a report, EMPTY_HISTORY_REPORT (AMFI's "No data
    found"), or None (refused, cut off, timed out, an error page). A refusal is asked again
    after a growing pause. "No data" is believed only when said twice: the same page is what
    AMFI sends for a malformed request, and a passing glitch must not record a day that has
    data as empty. Raises DayFetchFailed after `max_requests`, or once the day has taken
    `max_seconds`."""
    log = log or logger
    # Looked up at call time, not bound as defaults when the module loads.
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    began = clock()
    made = 0
    said_no_data = False

    while True:
        if made >= max_requests:
            raise DayFetchFailed(f"{day}: no usable report from AMFI in {made} requests. Nothing stored; "
                                 "the day is fetched again on its next run.")
        if clock() - began > max_seconds:
            raise DayFetchFailed(f"{day}: over {max_seconds / 60:g} minutes ({made} requests), AMFI is very "
                                 "slow. Nothing stored; the day is fetched again on its next run.")
        made += 1
        body = client.download_history_day(day)
        if body == EMPTY_HISTORY_REPORT:
            if said_no_data:
                if day.weekday() < 5:
                    log.warning(f"{day} (a weekday): AMFI says it has no data -- a holiday, or a gap at AMFI.")
                else:
                    log.info(f"{day}: AMFI has no data for this day.")
                return FetchedDay(day=day, text=body, requests=made, no_data=True)
            said_no_data = True
            sleep(pause_seconds)
            continue
        if body is not None:
            return FetchedDay(day=day, text=body, requests=made)
        said_no_data = False  # a refusal in between: "no data" must be said twice in a row
        sleep(pause_seconds * made)


def settled_through(today: datetime.date) -> datetime.date:
    """The latest day whose NAVs have settled by `today`."""
    return today - datetime.timedelta(days=SETTLE_DAYS)
