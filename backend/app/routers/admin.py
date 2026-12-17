"""Data Management's backend: the HTTP surface over the syncs (app/sync/jobs.py, or Dagster
once it owns the schedule), the NAV and TER histories as Dagster knows them
(app/services/dagster.py) and the data audit. Logs: Dagster keeps each run's; the API's own
go to `docker logs mf_backend`.
"""

import datetime
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict

from app import amfi_sync, auth, data_audit
from app.sync import jobs, ownership, staleness
from app.core.config import settings
from app.core.serialize import sanitize_floats
from app.db import coverage
from app.db import holdings as hdb
from app.db import queries as db
from app.schemas.admin import AuditRun
from app.services import dagster

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _require_admin(request: Request) -> None:
    auth.require_admin_token(request)


@router.get("/status")
def get_status() -> dict:
    """Everything the original page's 4 tabs need, fetched once -- mirrors the original
    page's own "shared data, fetched once up top" comment, just moved server-side."""
    stats = db.get_database_stats()
    stale, current_max, expected = staleness.is_database_stale()
    return sanitize_floats(
        {
            "stats": stats,
            "staleness": {"is_stale": stale, "current_max_date": current_max, "expected_date": expected},
            "sync_history": amfi_sync.get_sync_history(),
            "ter_sync_history": amfi_sync.get_ter_sync_history(),
            "cost_coverage": db.get_cost_data_coverage(),
            # The same coverage over schemes still publishing NAVs -- the figure that means
            # something; cost_coverage above divides by every scheme ever listed. Includes how
            # many have the expected trading day's NAV, the honest measure of freshness.
            "live_coverage": coverage.live_scheme_coverage(expected),
            # The sync job running now (full refresh, NAV, TER or catch-up, from any trigger)
            # and each kind's last run, which survives restarts.
            "sync_job": jobs.get_sync_job_status(),
            "ter_portal_url": amfi_sync.TER_PORTAL_PAGE_URL,
            "enable_sync_daemon": settings.enable_sync_daemon,
            # Which scheduler runs the scheduled jobs: "api" or "dagster" (sync/ownership.py).
            "schedule_owner": ownership.schedule_owner(),
            # Where the browser opens Dagster's UI, for the page's links into it.
            "dagster_ui_url": settings.dagster_ui_url,
            # Read last, after the queries above, so their time is not mistaken for skew. The
            # page measures the server's clock against the browser's with it: elapsed times and
            # "next run in" follow the server, whose clock also drives the schedule, and a
            # Docker VM clock that drifted while the computer slept is shown, not hidden.
            "server_time": time.time(),
        }
    )


class FactorProxyUpdate(BaseModel):
    # Reject unknown keys instead of ignoring them: pydantic drops extra fields by
    # default, so a typo'd proxy name used to be dropped silently and the request
    # answered {"success": true} having changed nothing -- and the guard below,
    # which exists to catch exactly that, could never see the key to reject it.
    model_config = ConfigDict(extra="forbid")

    factor_proxy_market: Optional[int] = None
    factor_proxy_market_fallback: Optional[int] = None
    factor_proxy_market_fallback_2: Optional[int] = None
    factor_proxy_momentum: Optional[int] = None


@router.get("/factor-proxies")
def get_factor_proxies() -> dict:
    from app.factor_model import DEFAULT_FACTOR_PROXIES, get_factor_proxies as _load
    return {"proxies": _load(), "defaults": DEFAULT_FACTOR_PROXIES}


@router.post("/factor-proxies")
def set_factor_proxies(req: FactorProxyUpdate, _auth: None = Depends(_require_admin)) -> dict:
    from app.factor_model import DEFAULT_FACTOR_PROXIES
    import app.factor_model as fm
    payload = req.model_dump(exclude_none=True)
    for key, val in payload.items():
        if key not in DEFAULT_FACTOR_PROXIES:
            raise HTTPException(status_code=422, detail=f"Unknown proxy key {key}")
        # A code with no scheme behind it is accepted happily by sync_meta and only
        # shows up later as "factor proxy funds lack NAV data" on the pages that use
        # it, with nothing pointing back at the typo that caused it.
        if not hdb.scheme_exists(int(val)):
            raise HTTPException(status_code=422, detail=f"No scheme with AMFI code {int(val)} for {key}")
        db.set_sync_meta_value(key, str(int(val)))
    # The factor panel built from the old proxies, and everything computed from it (factor
    # tilts, benchmarks), is cached; bump_data_version() drops all of it, the panel included
    # (factor_model registers it with cache.on_clear).
    from app.db.connection import bump_data_version
    bump_data_version()
    return {"success": True, "proxies": fm.get_factor_proxies()}


class ScheduleOwnerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner: str


@router.get("/sync/schedule-owner")
def get_schedule_owner() -> dict:
    return {"owner": ownership.schedule_owner(), "owners": list(ownership.OWNERS)}


@router.post("/sync/schedule-owner")
def set_schedule_owner(req: ScheduleOwnerUpdate, _auth: None = Depends(_require_admin)) -> dict:
    """Moves the scheduled jobs between the API's scheduler and Dagster's, both ways. Takes
    effect at each scheduler's next tick; a job already running finishes where it is."""
    if req.owner not in ownership.OWNERS:
        raise HTTPException(status_code=422, detail=f"owner must be one of {', '.join(ownership.OWNERS)}")
    ownership.set_schedule_owner(req.owner)
    return {"success": True, "owner": req.owner}


# --- Manual syncs: background jobs, like the scheduled ones. Each returns as soon as the job
# starts (a TER fetch alone can take minutes, longer than a proxy holds a POST open); progress
# and the outcome arrive through /status's sync_job block. Only one sync job runs at a time,
# whoever started it, so a button pressed during the nightly refresh gets a 409 naming it. ---


def _start_sync(kind: str, started_message: str) -> dict:
    """Runs where the scheduled jobs run: in the API, or, once Dagster owns the schedule, as a
    Dagster run, so manual and scheduled runs share one history there (the page follows either
    through sync_job, which says where it runs)."""
    if ownership.schedule_owner() == "dagster":
        activity = jobs.current_sync_activity()
        if activity:
            raise HTTPException(status_code=409, detail=f"{activity['label']} is already running; try again when it finishes.")
        return _launch_in_dagster(lambda: dagster.launch_sync(kind), started_message)
    started, busy = jobs.start_sync_job(kind, "manual")
    if not started:
        raise HTTPException(status_code=409, detail=f"{busy} is already running; try again when it finishes.")
    return {"success": True, "message": started_message}


def _launch_in_dagster(launch, started_message: str) -> dict:
    try:
        run = launch()
    except dagster.DagsterBusy as e:
        raise HTTPException(status_code=409, detail=f"{e} Try again when it finishes.")
    except dagster.DagsterUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    return {"success": True, "run_url": run["url"],
            "message": f"{started_message} It runs in Dagster and shows here once its container starts."}


@router.post("/sync/all")
def trigger_full_refresh(_auth: None = Depends(_require_admin)) -> dict:
    """NAVs -> plan/option resolution -> TER -> one summary rebuild, in that order because
    each step depends on the one before it."""
    return _start_sync("full", "Full refresh started.")


@router.get("/verify")
def verify() -> dict:
    """Reconciliation of what the database actually holds after a sync."""
    return sanitize_floats(amfi_sync.verify_sync())


@router.post("/audit", response_model=AuditRun)
def run_audit(_auth: None = Depends(_require_admin)) -> dict:
    """Row-level audit: names the rows that contradict themselves, where /verify only counts.

    Synchronous, unlike /sync/all: every check is an indexed read and the whole run takes
    a few seconds on the live database, well inside what a proxy holds a POST open for.
    Admin-gated although it only reads, because it writes the stored run history."""
    return sanitize_floats(data_audit.run_data_audit(trigger="manual"))


@router.get("/audit/latest", response_model=AuditRun)
def get_latest_audit() -> dict:
    return sanitize_floats(data_audit.latest_audit())


@router.post("/sync/daily")
def trigger_daily_sync(_auth: None = Depends(_require_admin)) -> dict:
    return _start_sync("nav", "NAV sync started.")


@router.post("/sync/ter")
def trigger_ter_sync(_auth: None = Depends(_require_admin)) -> dict:
    return _start_sync("ter", "TER sync started; it can take a few minutes.")


def _refuse_while_syncing(what: str) -> None:
    """Backfills and a manual rebuild wait for a running sync job: they rewrite the same
    tables, and running beside it only doubles the work (and, for a rebuild, publishes a
    half-synced state). Stopping a backfill is never refused."""
    activity = jobs.current_sync_activity()
    if activity:
        raise HTTPException(status_code=409, detail=f"{activity['label']} ({activity['trigger']}) is running; start the {what} when it finishes.")


def _refuse_while_ter_history_writes() -> None:
    """An undo puts back the newest TER write; beside a TER-history month being written in
    Dagster, "newest" would change under it. Allowed when Dagster cannot say: then nothing of
    its can be starting either, and a run already writing holds the write lock the undo takes."""
    try:
        writing = dagster.ter_history_writing()
    except dagster.DagsterUnavailable:
        return
    if writing:
        raise HTTPException(status_code=409, detail="TER history is being fetched in Dagster; undo when it finishes.")


@router.post("/recompute-summary")
def recompute_summary(_auth: None = Depends(_require_admin)) -> dict:
    _refuse_while_syncing("rebuild")
    if ownership.schedule_owner() == "dagster":
        return _launch_in_dagster(
            lambda: dagster.launch_job(dagster.REBUILD_JOB, busy_if_running=[dagster.REBUILD_JOB]),
            "Performance-table rebuild started.")
    stats = db.get_database_stats(force_refresh=True)
    db.refresh_summary_table()
    # The last two months, as a NAV sync does (seconds); the nightly refresh rebuilds all of it.
    index = amfi_sync.refresh_asset_class_index(since=(datetime.date.today().replace(day=1) - datetime.timedelta(days=1)).replace(day=1))
    return {"success": True, "message": f"Summary table recomputed and indexed across {stats['schemes_count']:,} schemes; "
                                        + ("asset-class index rebuilt for the last two months (all of it every night)." if index["ok"]
                                           else f"the asset-class index was not rebuilt ({index['reason']}).")}


# --- Unit splits: recorded in nav_split_events, applied by nav_adjusted, never written into NAVs ---


@router.get("/nav-splits")
def list_nav_splits(status: Optional[Literal["applied", "review", "rejected"]] = None,
                    limit: int = Query(500, ge=1, le=5000)) -> dict:
    """Every recorded split -- those awaiting a decision first -- with the two NAVs either
    side, so each can be checked against AMFI's own figures."""
    res = db.list_nav_split_events(status=status, limit=limit)
    for e in res["events"]:
        for k in ("split_date", "prev_nav_date", "detected_at", "decided_at"):
            v = e.get(k)
            e[k] = v.isoformat() if hasattr(v, "isoformat") else None
    return sanitize_floats(res)


class NavSplitDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scheme_code: int
    split_date: datetime.date
    status: Literal["applied", "rejected"]


@router.post("/nav-splits/decide")
def decide_nav_split(req: NavSplitDecision, _auth: None = Depends(_require_admin)) -> dict:
    """Applies or rejects one recorded split. Only nav_split_events changes; AMFI's NAVs stay
    as published. The performance table is rebuilt so every return reads the decision."""
    _refuse_while_syncing("split decision")
    if not db.decide_nav_split_event(req.scheme_code, req.split_date, req.status):
        raise HTTPException(status_code=404, detail=f"No recorded split for {req.scheme_code} on {req.split_date}.")
    db.refresh_summary_table()
    # A split changes only the month it falls in: every month before it is rescaled uniformly.
    amfi_sync.refresh_asset_class_index(since=req.split_date)
    return {"success": True, "message": f"Split for {req.scheme_code} on {req.split_date} marked {req.status}."}


# --- TER write log and undo (queries.write_ter_history journals every TER write) ---


@router.get("/ter/writes")
def list_ter_writes(limit: int = Query(20, ge=1, le=200)) -> dict:
    """The most recent TER writes: what each was asked to do, what the write guard measured
    (days added, corrected, left unrepeated, removed) and whether it can still be undone."""
    return sanitize_floats({"writes": db.list_ter_writes(limit)})


@router.post("/ter/undo-last-write")
def undo_last_ter_write(_auth: None = Depends(_require_admin)) -> dict:
    """Puts TER history and current TER back as they were before the most recent TER write.
    One write per call, newest first; refused while a sync or a TER-history month could be writing."""
    _refuse_while_syncing("undo")
    _refuse_while_ter_history_writes()
    result = db.undo_last_ter_write()
    if not result.get("undone"):
        raise HTTPException(status_code=409, detail=result.get("reason") or "Nothing to undo.")
    return {"success": True, **result}


# --- NAV history: one day per partition, fetched by Dagster (app/orchestration/nav_history.py) ---


@router.get("/nav-history")
def nav_history_status() -> dict:
    """How much of the NAV history since 2006 is stored, as Dagster knows it, and the running
    backfill. {"available": false, "reason": ...} when Dagster does not answer, so the rest of
    the page still loads."""
    try:
        return {"available": True, **dagster.nav_history_status()}
    except dagster.DagsterUnavailable as e:
        return {"available": False, "reason": str(e)}


@router.post("/nav-history/fill-missing")
def fill_missing_nav_history(_auth: None = Depends(_require_admin)) -> dict:
    """Starts a Dagster backfill of every settled day not stored, missing or failed. Refused
    while one is running."""
    try:
        launched = dagster.launch_missing_days()
    except dagster.DagsterBusy as e:
        raise HTTPException(status_code=409, detail=str(e))
    except dagster.DagsterUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    days = launched["days"]
    if not days:
        return {"success": True, "days": 0, "url": None, "message": "Every settled day is stored; nothing to fetch."}
    return {"success": True, "days": days, "url": launched["url"],
            "message": f"Fetching {days:,} day{'s' if days != 1 else ''} in Dagster."}


# --- TER history: one month per partition, fetched by Dagster (app/orchestration/ter_history.py) ---


@router.get("/ter-history")
def ter_history_status() -> dict:
    """How much of the TER history since June 2018 is stored, as Dagster knows it, and the
    running backfill. {"available": false, "reason": ...} when Dagster does not answer."""
    try:
        return {"available": True, **dagster.ter_history_status()}
    except dagster.DagsterUnavailable as e:
        return {"available": False, "reason": str(e)}


@router.post("/ter-history/fill-missing")
def fill_missing_ter_history(_auth: None = Depends(_require_admin)) -> dict:
    """Starts a Dagster backfill of every settled month not stored, missing or failed, one
    month at a time. Refused while one is running."""
    try:
        launched = dagster.launch_missing_months()
    except dagster.DagsterBusy as e:
        raise HTTPException(status_code=409, detail=str(e))
    except dagster.DagsterUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    n = launched["months"]
    if not n:
        return {"success": True, "months": 0, "url": None, "message": "Every settled month is stored; nothing to fetch."}
    return {"success": True, "months": n, "url": launched["url"],
            "message": f"Fetching {n:,} month{'s' if n != 1 else ''} of TER history in Dagster."}
