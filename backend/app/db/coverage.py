"""Coverage of the LIVE fund universe, for Data Management's overview.

Counted over schemes still publishing NAVs (summary_table.is_active), not every scheme ever
listed: two-thirds of the scheme master are matured, merged or wound-up schemes that can
never have a current TER or riskometer, and dividing by them made a healthy database read
as mostly "unknown". Its own module, not more of db/queries.py (under a product freeze until
the refactor splits it).
"""

from __future__ import annotations

import datetime
from typing import Any, Dict, Optional

from app.db.connection import get_connection


def live_scheme_coverage(expected_date: Optional[datetime.date] = None) -> Dict[str, Any]:
    """Live schemes, and how many of them carry an official TER, a riskometer, and a plan and
    option AMFI confirms. Cheap (one pass over ~9k live rows), unlike verify_sync, which
    counts all of nav_history; "unknown" plan/option means what it means there.

    With `expected_date` (the latest trading day AMFI should have published), also how many
    live schemes have a NAV for it. The newest date in the database cannot answer that: the
    ~100 liquid and overnight funds publish every calendar day, so it reads current on a
    Sunday whether or not the other funds' Friday NAVs ever arrived."""
    # A label counts as confirmed only with evidence behind it: AMFI's own Plan/Option column, an
    # ETF's single plan as AMFI's TER disclosure shows it (single_plan),
    # the reinvestment ISIN, or the fund's Direct/Regular NAVs (nav_match). Counting every
    # labelled scheme read "Plan confirmed 99.0%" on 2026-11-22 while 417 of those plans had
    # no recorded source at all -- leftovers of an old parser that answered "Regular" for
    # every blank -- so the card now shows those apart.
    has_plan = "COALESCE(m.plan_type, '') <> ''"
    has_option = "COALESCE(m.option_type, '') NOT IN ('', 'Other')"
    with get_connection() as con:
        row = con.execute(
            f"""
            SELECT count(*),
                   count(*) FILTER (WHERE m.ter_status = 'official'),
                   count(m.riskometer),
                   max(m.riskometer_as_of),
                   count(*) FILTER (WHERE NOT {has_plan}),
                   count(*) FILTER (WHERE NOT {has_option}),
                   (SELECT count(*) FROM schemes),
                   count(*) FILTER (WHERE %s::date IS NOT NULL AND s.latest_date >= %s::date),
                   count(*) FILTER (WHERE {has_plan} AND m.plan_source IN ('amfi', 'nav_match', 'single_plan')),
                   count(*) FILTER (WHERE {has_plan} AND m.plan_source IS NULL),
                   count(*) FILTER (WHERE {has_option} AND m.option_source IN ('amfi', 'isin', 'nav_match')),
                   count(*) FILTER (WHERE {has_option} AND m.option_source IS NULL)
            FROM summary_table s
            JOIN schemes m ON m.scheme_code = s.scheme_code
            WHERE s.is_active
            """,
            (expected_date, expected_date),
        ).fetchone()
        (live, ter_official, riskometer, riskometer_as_of, unknown_plan, unknown_option, listed, current,
         plan_confirmed, plan_unsourced, option_confirmed, option_unsourced) = row
        # The newest riskometer date is what the card shows; how many lag a week or more behind it.
        riskometer_older = con.execute(
            """SELECT count(*) FROM summary_table s JOIN schemes m ON m.scheme_code = s.scheme_code
               WHERE s.is_active AND m.riskometer IS NOT NULL AND m.riskometer_as_of < %s::date - 7""",
            (riskometer_as_of,)).fetchone()[0] if riskometer_as_of else 0
    live_n = int(live or 0)
    return {
        "live_schemes": live_n,
        "listed_schemes": int(listed or 0),
        "ter_official": int(ter_official or 0),
        "riskometer": int(riskometer or 0),
        "riskometer_as_of": riskometer_as_of.isoformat() if riskometer_as_of else None,
        "riskometer_older": int(riskometer_older or 0),
        "unknown_plan": int(unknown_plan or 0),
        "unknown_option": int(unknown_option or 0),
        "plan_confirmed": int(plan_confirmed or 0),
        "plan_unsourced": int(plan_unsourced or 0),
        # Labelled, but read off the scheme name rather than stated: what is left.
        "plan_inferred": live_n - int(plan_confirmed or 0) - int(plan_unsourced or 0) - int(unknown_plan or 0),
        "option_confirmed": int(option_confirmed or 0),
        "option_unsourced": int(option_unsourced or 0),
        "option_inferred": live_n - int(option_confirmed or 0) - int(option_unsourced or 0) - int(unknown_option or 0),
        "nav_current": int(current or 0) if expected_date else None,
        "nav_expected_date": expected_date.isoformat() if expected_date else None,
    }
