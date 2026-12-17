"""The sync job tracker, and the jobs it runs. Split out of amfi_sync, which keeps the sync
work itself (NAVs, TER, the re-check, splits, plans, backfills); app/sync/scheduler decides
when each job runs.

Every sync -- the 00:05 full refresh, the 10:30 and 23:30 NAV passes, the hourly and startup catch-up,
and each button on the Data Management page -- runs as a "sync job" through this one
tracker. That gives three things the scheduled runs used to lack:

* Visibility: what is running, why (its trigger) and which step it is on, for the Data
  Management page and the top bar of every fund page. The 00:05 refresh used to call
  sync_all() directly, bypassing the state the page watched, so it ran unseen.
* One at a time: a job that finds another running does not start. The button used to be
  able to start a second full refresh on top of the scheduled one -- safe (writes queue
  on WRITE_LOCK) but every step done twice.
* Memory across restarts: each kind's last run is kept in sync_meta, where the in-process
  sync histories reset with every container start.

Across processes: the same jobs also run in Dagster, each run in a container of its own
(app/orchestration/sync_jobs.py). So "one at a time" and "what is running" cannot live only
in this process's memory. A claim also takes a Postgres advisory lock (SYNC_JOB_LOCK_KEY) on
a connection held for the job's length, so a job in any process blocks one in any other,
and a process that dies mid-job loses the connection and with it the claim. The running
job's state is published to sync_meta (CURRENT_JOB_META_KEY) on every step, and another
process shows it -- but only while the lock is actually held, so a dead job's last state is
never shown as running.

The two historical backfills keep their own trackers: they are resumable multi-hour
jobs with chunk progress, and a catch-up must still be able to run beside one.
"""

import datetime
import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import psycopg

from app import amfi_sync
from app.db import connection
from app.db import queries as db
from app.sync import staleness

logger = logging.getLogger("amfi_sync")


SYNC_JOB_KINDS: Dict[str, str] = {
    "full": "Full refresh",
    "nav": "NAV sync",
    "ter": "TER sync",
    "catchup": "Catch-up",
}
_SYNC_JOB_LOCK = threading.Lock()
#: `step_started_at` is when the current step began. `last_progress_at` is when the job last
#: moved: a new step, or a step reporting how far it has got (`step_detail`, e.g. "Nov 2026:
#: 52 of 148 pages fetched"). The page judges a stall by the latter. Judged by the step's
#: start, a TER download still fetching pages read as "no progress for 81 min" (2026-11-20).
SYNC_JOB_STATE: Dict[str, Any] = {"is_running": False, "kind": None, "trigger": None, "step": "", "started_at": None,
                                  "step_started_at": None, "step_detail": "", "last_progress_at": None}
SYNC_JOB_META_PREFIX = "sync_job_last:"

#: The advisory-lock key a running sync job holds, in whichever process it runs. Fixed:
#: every version of the code, in every container, must take the same one.
SYNC_JOB_LOCK_KEY = 7_204_311_002
#: The sync_meta row describing the job running now, wherever it runs.
CURRENT_JOB_META_KEY = "sync_job_current"
#: Where this process runs, shown with a job running elsewhere. docker-compose.yml sets
#: MYFINONCE_PROCESS=dagster on the Dagster containers, and dagster.yaml passes it to runs.
_WHERE = os.environ.get("MYFINONCE_PROCESS", "api")
#: The connection holding the cross-process claim while this process runs a job.
_CLAIM_CONN: Optional[psycopg.Connection] = None


def _take_cross_process_claim() -> Optional[bool]:
    """Takes the advisory lock on a connection of its own. True when taken, False when a job
    in another process holds it, None when the database could not be asked (logged) -- the
    in-process claim then stands alone, as it always did; the job's own writes will fail."""
    global _CLAIM_CONN
    try:
        conn = psycopg.connect(connection.DATABASE_URL, autocommit=True, application_name="myfinonce-sync-job")
    except Exception as e:
        logger.warning(f"Could not take the cross-process job claim: {e}")
        return None
    try:
        got = conn.execute("SELECT pg_try_advisory_lock(%s)", (SYNC_JOB_LOCK_KEY,)).fetchone()[0]
    except Exception as e:
        conn.close()
        logger.warning(f"Could not take the cross-process job claim: {e}")
        return None
    if not got:
        conn.close()
        return False
    _CLAIM_CONN = conn
    return True


def _drop_cross_process_claim() -> None:
    global _CLAIM_CONN
    conn, _CLAIM_CONN = _CLAIM_CONN, None
    if conn is None:
        return
    try:
        conn.execute("SELECT pg_advisory_unlock(%s)", (SYNC_JOB_LOCK_KEY,))
    except Exception:
        pass  # closing the connection releases it anyway
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _publish(state: Dict[str, Any]) -> None:
    """Writes the running job's state where other processes read it. Best effort: a page
    elsewhere showing a step late is no reason to disturb the job."""
    try:
        db.set_sync_meta_value(CURRENT_JOB_META_KEY, json.dumps({**state, "where": _WHERE}, default=str))
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Could not publish the running job's state: {e}")


def _claim_held_anywhere() -> bool:
    """Whether some process holds the job claim. Read from pg_locks, so it holds nothing."""
    con = connection.get_connection()
    try:
        return bool(con.execute(
            """SELECT EXISTS (SELECT 1 FROM pg_locks
                              WHERE locktype = 'advisory' AND granted
                                AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                                AND classid = (%s::bigint >> 32)::oid
                                AND objid = (%s::bigint & 4294967295)::oid
                                AND objsubid = 1)""",
            (SYNC_JOB_LOCK_KEY, SYNC_JOB_LOCK_KEY)).fetchone()[0])
    finally:
        con.close()


def _running_elsewhere() -> Optional[Dict[str, Any]]:
    """The job another process is running, as it last published itself, or None. Its record
    counts only while the claim is held: a process that died mid-job left its last state
    behind, and the released lock is what says so."""
    try:
        raw = db.get_sync_meta_values([CURRENT_JOB_META_KEY]).get(CURRENT_JOB_META_KEY)
        state = json.loads(raw) if raw else None
        if not state or not state.get("is_running"):
            return None
        return state if _claim_held_anywhere() else None
    except Exception as e:  # noqa: BLE001 -- the page then just shows nothing running
        logger.debug(f"Could not read the job running elsewhere: {e}")
        return None


def _current_state() -> Dict[str, Any]:
    """The running job: this process's, or else one running in another process."""
    with _SYNC_JOB_LOCK:
        local = dict(SYNC_JOB_STATE)
    if local["is_running"]:
        return local
    return _running_elsewhere() or local


def _load_last_jobs(strict: bool = False) -> Dict[str, Optional[Dict[str, Any]]]:
    """Every kind's last run. `strict` raises on a read error instead of reporting "never
    run" -- catch_up() passes it, so one failed query cannot start a spurious full refresh."""
    keys = [SYNC_JOB_META_PREFIX + k for k in SYNC_JOB_KINDS]
    raw = db.get_sync_meta_values(keys, strict=strict)
    out: Dict[str, Optional[Dict[str, Any]]] = {}
    for kind in SYNC_JOB_KINDS:
        value = raw.get(SYNC_JOB_META_PREFIX + kind)
        try:
            out[kind] = json.loads(value) if value else None
        except (TypeError, ValueError):
            out[kind] = None
    return out


def get_sync_job_status() -> Dict[str, Any]:
    """The job running now (in any process), if any, and the last completed run of each kind."""
    current = _current_state()
    current["label"] = SYNC_JOB_KINDS.get(current["kind"]) if current["kind"] else None
    current["last"] = _load_last_jobs()
    return current


def current_sync_activity() -> Optional[Dict[str, Any]]:
    """What the top bar says while data is updating: the running job, in any process, else None."""
    s = _current_state()
    if not s["is_running"]:
        return None
    return {"kind": s["kind"], "label": SYNC_JOB_KINDS.get(s["kind"]), "trigger": s["trigger"],
            "step": s["step"], "started_at": s["started_at"], "step_started_at": s.get("step_started_at"),
            "where": s.get("where", _WHERE)}


def _busy_label(state: Dict[str, Any], where: Optional[str] = None) -> str:
    label = f"{SYNC_JOB_KINDS.get(state.get('kind'), 'A sync')} ({state.get('trigger')})"
    return f"{label}, in Dagster" if where == "dagster" and _WHERE != "dagster" else label


def _claim_sync_job(kind: str, trigger: str) -> Optional[str]:
    """Marks `kind` as running, here and for every other process. Returns None on success,
    else the label of what is running (here or elsewhere)."""
    with _SYNC_JOB_LOCK:
        if SYNC_JOB_STATE["is_running"]:
            return _busy_label(SYNC_JOB_STATE)
        if _take_cross_process_claim() is False:
            elsewhere = _running_elsewhere() or {}
            return _busy_label(elsewhere, elsewhere.get("where")) if elsewhere else "A sync in another process"
        now = time.time()
        SYNC_JOB_STATE.update({"is_running": True, "kind": kind, "trigger": trigger, "step": "Starting",
                               "step_started_at": now, "step_detail": "", "last_progress_at": now,
                               "started_at": now})
        snapshot = dict(SYNC_JOB_STATE)
    _publish(snapshot)
    return None


def _job_message(kind: str, result: Dict[str, Any]) -> str:
    if result.get("message"):
        return str(result["message"])
    if kind == "full":
        nav = (result.get("nav") or {}).get("message") or ""
        ter = (result.get("ter") or {}).get("message") or ""
        return " | ".join(p for p in (f"NAV: {nav}" if nav else "", f"TER: {ter}" if ter else "") if p)
    return ""


def _warm_pages(step: Any, version_before: int, market_before: Any) -> None:
    """When the job changed data (which cleared every cache), recomputes the heaviest page
    queries before the job ends: the pages refetch once no job is running. See services/warm."""
    from app.db.connection import get_data_version
    from app.services import warm

    try:
        if get_data_version() == version_before or not warm.pending():
            return
        step("Preparing the pages")
        logger.info(f"Warmed {warm.rewarm(market_before)} page queries after the sync.")
    except Exception:  # noqa: BLE001 -- the pages compute on demand instead
        logger.exception("Warming the pages after the sync failed")


def _execute_sync_job(kind: str, trigger: str, body: Any, warm_pages: Optional[bool] = None) -> Dict[str, Any]:
    """Runs a claimed job, records its outcome durably, and always releases the claim.
    Warms the pages only in the process that serves them (see run_sync_job)."""
    if warm_pages is None:
        warm_pages = _WHERE == "api"
    started = time.time()
    # How long each step took, kept in the record: the only per-step timings there were
    # log lines, which go with the container.
    timings: List[Dict[str, Any]] = []

    def close_step(now: float) -> None:
        name, began = SYNC_JOB_STATE["step"], SYNC_JOB_STATE["step_started_at"]
        if name and name != "Starting" and began:
            timings.append({"step": name, "seconds": round(now - began, 1)})

    def step(name: str, detail: str = "") -> None:
        """Starts step `name`; called again with the same name, reports how far it has got
        (`detail`). The step keeps its start time and only the progress time moves."""
        with _SYNC_JOB_LOCK:
            now = time.time()
            changed = name != SYNC_JOB_STATE["step"]
            if changed:
                close_step(now)
                SYNC_JOB_STATE["step_started_at"] = now
            SYNC_JOB_STATE.update({"step": name, "step_detail": detail, "last_progress_at": now})
            snapshot = dict(SYNC_JOB_STATE)
            done = timings[-1] if changed and timings else None
        _publish(snapshot)
        # One line per step, so a run's log in Dagster shows where it is while it runs, not
        # only the summary at its end (dagster.yaml routes this logger into the run's log).
        if changed:
            took = f" ({done['step']} took {done['seconds']:.0f}s)" if done else ""
            logger.info(f"{SYNC_JOB_KINDS.get(kind, kind)}: {name}{took}")

    from app.db.connection import get_data_version
    from app.services import warm

    version_before = get_data_version()
    market_before = warm.market_date_before() if warm_pages else None
    try:
        result = body(trigger, step) or {}
    except Exception as e:  # noqa: BLE001 -- a worker must never die silently or hold the claim
        logger.exception(f"{SYNC_JOB_KINDS.get(kind, kind)} ({trigger}) failed")
        result = {"ok": False, "message": str(e)}
    if warm_pages:
        _warm_pages(step, version_before, market_before)
    finished = time.time()
    with _SYNC_JOB_LOCK:
        close_step(finished)
    record = {
        "kind": kind, "trigger": trigger, "ok": bool(result.get("ok")), "message": _job_message(kind, result),
        "started_at": started, "finished_at": finished, "elapsed_seconds": round(finished - started, 1),
        "steps": timings, "result": result,
    }
    try:
        db.set_sync_meta_value(SYNC_JOB_META_PREFIX + kind, json.dumps(record, default=str))
    except Exception:  # noqa: BLE001 -- losing the record must not lose the run
        logger.exception("Could not store the sync job record")
    with _SYNC_JOB_LOCK:
        SYNC_JOB_STATE.update({"is_running": False, "kind": None, "trigger": None, "step": "", "started_at": None,
                               "step_started_at": None, "step_detail": "", "last_progress_at": None})
        idle = dict(SYNC_JOB_STATE)
    # The published state first, then the claim: a process that sees the claim free must not
    # then read this job's state as still running.
    _publish(idle)
    _drop_cross_process_claim()
    return result


def run_sync_job(kind: str, trigger: str, body: Any, warm_pages: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    """Runs a job in the calling thread (the scheduler's, or a Dagster run's). None if another
    job is running, here or in another process -- it is skipped, not queued: the running job
    is doing the same work or more. Pages are warmed only where they are served (the API;
    `warm_pages` overrides): after a Dagster run, the API warms its own when it sees the
    change (warm_after_outside_change)."""
    busy = _claim_sync_job(kind, trigger)
    if busy:
        logger.info(f"{SYNC_JOB_KINDS[kind]} ({trigger}) skipped: {busy} is already running.")
        return None
    return _execute_sync_job(kind, trigger, body, warm_pages=warm_pages)


def start_sync_job(kind: str, trigger: str = "manual") -> Tuple[bool, Optional[str]]:
    """Starts a job in a background thread for the page: the full chain takes minutes, which
    no proxy or browser holds a POST open for. (started, label of the job already running)."""
    body = _SYNC_JOB_BODIES[kind]
    busy = _claim_sync_job(kind, trigger)
    if busy:
        return False, busy

    def work() -> None:
        _execute_sync_job(kind, trigger, body)
        if kind == "full":
            _then_ter(trigger)  # see run_full_refresh

    threading.Thread(target=work, name=f"AMFI_{kind}_sync", daemon=True).start()
    return True, None


def _full_body(trigger: str, step: Any) -> Dict[str, Any]:
    return amfi_sync.sync_all(_trigger=trigger, progress=step)


def _nav_body(trigger: str, step: Any) -> Dict[str, Any]:
    step("Syncing today's NAVs")
    ok, msg = amfi_sync.sync_daily_nav(_trigger=trigger)
    return {"ok": ok, "message": msg}


#: The TER job's download step. The pages match this label (DateRangePicker): while a TER
#: job is still on it they take up data that landed before it, since the download changes
#: nothing they show. If the two ever disagree, pages just wait for the job's end again.
TER_STEP = "Syncing official TER"


def _ter_body(trigger: str, step: Any) -> Dict[str, Any]:
    from app.db.connection import get_data_version

    step(TER_STEP)
    version_before = get_data_version()
    ok, msg = amfi_sync.sync_official_ter(_trigger=trigger, progress=lambda detail: step(TER_STEP, detail))
    result: Dict[str, Any] = {"ok": ok, "message": msg}
    # Only when it stored something (each TER write bumps the data version). The pages read
    # expense ratios from the performance table, so a TER sync that did not rebuild it --
    # every one but the full refresh's, until TER became its own job -- left fresh figures
    # invisible until some later NAV sync rebuilt the table.
    if get_data_version() != version_before:
        step("Rebuilding the performance table")
        try:
            db.refresh_summary_table()
        except Exception as e:  # noqa: BLE001 -- the TER figures are stored; a rebuild comes again
            logger.exception("Summary rebuild after the TER sync failed")
            result["rebuild"] = {"ok": False, "reason": str(e)}
        step("Auditing the stored data")
        result["audit"] = amfi_sync._run_audit(trigger)
    return result


def _then_ter(trigger: str) -> None:
    """TER as its own job straight after a full refresh. Inside the chain, the TER download
    (17 of a full refresh's 19 minutes on 2026-11-20, hours on a slow portal day) held the
    new NAVs back from the pages, which saw the chain's one rebuild only at its end. Skipped
    when another job claimed the slot in between; the next start or night fetches TER.

    Also skipped, unless the refresh was started by hand, when a TER sync succeeded within
    the last few hours (the startup rule): on 2026-11-21 the 00:05 refresh was due again
    straight after a startup TER sync that had taken AMFI's throttled portal two hours."""
    from app.sync import scheduler  # it imports this module; imported here, not at load time

    if trigger != "manual" and not scheduler.startup_ter_due(_load_last_jobs()):
        logger.info(f"TER sync after the full refresh ({trigger}) skipped: one succeeded in the last few hours.")
        return
    result = run_sync_job("ter", trigger, _ter_body)
    if result is None:
        logger.info(f"TER sync after the full refresh ({trigger}) skipped: another job is running.")
        return
    # Said in the run's own log: the full refresh's run ends green once its NAVs land, so a
    # TER failure inside it was otherwise visible only on Data Management.
    message = _job_message("ter", result) or ("done" if result.get("ok") else "failed")
    if result.get("ok"):
        logger.info(f"TER sync after the full refresh: {message}")
    else:
        logger.warning(f"TER sync after the full refresh failed: {message} (the hourly catch-up retries it)")


def run_full_refresh(trigger: str, body: Any = None) -> Optional[Dict[str, Any]]:
    """The nightly chain as a job, then the TER sync as its own. None when another job was
    running, in which case neither ran."""
    result = run_sync_job("full", trigger, body or _full_body)
    if result is not None:
        _then_ter(trigger)
    return result


def _fill_note(filled: int, failed: List[str]) -> str:
    note = f" Filled {filled:,} NAVs for missed days." if filled else ""
    if failed:
        note += (f" Could not fill {', '.join(failed)}: AMFI's history report failed. The nightly "
                 f"30-day re-check and the NAV-history schedule fetch it again.")
    return note


def _catchup_body(trigger: str, step: Any) -> Dict[str, Any]:
    stale, current_max, expected = staleness.is_database_stale()
    filled, failed = amfi_sync._fill_missing_days(step, current_max, expected) if stale else (0, [])
    step("Syncing today's NAVs")
    # Days filled from before the recent split window still need their splits found.
    since = current_max - datetime.timedelta(days=7) if filled and current_max else None
    ok, msg = amfi_sync.sync_daily_nav(_trigger=trigger, split_scan_since=since)
    return {"ok": ok, "message": msg + _fill_note(filled, failed), "filled": filled, "fill_failed": failed}


def _catchup_full_body(trigger: str, step: Any) -> Dict[str, Any]:
    """A missed nightly refresh: fill missed days first, then the whole chain, so plan
    identification, TER, the NAV re-check and the audit are not skipped until tomorrow."""
    stale, current_max, expected = staleness.is_database_stale()
    filled, failed = amfi_sync._fill_missing_days(step, current_max, expected) if stale else (0, [])
    # Days filled from before the nightly split window still need their splits found.
    since = current_max - datetime.timedelta(days=7) if filled and current_max else None
    result = amfi_sync.sync_all(_trigger=trigger, progress=step, split_scan_since=since, stored_before=bool(filled))
    if filled:
        result["filled"] = filled
    if failed:
        # Not a failed run -- the NAVs and plans landed, and marking it failed would only
        # re-run the chain, which no longer sees the hole. Recorded so the page says it.
        result["fill_failed"] = failed
        if result.get("nav"):
            result["nav"]["message"] += _fill_note(0, failed)
    return result


_SYNC_JOB_BODIES: Dict[str, Any] = {"full": _full_body, "nav": _nav_body, "ter": _ter_body, "catchup": _catchup_body}


# --- In the API: warming the pages after a change made by another process -----------------

_WARM_WANTED = threading.Event()


def warm_after_outside_change(changed: bool) -> None:
    """Called on each tick of the API's data-version watcher. A sync in a Dagster run cannot
    warm the API's pages (its caches are its own), so the API does it: once it has seen data
    change elsewhere and no job is running anywhere -- warming mid-job would compute answers
    the rest of the job is about to change.

    The market date before the change is the newest end among the windows the pages asked
    for: their presets end at the market date (db/freshness.py), and none ends after it."""
    from app.services import warm

    if changed:
        _WARM_WANTED.set()
    if not _WARM_WANTED.is_set() or current_sync_activity() is not None:
        return
    _WARM_WANTED.clear()
    if not warm.pending():
        return
    try:
        logger.info(f"Warmed {warm.rewarm(warm.newest_window_end())} page queries after a sync in another process.")
    except Exception:  # noqa: BLE001 -- the pages compute on demand instead
        logger.exception("Warming the pages after an outside change failed")
