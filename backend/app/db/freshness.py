"""Which day the stored NAVs have reached, as the pages should state it.

MAX(nav_date) is not that day. The ~100 liquid and overnight funds publish weekend and
holiday NAVs in advance: AMFI's file of Friday 2026-11-20 carried NAVs dated 21 and 22
Nov for a few of them. The pages ended their default window there, which sent an end
date the API refuses (it allows up to tomorrow), so the Overview's headline tiles failed
from the evening sync until midnight, and the top bar read "Synced through 22 Nov" on
the 20th. Before a long weekend it would run a day further.

The staleness check keeps MAX(nav_date) on purpose: on a market holiday only those funds
publish, and their rows are what tell it the day is covered. Judged by the market date
it would call every holiday stale and run the hourly catch-up all day.
"""

import datetime
from typing import Any, Optional

#: Days looked back for the busiest NAV day, which a market date is measured against.
MARKET_DATE_LOOKBACK_DAYS = 21

#: A market date carries at least this share of the busiest recent day's NAVs. Weekdays
#: carry ~8,800, weekends and market holidays 600-700, days published ahead a handful.
MARKET_DATE_MIN_SHARE = 0.5


def market_date(con: Any, max_date: Optional[datetime.date]) -> Optional[datetime.date]:
    """The newest date that carries most funds' NAVs; `max_date` when nothing recent does
    (a database holding only scattered history)."""
    if max_date is None:
        return None
    row = con.execute(
        """
        WITH recent AS (
            SELECT nav_date, count(*) AS n
            FROM nav_history
            WHERE nav_date > %s::date
            GROUP BY nav_date
        )
        SELECT max(nav_date) FROM recent
        WHERE n >= %s * (SELECT max(n) FROM recent)
        """,
        (max_date - datetime.timedelta(days=MARKET_DATE_LOOKBACK_DAYS), MARKET_DATE_MIN_SHARE),
    ).fetchone()
    return (row[0] if row else None) or max_date
