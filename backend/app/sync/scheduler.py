"""When the sync jobs run: the 00:05 full refresh, the 10:30 and 23:30 NAV passes, the hourly
heartbeat, and the catch-up at startup, in a background daemon thread. Split out of
amfi_sync; the jobs themselves are in app/sync/jobs."""

import datetime
import functools
import logging
import threading
import time
from typing import Any, Callable, Dict, Optional

from app.core.config import settings
from app.sync import jobs, ownership, staleness

logger = logging.getLogger("amfi_sync")


# A full refresh that failed is retried by the hourly catch-up, but not more often than this:
# each one is followed by a multi-minute TER fetch that should not hammer AMFI's portal.
FULL_REFRESH_RETRY_SECONDS = 3 * 3600
# The nightly slot the full refresh belongs to (IST); a refresh older than the latest slot is due.
FULL_REFRESH_SLOT = datetime.time(0, 5)


def latest_slot(at: datetime.time, now_epoch: float, now_ist: datetime.datetime) -> float:
    """Epoch seconds of the most recent `at` (IST) at or before now."""
    slot = now_ist.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    if now_ist < slot:
        slot -= datetime.timedelta(days=1)
    return now_epoch - (now_ist - slot).total_seconds()


def _latest_full_refresh_slot(now_epoch: float, now_ist: datetime.datetime) -> float:
    """Epoch seconds of the most recent 00:05 IST at or before now."""
    return latest_slot(FULL_REFRESH_SLOT, now_epoch, now_ist)


def full_refresh_due(last: Optional[Dict[str, Any]], now_epoch: Optional[float] = None,
                     now_ist: Optional[datetime.datetime] = None) -> bool:
    """True when no successful full refresh has finished since the latest nightly slot --
    the machine was off at 00:05, or that run failed. A failed attempt is retried only
    after FULL_REFRESH_RETRY_SECONDS."""
    now_epoch = time.time() if now_epoch is None else now_epoch
    now_ist = staleness._now_ist() if now_ist is None else now_ist
    slot = _latest_full_refresh_slot(now_epoch, now_ist)
    if not last or not last.get("finished_at"):
        return True
    finished = float(last["finished_at"])
    if last.get("ok") and finished >= slot:
        return False
    if not last.get("ok") and finished >= slot and now_epoch - finished < FULL_REFRESH_RETRY_SECONDS:
        return False
    return finished < slot or not last.get("ok")


STARTUP_TER_FRESH_SECONDS = 6 * 3600


def startup_ter_due(last_jobs: Dict[str, Optional[Dict[str, Any]]], now_epoch: Optional[float] = None) -> bool:
    """Whether a start should fetch this month's TER: not when a TER sync succeeded within
    STARTUP_TER_FRESH_SECONDS. Fetching it on every start cost ~40s of AMFI downloads per
    backend restart, and kept the sync job busy -- so the next restart had to wait for it --
    with figures fetched hours earlier.

    A full refresh counts too when its record is from before TER became its own job (which
    every full refresh is now followed by), by its TER step's own outcome. The run's `ok` is
    its NAVs', so a night whose TER step failed used to count as fresh, and nothing fetched
    TER again until the next 00:05."""
    now_epoch = time.time() if now_epoch is None else now_epoch

    def fetched_ter(job: Optional[Dict[str, Any]], kind: str) -> bool:
        if not job or not job.get("finished_at"):
            return False
        if now_epoch - float(job["finished_at"]) >= STARTUP_TER_FRESH_SECONDS:
            return False
        if kind == "full":
            return bool(((job.get("result") or {}).get("ter") or {}).get("ok"))
        return bool(job.get("ok"))

    return not any(fetched_ter(last_jobs.get(kind), kind) for kind in ("ter", "full"))


#: A TER fetch that failed is tried again no sooner than this after the last attempt ended:
#: a throttled portal took two hours for one month on 2026-11-21.
TER_RETRY_SECONDS = 3 * 3600


def ter_due(last_jobs: Dict[str, Optional[Dict[str, Any]]], now_epoch: Optional[float] = None,
            now_ist: Optional[datetime.datetime] = None) -> bool:
    """Whether this month's TER should be fetched by the hourly catch-up (Dagster's): the
    night's full refresh has run, but no TER fetch has succeeded since the nightly slot -- the
    one after the refresh failed -- and none was tried in TER_RETRY_SECONDS.

    A fetch that succeeded within STARTUP_TER_FRESH_SECONDS before the slot counts as the
    night's: it is why the refresh skipped its own (jobs._then_ter, the startup rule). Counted
    only from the slot, that skip was undone each morning -- an evening refresh by hand, a
    skipped 00:05 fetch, then this one fetching again on the next wake (4 nights of 11 to
    3 Dec 2026, one of them 41 minutes on a throttled portal).

    Before the night's refresh has run, no: the refresh fetches TER itself straight after."""
    now_epoch = time.time() if now_epoch is None else now_epoch
    now_ist = staleness._now_ist() if now_ist is None else now_ist
    slot = _latest_full_refresh_slot(now_epoch, now_ist)
    full, ter = last_jobs.get("full"), last_jobs.get("ter")

    def finished(job: Optional[Dict[str, Any]]) -> Optional[float]:
        return float(job["finished_at"]) if job and job.get("finished_at") else None

    if not finished(full) or finished(full) < slot:
        return False
    if ter and ter.get("ok") and (finished(ter) or 0) >= slot - STARTUP_TER_FRESH_SECONDS:
        return False
    # A refresh record from before TER became its own job carries its TER step's outcome.
    if ((full.get("result") or {}).get("ter") or {}).get("ok"):
        return False
    return not (finished(ter) and now_epoch - finished(ter) < TER_RETRY_SECONDS)


def catch_up(trigger: str = "heartbeat") -> Optional[str]:
    """Brings the database up to date if it has fallen behind; returns the job kind it ran.

    * The nightly full refresh was missed (machine off at 00:05) or failed: the whole chain,
      after filling any missed days -- plans, TER, the NAV re-check and the audit included,
      not just NAVs, which used to leave those a day behind until the next midnight.
    * Only NAVs are behind: missed days filled, then today's NAVs.

    A fresh database with no NAVs yet gets the NAV catch-up only; the full chain has
    nothing to identify plans or match TER against until NAVs exist."""
    stale, current_max, expected = staleness.is_database_stale()
    if current_max is not None and full_refresh_due(jobs._load_last_jobs(strict=True).get("full")):
        logger.info(f"Full refresh due ({trigger}): none has succeeded since the last nightly slot.")
        return "full" if jobs.run_full_refresh(trigger, jobs._catchup_full_body) is not None else None
    if stale:
        logger.info(f"Database behind ({trigger}): local data at {current_max}, expected {expected}. Catching up...")
        return "catchup" if jobs.run_sync_job("catchup", trigger, jobs._catchup_body) is not None else None
    return None


def check_and_catchup_sync() -> bool:
    """Kept for callers of the old name; see catch_up()."""
    return catch_up("catchup") is not None


def _logged(fn: Callable[..., Any]) -> Callable[..., None]:
    """A scheduled job that logs its failure instead of raising it.

    The `schedule` library gives a job its next run only after the function returns
    (Job.run). One that raised -- the hourly catch-up reading sync_meta while Postgres was
    down -- stayed due and ran again on every 30 s tick until it stopped failing, and its
    exception also skipped every other job due on that tick."""

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> None:
        try:
            fn(*args, **kwargs)
        except Exception as e:
            logger.error(f"Scheduled job {getattr(fn, '__name__', fn)} failed: {e}", exc_info=True)

    return run


def api_owns_schedule(what: str) -> bool:
    """Whether this scheduler runs the scheduled jobs (app/sync/ownership.py); logs a skip."""
    owner = ownership.schedule_owner()
    if owner != "api":
        logger.info(f"{what} skipped here: the sync schedule is run by {owner}.")
        return False
    return True


def _if_api_owns(fn: Callable[..., Any]) -> Callable[..., Any]:
    """A scheduled job that runs only while the API owns the schedule. Checked on every
    tick, so switching the owner takes effect at the next slot, with no restart."""

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> Any:
        if not api_owns_schedule(f"Scheduled {getattr(fn, '__name__', fn)} ({args[0] if args else ''})"):
            return None
        return fn(*args, **kwargs)

    return run


def _register_scheduled_jobs(schedule: Any) -> None:
    # Daily midnight triggers (when AMFI finalizes the day's NAVs). The 00:05 run is the
    # full refresh -- NAVs, then the plan/option resolution that depends on those NAVs, then
    # ONE summary rebuild -- followed by TER as its own job (its matching depends on the
    # plan). The late run is NAVs only: TER is a monthly disclosure and plans do not change
    # intraday. All go through the job tracker, so they show on the page and never overlap.
    # Each skips while Dagster owns the schedule (app/sync/ownership.py).
    schedule.every().day.at("00:05").do(_logged(_if_api_owns(jobs.run_full_refresh)), "scheduled_00:05")
    schedule.every().day.at(staleness.EVENING_SYNC.strftime("%H:%M")).do(
        _logged(_if_api_owns(jobs.run_sync_job)), "nav", "scheduled_23:30", jobs._nav_body)
    schedule.every().day.at(staleness.MORNING_SYNC.strftime("%H:%M")).do(
        _logged(_if_api_owns(jobs.run_sync_job)), "nav", "scheduled_10:30", jobs._nav_body)

    # Hourly heartbeat: a missed or failed full refresh, or NAVs that have fallen behind.
    schedule.every(1).hours.do(_logged(_if_api_owns(catch_up)), "heartbeat")


def run_scheduled_sync_daemon():
    """
    Background daemon that runs daily sync at 00:05 IST, runs immediate catch-up on startup,
    and runs hourly heartbeats so no missed syncs ever leave the database behind.
    """
    import schedule

    logger.info("Starting AMFI daily sync daemon in background thread...")

    # The schedule goes in before the startup work, which runs in this same thread and can
    # take an hour on a slow AMFI day. Registered after it, the 23:30 slot of a startup TER
    # fetch that ran past 23:30 was already gone and went to the next day, skipping that
    # night's NAV pass (2026-11-20). A job whose time passes during the startup work now
    # runs as soon as that work ends: run_pending runs any job that is due or overdue.
    _register_scheduled_jobs(schedule)

    # 1. Startup catch-up: if the machine was off overnight, the missed full refresh (or just
    # the missed NAVs) runs now rather than waiting for the next midnight.
    # Both skipped while Dagster owns the schedule: its catch-up sensor runs as soon as its
    # daemon starts, which is when the machine wakes too.
    ran = None
    owns = False
    try:
        time.sleep(3)  # Brief delay to allow initial app load before launching catch-up
        owns = api_owns_schedule("Startup catch-up")
        if owns:
            ran = catch_up("startup")
    except Exception as e:
        logger.error(f"Startup catch-up error: {e}")

    # 1b. This month's official TER on start, unless the catch-up's full refresh has just
    # fetched it or one was fetched in the last few hours (see startup_ter_due).
    if owns and ran != "full" and startup_ter_due(jobs._load_last_jobs()):
        try:
            jobs.run_sync_job("ter", "startup", jobs._ter_body)
        except Exception as e:
            logger.error(f"Startup TER sync error: {e}")

    while True:
        try:
            schedule.run_pending()
        except Exception as loop_err:
            logger.error(f"Error during schedule.run_pending(): {loop_err}")
        time.sleep(30)


_SYNC_DAEMON_THREAD = None
_SYNC_DAEMON_LOCK = threading.Lock()


def ensure_sync_daemon_running():
    """
    Idempotent thread starter. Ensures the background sync daemon is active,
    regardless of which page/request accesses the app first.

    GATED behind settings.enable_sync_daemon (default True) -- see
    app/core/config.py. This backend is the sole writer of its PostgreSQL
    database (see app/db/connection.py), so the flag is an explicit off-switch
    for e.g. a read-only exploration session, not a cross-process safety guard.
    """
    global _SYNC_DAEMON_THREAD
    if not settings.enable_sync_daemon:
        logger.info("Sync daemon NOT started: ENABLE_SYNC_DAEMON is false.")
        return
    with _SYNC_DAEMON_LOCK:
        if _SYNC_DAEMON_THREAD is None or not _SYNC_DAEMON_THREAD.is_alive():
            _SYNC_DAEMON_THREAD = threading.Thread(
                target=run_scheduled_sync_daemon,
                name="AMFI_Sync_Daemon",
                daemon=True
            )
            _SYNC_DAEMON_THREAD.start()
            logger.info("AMFI scheduled sync daemon thread started successfully.")
