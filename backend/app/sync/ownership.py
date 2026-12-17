"""Which scheduler runs the scheduled sync jobs: the API's own (app/sync/scheduler.py) or
Dagster's (app/orchestration/sync_jobs.py). Exactly one does.

Both are always deployed and both look here on every tick: the one that does not own the
schedule skips. Moving the jobs to Dagster is a switch, not a deploy, and moving them back is
the same switch. Default: the API, so deploying Dagster's schedules changes nothing until the
owner is set (POST /api/admin/sync/schedule-owner).

Covers the 00:05 full refresh, the 10:30 and 23:30 NAV syncs, the hourly catch-up and the startup work.
Jobs started by hand -- a button on Data Management, or a launch in Dagster's UI -- run
whoever owns the schedule; the job claim (app/sync/jobs.py) keeps any two from overlapping.
"""

import logging

from app.db import queries as db

logger = logging.getLogger("amfi_sync")

SCHEDULE_OWNER_KEY = "sync_schedule_owner"
OWNERS = ("api", "dagster")
DEFAULT_OWNER = "api"


def schedule_owner(strict: bool = False) -> str:
    """The owner as stored; the API's scheduler when none is stored.

    When it cannot be read: `strict` raises (Dagster's schedules then skip the tick, the safe
    side for the newcomer), otherwise it answers the API (its scheduler then runs, as it did
    before Dagster existed; if Dagster were running the same job, the job claim stops the
    second one)."""
    value = db.get_sync_meta_values([SCHEDULE_OWNER_KEY], strict=strict).get(SCHEDULE_OWNER_KEY)
    return value if value in OWNERS else DEFAULT_OWNER


def set_schedule_owner(owner: str) -> None:
    if owner not in OWNERS:
        raise ValueError(f"Unknown schedule owner {owner!r}; one of {', '.join(OWNERS)}.")
    db.set_sync_meta_value(SCHEDULE_OWNER_KEY, owner)
    logger.info(f"The sync schedule is now run by {'Dagster' if owner == 'dagster' else 'the API'}.")
