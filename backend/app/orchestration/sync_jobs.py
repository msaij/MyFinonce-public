"""The scheduled sync jobs in Dagster: the 00:05 full refresh, the 10:30 and 23:30 NAV syncs, TER,
and the hourly catch-up -- the same jobs the API's scheduler runs (app/sync/scheduler.py).

Exactly one scheduler runs them: the owner stored by app/sync/ownership.py. Dagster's
schedules and sensor are on from deploy, but every tick checks the owner and skips until it
is Dagster, so deploying this changes nothing. Before switching, each job can be launched
by hand from Dagster's UI to prove it: the job claim keeps it from overlapping anything the
API runs.

Each op calls the tracker (app/sync/jobs.py) exactly as the API's scheduler does, so the
claim, the step progress the pages show, the run records in sync_meta and the TER-after-
refresh rule are the same code wherever the job runs. A job the claim turns away (another
is running) ends as a success that did nothing, as the API's would; one that runs and fails
fails the Dagster run, so it shows red.

An automatic run (a schedule's or the sensor's) asks again, as it starts, whether its work
is still to do (decide_still_needed), and ends as a quiet success if it is done. Why: when
the machine wakes, Dagster runs each schedule's latest missed tick -- for a schedule with no
partitions it always does, and no setting turns that off -- while the sensor asks for the
catch-up at the same moment. Both queue, and the write limit only runs them one after the
other. Checked when the tick fired, the second still looked due; it ran anyway, and changed
nothing (2026-12-06 02:42: a second full refresh, 0 NAVs, six minutes, on 5 nights of 7).
Asked as the run starts, after the first has ended, it is not due.
"""

import datetime
import socket
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from dagster import (
    Config,
    DagsterRunStatus,
    DefaultScheduleStatus,
    DefaultSensorStatus,
    Failure,
    OpExecutionContext,
    RunRequest,
    RunsFilter,
    ScheduleEvaluationContext,
    SensorEvaluationContext,
    SkipReason,
    job,
    op,
    schedule,
    sensor,
)

from app.amfi_client import AmfiClient
from app.db import connection
from app.sync import jobs, ownership, scheduler, staleness

TIMEZONE = "Asia/Kolkata"


class SyncConfig(Config):
    #: Recorded with the run and shown on Data Management: "scheduled_00:05", "heartbeat"...
    #: A launch from Dagster's UI is a person's, so "manual" (which also always fetches TER
    #: after a full refresh, as the page's button does).
    trigger: str = "manual"
    #: For the full refresh: "catchup" fills missed days first (a missed nightly slot).
    variant: str = "standard"


def _report(context: OpExecutionContext, kind: str, result: Optional[Dict[str, Any]]) -> None:
    label = jobs.SYNC_JOB_KINDS[kind]
    if result is None:
        context.log.info(f"{label} skipped: another sync job is running (it is doing the same work or more).")
        return
    message = jobs._job_message(kind, result)
    if not result.get("ok"):
        raise Failure(description=f"{label} failed: {message}", metadata={"message": message})
    context.log.info(f"{label}: {message}")


#: The NAV passes' slots, by trigger.
_NAV_PASS_SLOTS = {"scheduled_23:30": staleness.EVENING_SYNC, "scheduled_10:30": staleness.MORNING_SYNC}
#: Jobs that read AMFI's daily file: any of them succeeding since a NAV pass's slot did its work.
_NAV_FILE_KINDS = ("nav", "full", "catchup")


def _succeeded_since(job: Optional[Dict[str, Any]], since: float) -> bool:
    """Whether `job` (a sync_meta record) succeeded, having started at or after `since`.
    Started, not finished: a run that began before the slot read AMFI's file before it."""
    if not job or not job.get("ok"):
        return False
    began = job.get("started_at") or job.get("finished_at")
    return began is not None and float(began) >= since


def decide_still_needed(kind: str, trigger: str, last_jobs: Dict[str, Any], now_epoch: float,
                        now_ist: datetime.datetime, stale: Optional[bool] = None) -> Optional[str]:
    """None when an automatic run should go ahead, else why its work is already done.

    * Full refresh (the 00:05 schedule or the sensor's): done once one has succeeded since
      the latest 00:05. Only a success counts, so a failed run (AMFI unreachable just after
      a wake, 2026-12-05 03:31) is still followed by the one queued behind it.
    * A NAV pass (10:30, 23:30): done once any job reading AMFI's daily file has succeeded
      since its slot -- the wake's full refresh at 02:33 has read it for the 23:30 pass.
    * Catch-up: done when the NAVs are no longer behind (`stale`; None, unknown: runs).
    * TER: done when scheduler.ter_due no longer says it is.
    A run started by hand (trigger "manual": the page's button, Dagster's UI) always runs."""
    if trigger == "manual":
        return None
    if kind == "full":
        done = last_jobs.get("full")
        if _succeeded_since(done, scheduler.latest_slot(scheduler.FULL_REFRESH_SLOT, now_epoch, now_ist)):
            return f"a full refresh ({done.get('trigger')}) has already succeeded since the 00:05 slot"
        return None
    if kind == "nav" and trigger in _NAV_PASS_SLOTS:
        at = _NAV_PASS_SLOTS[trigger]
        slot = scheduler.latest_slot(at, now_epoch, now_ist)
        for k in _NAV_FILE_KINDS:
            done = last_jobs.get(k)
            if _succeeded_since(done, slot):
                return (f"the {jobs.SYNC_JOB_KINDS[k].lower()} ({done.get('trigger')}) has already read "
                        f"AMFI's file since the {at:%H:%M} slot")
        return None
    if kind == "catchup":
        return "the NAVs are no longer behind" if stale is False else None
    if kind == "ter":
        return None if scheduler.ter_due(last_jobs, now_epoch, now_ist) else "this month's TER is already fetched"
    return None


#: How long an automatic run waits for AMFI's name to resolve. On waking, the machine's
#: network can lag the containers: the 03:31 catch-up on 2026-12-05 failed its NAV download
#: on "Name or service not known" within a second of starting.
NETWORK_WAIT_SECONDS = 120
_AMFI_HOST = urlparse(AmfiClient.NAV_DAILY_URL).hostname


def _network_ready(wait_seconds: float = NETWORK_WAIT_SECONDS, poll_seconds: float = 5.0) -> bool:
    """Whether AMFI's host resolves, waiting up to `wait_seconds` for it to."""
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            socket.getaddrinfo(_AMFI_HOST, 443)
            return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll_seconds)


def _already_done(context: OpExecutionContext, kind: str, trigger: str) -> bool:
    """For an automatic run: True (logged) when its work is done or AMFI cannot be reached,
    so the op ends as a quiet success. Unreachable is not recorded as a failed run: the
    sensor's next look then finds the work still due, with no failure's retry wait."""
    if trigger == "manual":
        return False
    label = jobs.SYNC_JOB_KINDS[kind]
    try:
        stale = None
        if kind == "catchup":
            behind, _, expected = staleness.is_database_stale()
            stale = None if expected is None else behind  # (False, None, None): could not tell
        reason = decide_still_needed(kind, trigger, jobs._load_last_jobs(strict=True), time.time(),
                                     staleness._now_ist(), stale)
    except Exception as e:  # noqa: BLE001 -- unread, the run goes ahead; the job claim still guards it
        context.log.warning(f"Could not check whether {label} ({trigger}) is still due ({e}); running it.")
        reason = None
    if reason:
        context.log.info(f"{label} ({trigger}) skipped: {reason}.")
        return True
    if not _network_ready():
        # The 10:30 pass's late NAVs do not read as "behind", so the sensor never re-runs it.
        then = ("The 00:05 refresh reads AMFI's file next." if trigger == "scheduled_10:30"
                else "The hourly catch-up tries again.")
        context.log.warning(f"{label} ({trigger}) skipped: {_AMFI_HOST} did not resolve within "
                            f"{NETWORK_WAIT_SECONDS}s (network not up yet). {then}")
        return True
    return False


@op(description="The nightly chain (NAVs, re-check, splits, plans, rebuild, audit), then TER as its own job.")
def full_refresh_op(context: OpExecutionContext, config: SyncConfig) -> None:
    if _already_done(context, "full", config.trigger):
        return
    body = jobs._catchup_full_body if config.variant == "catchup" else None
    _report(context, "full", jobs.run_full_refresh(config.trigger, body))


@op(description="Today's NAV file from AMFI.")
def nav_sync_op(context: OpExecutionContext, config: SyncConfig) -> None:
    if _already_done(context, "nav", config.trigger):
        return
    _report(context, "nav", jobs.run_sync_job("nav", config.trigger, jobs._nav_body))


@op(description="This month's official TER from AMFI's portal, then the rebuild if anything changed.")
def ter_sync_op(context: OpExecutionContext, config: SyncConfig) -> None:
    if _already_done(context, "ter", config.trigger):
        return
    _report(context, "ter", jobs.run_sync_job("ter", config.trigger, jobs._ter_body))


@op(description="Missed days filled from AMFI's history report, then today's NAVs.")
def catch_up_op(context: OpExecutionContext, config: SyncConfig) -> None:
    if _already_done(context, "catchup", config.trigger):
        return
    _report(context, "catchup", jobs.run_sync_job("catchup", config.trigger, jobs._catchup_body))


# One writer of the same data at a time (dagster.yaml's tag limits): a second would only wait
# on the job claim, holding a container while it did.
@job(tags={"myfinonce/writes": "nav"}, description="The 00:05 full refresh.")
def full_refresh():
    full_refresh_op()


@job(tags={"myfinonce/writes": "nav"}, description="The 10:30 and 23:30 NAV sync.")
def nav_sync():
    nav_sync_op()


@job(tags={"myfinonce/writes": "ter"}, description="This month's official TER.")
def ter_sync():
    ter_sync_op()


@job(tags={"myfinonce/writes": "nav"}, description="Missed days and today's NAVs.")
def catch_up():
    catch_up_op()


@op(description="Recomputes the performance table (returns, 52-week high/low, asset-class summaries).")
def rebuild_performance_table_op(context: OpExecutionContext) -> None:
    """The Data Management page's Rebuild: a manual repair, not routine use -- every sync and
    backfill rebuilds the table itself. Refused while a sync job runs anywhere, as the page's
    button is: that job is about to rebuild it with its new data. The rebuild bumps the shared
    data version, so the API drops its caches."""
    from app.db import queries as db

    running = jobs.current_sync_activity()
    if running is not None:
        raise Failure(description=f"{running.get('label') or 'A sync job'} is running and rebuilds the table "
                                  "itself when it ends; try again after it.")
    stats = db.get_database_stats(force_refresh=True)
    db.refresh_summary_table()
    context.log.info(f"Performance table recomputed across {stats['schemes_count']:,} schemes.")
    from app import amfi_sync
    context.log.info(f"Asset-class index: {amfi_sync.refresh_asset_class_index()}")


@job(tags={"myfinonce/writes": "nav"}, description="Manual repair: rebuild the performance table.")
def rebuild_performance_table():
    rebuild_performance_table_op()


SYNC_JOBS = [full_refresh, nav_sync, ter_sync, catch_up]
#: Run by hand only (no schedule), like the page's Rebuild button. The data audit has no job of
#: its own: every full refresh and TER sync runs it, and the page's button runs it in the API.
MANUAL_JOBS = [rebuild_performance_table]


def _config(op_name: str, trigger: str, variant: str = "standard") -> Dict[str, Any]:
    return {"ops": {op_name: {"config": {"trigger": trigger, "variant": variant}}}}


def _owner_is_dagster() -> Optional[str]:
    """None when Dagster owns the schedule, else why this tick skips."""
    try:
        owner = ownership.schedule_owner(strict=True)
    except Exception as e:  # noqa: BLE001 -- unread, the newcomer stands aside
        return f"Could not read who owns the sync schedule ({e}); skipping this tick."
    return None if owner == "dagster" else f"The API's scheduler runs this job (schedule owner: {owner})."


@schedule(cron_schedule="5 0 * * *", execution_timezone=TIMEZONE, job=full_refresh,
          default_status=DefaultScheduleStatus.RUNNING, description="00:05 IST, once Dagster owns the schedule.")
def nightly_full_refresh(context: ScheduleEvaluationContext):
    skip = _owner_is_dagster()
    return SkipReason(skip) if skip else RunRequest(run_config=_config("full_refresh_op", "scheduled_00:05"))


@schedule(cron_schedule=f"{staleness.EVENING_SYNC.minute} {staleness.EVENING_SYNC.hour} * * *",
          execution_timezone=TIMEZONE, job=nav_sync, default_status=DefaultScheduleStatus.RUNNING,
          description="23:30 IST, once Dagster owns the schedule.")
def evening_nav_sync(context: ScheduleEvaluationContext):
    skip = _owner_is_dagster()
    return SkipReason(skip) if skip else RunRequest(run_config=_config("nav_sync_op", "scheduled_23:30"))


@schedule(cron_schedule=f"{staleness.MORNING_SYNC.minute} {staleness.MORNING_SYNC.hour} * * *",
          execution_timezone=TIMEZONE, job=nav_sync, default_status=DefaultScheduleStatus.RUNNING,
          description="10:30 IST, once Dagster owns the schedule.")
def morning_nav_sync(context: ScheduleEvaluationContext):
    skip = _owner_is_dagster()
    return SkipReason(skip) if skip else RunRequest(run_config=_config("nav_sync_op", "scheduled_10:30"))


_ACTIVE = [DagsterRunStatus.QUEUED, DagsterRunStatus.NOT_STARTED, DagsterRunStatus.STARTING,
           DagsterRunStatus.STARTED, DagsterRunStatus.CANCELING]
_SYNC_JOB_NAMES = {j.name for j in SYNC_JOBS}


def decide_catch_up(stale: bool, current_max: Optional[datetime.date], last_jobs: Dict[str, Any],
                    now_epoch: float, now_ist: datetime.datetime,
                    expected: Optional[datetime.date] = None) -> Optional[RunRequest]:
    """What the hourly catch-up should run, or None. The same rules as the API's catch_up():
    a missed or failed nightly refresh runs the whole chain (after filling missed days); else
    NAVs behind run the catch-up. Then, Dagster's addition: a nightly TER fetch that failed is
    tried again (scheduler.ter_due), where the API waited for the next start or night.

    Not the NAV catch-up when only tonight's NAVs are missing and the 23:30 pass is about to
    fetch them (staleness.behind_only_tonight): from 23:00 the stored NAVs read as behind, and
    whichever hourly look fell in 23:00-23:30 -- set by when the daemon started -- ran it
    first, leaving the 23:30 pass a handful of rows (3 weekday nights of 3, to 3 Dec 2026)."""
    if current_max is not None and scheduler.full_refresh_due(last_jobs.get("full"), now_epoch, now_ist):
        return RunRequest(job_name="full_refresh", run_config=_config("full_refresh_op", "heartbeat", "catchup"))
    if stale and not staleness.behind_only_tonight(current_max, expected, now_ist):
        return RunRequest(job_name="catch_up", run_config=_config("catch_up_op", "heartbeat"))
    if scheduler.ter_due(last_jobs, now_epoch, now_ist):
        return RunRequest(job_name="ter_sync", run_config=_config("ter_sync_op", "heartbeat"))
    return None


@sensor(name="sync_catch_up", jobs=[full_refresh, catch_up, ter_sync], minimum_interval_seconds=3600,
        default_status=DefaultSensorStatus.RUNNING,
        description="Hourly, and as soon as the daemon starts (the machine woke): whatever has fallen behind.")
def sync_catch_up(context: SensorEvaluationContext):
    skip = _owner_is_dagster()
    if skip:
        return SkipReason(skip)
    # Not while a sync job runs anywhere, or one of ours waits to: it may be doing this work.
    if jobs.current_sync_activity() is not None:
        return SkipReason("A sync job is running; looking again next hour.")
    if any(r.job_name in _SYNC_JOB_NAMES for r in context.instance.get_runs(filters=RunsFilter(statuses=_ACTIVE), limit=200)):
        return SkipReason("A sync run is queued or running in Dagster.")
    try:
        # The sensor runs in the long-lived code server, where nothing else moves this
        # process's data version: without this look, the newest NAV date read below was
        # cached for up to six hours, and catch-ups ran for NAVs already stored (2026-12-03
        # 00:04 and 01:04, 4 and 0 NAVs). Runs write in containers of their own.
        connection.check_for_outside_data_change()
        stale, current_max, expected = staleness.is_database_stale()
        last_jobs = jobs._load_last_jobs(strict=True)
    except Exception as e:  # noqa: BLE001 -- unread is not "never ran": no spurious full refresh
        return SkipReason(f"Could not read the sync state ({e}); looking again next hour.")
    request = decide_catch_up(stale, current_max, last_jobs, time.time(), staleness._now_ist(), expected)
    if request:
        return request
    if stale:
        return SkipReason(f"Only tonight's NAVs are missing; the {staleness.EVENING_SYNC:%H:%M} pass fetches them.")
    return SkipReason("Nothing has fallen behind.")


SYNC_SCHEDULES = [nightly_full_refresh, morning_nav_sync, evening_nav_sync]
SYNC_SENSORS = [sync_catch_up]
