"""TER history as Dagster partitions: one asset, `ter_history`, one partition per month from
June 2018, each month fetched whole from AMFI's TER portal (app/sync/ter_history.py).

What runs by itself, once deployed:
- ter_history_settled (schedule, 07:00 IST on the 4th): fetches the month that has just
  settled, once the nightly TER sync has stopped re-fetching it for late disclosures, so the
  month is stored as the portal finally has it.

Older months, or a month that failed, are fetched when asked: "Fetch the missing months" on
Data Management, or a backfill from the `ter_history_month` job's page. One month per run:
a month is about two minutes of the portal's time, so a container's start is small beside
it, and a month that fails costs only itself.

One month at a time: the pool `amfi_ter` (limit 1, stored by pools.ensure_pools) keeps a
backfill to one request stream on a portal that throttles, and the job's writes tag keeps it
from running beside the nightly TER sync. Storing takes db.WRITE_LOCK like every writer, and
every write is measured, logged and journaled (queries.write_ter_history).
"""

import datetime
from typing import Any, Dict
from zoneinfo import ZoneInfo

from dagster import (
    AssetExecutionContext,
    AssetKey,
    DefaultScheduleStatus,
    Failure,
    MaterializeResult,
    MonthlyPartitionsDefinition,
    RunRequest,
    ScheduleEvaluationContext,
    asset,
    define_asset_job,
    schedule,
)

from app import amfi_sync
from app.orchestration.pools import POOLS, ensure_pools
from app.sync import ter_history as months

TER_POOL = "amfi_ter"
if TER_POOL not in POOLS:
    raise RuntimeError(f"Pool {TER_POOL!r} is not in app.orchestration.pools.POOLS; add it there.")
TIMEZONE = "Asia/Kolkata"
_IST = ZoneInfo(TIMEZONE)

TER_HISTORY_KEY = AssetKey("ter_history")
TER_HISTORY_MONTHS = MonthlyPartitionsDefinition(start_date=months.TER_HISTORY_START.isoformat(), timezone=TIMEZONE)


def _today() -> datetime.date:
    return datetime.datetime.now(_IST).date()


def _numbers(stats: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in stats.items() if isinstance(v, (int, float, str)) and not isinstance(v, bool)}


@asset(
    name="ter_history",
    partitions_def=TER_HISTORY_MONTHS,
    pool=TER_POOL,
    group_name="ter_history",
    kinds={"postgres"},
    description=("Every scheme's official TER disclosures for the month, from AMFI's TER portal (the month's "
                 "export, checked against the portal's API), merged into ter_history through the TER write "
                 "guard. A month with pages missing fails, so it shows red and is fetched again."),
)
def ter_history(context: AssetExecutionContext) -> MaterializeResult:
    month = datetime.date.fromisoformat(context.partition_key)
    label = months.portal_month(month)
    stats: Dict[str, Any] = {}
    ok, message = amfi_sync.sync_official_ter(_trigger=amfi_sync.TER_BACKFILL_TRIGGER, months=[label], stats=stats)
    context.log.info(f"{month:%b %Y}: {message}")
    if not ok:
        raise Failure(description=f"{month:%b %Y} was not stored: {message}", metadata=_numbers(stats))
    if int(stats.get("pages_failed") or 0) > 0:
        # Stored, but short: what arrived is kept (a merge removes nothing), and the month
        # shows red so its re-run fetches the pages that did not come.
        raise Failure(description=f"{month:%b %Y}: {stats['pages_failed']} page(s) did not arrive; the rest were "
                                  "stored. Re-run the month to fetch them.", metadata=_numbers(stats))
    return MaterializeResult(metadata={**_numbers(stats), "month": label})


TER_HISTORY_ASSETS = [ter_history]

ter_history_month = define_asset_job(
    "ter_history_month", selection=[TER_HISTORY_KEY], partitions_def=TER_HISTORY_MONTHS,
    tags={"myfinonce/writes": "ter"}, description="One month of TER history (the schedule's).")


@schedule(cron_schedule="0 7 4 * *", execution_timezone=TIMEZONE, job=ter_history_month,
          default_status=DefaultScheduleStatus.RUNNING,
          description="07:00 IST on the 4th: the month that has just settled, as the portal finally has it.")
def ter_history_settled(context: ScheduleEvaluationContext):
    month = months.settled_through(_today())
    # Before the run names the pool, or the queue counts it as unlimited (pools.py).
    ensure_pools(context.instance)
    return RunRequest(run_key=f"ter-history-{month.isoformat()}", partition_key=month.isoformat())


TER_HISTORY_SCHEDULES = [ter_history_settled]
TER_HISTORY_JOBS = [ter_history_month]
