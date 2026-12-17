"""What the API needs from Dagster, over its GraphQL API: the NAV and TER histories' coverage
and running backfills for Data Management, and launching runs (a backfill of the missing days
or months, and the page's sync buttons once Dagster owns the schedule).

Plain HTTP, so the API does not depend on the dagster package. Every call is bounded by a
short timeout and raises DagsterUnavailable when Dagster is down or answers with an error:
the page then says so, and nothing else in the API depends on it.
"""

import datetime
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.sync import ter_history
from app.sync.nav_history import NAV_HISTORY_START, settled_through

logger = logging.getLogger(__name__)

LOCATION = "myfinonce"
REPOSITORY = "__repository__"
NAV_HISTORY_ASSET = "nav_history"
NAV_HISTORY_JOB = "nav_history_day"
NAV_HISTORY_PARTITION_SET = f"{NAV_HISTORY_JOB}_partition_set"
TER_HISTORY_ASSET = "ter_history"
TER_HISTORY_JOB = "ter_history_month"
TER_HISTORY_PARTITION_SET = f"{TER_HISTORY_JOB}_partition_set"
#: The page's sync buttons, as Dagster jobs: (job, its one op). The op takes SyncConfig.
SYNC_JOBS: Dict[str, Tuple[str, str]] = {
    "full": ("full_refresh", "full_refresh_op"),
    "nav": ("nav_sync", "nav_sync_op"),
    "ter": ("ter_sync", "ter_sync_op"),
    "catchup": ("catch_up", "catch_up_op"),
}
REBUILD_JOB = "rebuild_performance_table"
_ACTIVE = ["QUEUED", "NOT_STARTED", "STARTING", "STARTED"]
#: The partitions' calendar (the asset's DailyPartitionsDefinition is in IST).
_IST = ZoneInfo("Asia/Kolkata")
_TIMEOUT_SECONDS = 10.0


class DagsterUnavailable(RuntimeError):
    """Dagster could not be reached, or refused the request; the message says which."""


class DagsterBusy(RuntimeError):
    """What was asked for is already running in Dagster; the message names it."""


def _gql(query: str, variables: Optional[Dict[str, Any]] = None, timeout: float = _TIMEOUT_SECONDS) -> Dict[str, Any]:
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(settings.dagster_graphql_url, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.load(resp)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise DagsterUnavailable(f"Dagster did not answer ({e}).") from e
    if payload.get("errors"):
        raise DagsterUnavailable(f"Dagster refused the query: {payload['errors'][0].get('message')}")
    return payload["data"]


def ui_url(path: str = "") -> str:
    """A link into Dagster's UI, as the browser reaches it."""
    return settings.dagster_ui_url.rstrip("/") + path


def _days(start: datetime.date, end: datetime.date) -> Iterable[datetime.date]:
    for i in range((end - start).days + 1):
        yield start + datetime.timedelta(days=i)


def _as_ranges(days: List[datetime.date]) -> List[Dict[str, Any]]:
    """Sorted days as runs of consecutive days: [{start, end, days}]."""
    out: List[Dict[str, Any]] = []
    for d in days:
        if out and (d - datetime.date.fromisoformat(out[-1]["end"])).days == 1:
            out[-1]["end"] = d.isoformat()
            out[-1]["days"] += 1
        else:
            out.append({"start": d.isoformat(), "end": d.isoformat(), "days": 1})
    return out


_STATUS_QUERY = """
query NavHistory($asset: [AssetKeyInput!]) {
  assetNodes(assetKeys: $asset) {
    assetPartitionStatuses { ... on TimePartitionStatuses { ranges { status startKey endKey } } }
  }
  partitionBackfillsOrError(limit: 10) {
    ... on PartitionBackfills { results {
      id status title timestamp endTimestamp numPartitions partitionSetName
      partitionStatusCounts { runStatus count }
    } }
  }
}
"""


def _day_states(ranges: List[Dict[str, str]]) -> Dict[datetime.date, str]:
    states: Dict[datetime.date, str] = {}
    for r in ranges:
        for d in _days(datetime.date.fromisoformat(r["startKey"]), datetime.date.fromisoformat(r["endKey"])):
            states[d] = r["status"]
    return states


def _backfill_view(b: Dict[str, Any], unit: str = "days") -> Dict[str, Any]:
    counts = {c["runStatus"]: c["count"] for c in (b.get("partitionStatusCounts") or [])}
    return {
        "id": b["id"],
        "title": b.get("title"),
        "status": b["status"],
        "started_at": b.get("timestamp"),
        "finished_at": b.get("endTimestamp"),
        # Partitions (days or months), not runs: Dagster counts each partition of a batch
        # with its run's status.
        unit: b.get("numPartitions") or 0,
        "done": counts.get("SUCCESS", 0),
        "running": counts.get("STARTED", 0) + counts.get("STARTING", 0),
        "queued": counts.get("QUEUED", 0) + counts.get("NOT_STARTED", 0),
        "failed": counts.get("FAILURE", 0) + counts.get("CANCELED", 0),
        "url": ui_url(f"/runs/b/{b['id']}"),
    }


def nav_history_status(today: Optional[datetime.date] = None) -> Dict[str, Any]:
    """The NAV history as Dagster knows it, one day per partition since NAV_HISTORY_START:
    how many days are stored, being fetched, failed or missing; the days still too recent to
    be settled (the 06:00 schedule takes each one 3 days on); and the newest backfill."""
    data = _gql(_STATUS_QUERY, {"asset": [{"path": [NAV_HISTORY_ASSET]}]})
    nodes = data.get("assetNodes") or []
    ranges = ((nodes[0].get("assetPartitionStatuses") or {}).get("ranges") or []) if nodes else []
    states = _day_states(ranges)
    settled = settled_through(today or datetime.datetime.now(_IST).date())
    counts = {"stored": 0, "fetching": 0, "failed": 0, "missing": 0}
    failed: List[datetime.date] = []
    missing: List[datetime.date] = []
    for d in _days(NAV_HISTORY_START, settled):
        state = states.get(d)
        if state == "MATERIALIZED":
            counts["stored"] += 1
        elif state == "MATERIALIZING":
            counts["fetching"] += 1
        elif state == "FAILED":
            counts["failed"] += 1
            failed.append(d)
        else:
            counts["missing"] += 1
            missing.append(d)
    backfills = [b for b in (data.get("partitionBackfillsOrError") or {}).get("results") or []
                 if b.get("partitionSetName") in (NAV_HISTORY_PARTITION_SET, None)]
    running = next((b for b in backfills if b["status"] == "REQUESTED"), None)
    return {
        "first_day": NAV_HISTORY_START.isoformat(),
        "settled_through": settled.isoformat(),
        "total_days": (settled - NAV_HISTORY_START).days + 1,
        **counts,
        # Newest first, as the page lists them; a long outage's worth is still a short list.
        "failed_ranges": list(reversed(_as_ranges(failed))),
        "missing_ranges": list(reversed(_as_ranges(missing))),
        "backfill": _backfill_view(running) if running else None,
        "last_backfill": _backfill_view(backfills[0]) if backfills and not running else None,
        "links": {
            "partitions": ui_url(f"/assets/{NAV_HISTORY_ASSET}?view=partitions"),
            "job": ui_url(f"/locations/{LOCATION}/jobs/{NAV_HISTORY_JOB}"),
            "backfills": ui_url("/overview/backfills"),
            "runs": ui_url("/runs"),
        },
    }


_LAUNCH_BACKFILL = """
mutation Fill($params: LaunchBackfillParams!) {
  launchPartitionBackfill(backfillParams: $params) {
    __typename
    ... on LaunchBackfillSuccess { backfillId }
    ... on PythonError { message }
    ... on InvalidSubsetError { message }
    ... on PartitionSetNotFoundError { message }
    ... on UnauthorizedError { message }
  }
}
"""


def launch_missing_days(today: Optional[datetime.date] = None) -> Dict[str, Any]:
    """Starts a backfill of every settled day not stored (missing or failed), launched from
    the nav_history_day job so its runs carry the job's name on the Overview timeline, in the
    asset's 15-day batches. Refused while one is running: it already covers those days, or
    will once it gets to them. Returns {"days": 0} when there is nothing to fetch."""
    status = nav_history_status(today)
    if status["backfill"]:
        raise DagsterBusy(f"A NAV-history backfill is already running ({status['backfill']['done']:,} of "
                          f"{status['backfill']['days']:,} days done).")
    days = [d for r in status["failed_ranges"] + status["missing_ranges"]
            for d in _days(datetime.date.fromisoformat(r["start"]), datetime.date.fromisoformat(r["end"]))]
    if not days:
        return {"days": 0, "backfill_id": None, "url": None}
    params = {
        "selector": {"partitionSetName": NAV_HISTORY_PARTITION_SET,
                     "repositorySelector": {"repositoryName": REPOSITORY, "repositoryLocationName": LOCATION}},
        "partitionNames": sorted(d.isoformat() for d in days),
        "title": f"NAV history: {len(days):,} missing day{'s' if len(days) != 1 else ''}",
        "description": "Started from Data Management: every settled day not stored.",
        "fromFailure": False,
    }
    result = _gql(_LAUNCH_BACKFILL, {"params": params}, timeout=60)["launchPartitionBackfill"]
    if result["__typename"] != "LaunchBackfillSuccess":
        raise DagsterUnavailable(f"Dagster did not start the backfill: {result.get('message') or result['__typename']}")
    return {"days": len(days), "backfill_id": result["backfillId"], "url": ui_url(f"/runs/b/{result['backfillId']}")}


def ter_history_status(today: Optional[datetime.date] = None) -> Dict[str, Any]:
    """The TER history as Dagster knows it, one month per partition since June 2018: how many
    months are stored, being fetched, failed or missing, through the last settled month (the
    schedule on the 4th takes each one once the nightly TER sync stops re-fetching it); and
    the newest backfill."""
    data = _gql(_STATUS_QUERY, {"asset": [{"path": [TER_HISTORY_ASSET]}]})
    nodes = data.get("assetNodes") or []
    ranges = ((nodes[0].get("assetPartitionStatuses") or {}).get("ranges") or []) if nodes else []
    states: Dict[datetime.date, str] = {}
    for r in ranges:
        for m in ter_history.months(datetime.date.fromisoformat(r["startKey"]),
                                    datetime.date.fromisoformat(r["endKey"])):
            states[m] = r["status"]
    settled = ter_history.settled_through(today or datetime.datetime.now(_IST).date())
    counts = {"stored": 0, "fetching": 0, "failed": 0, "missing": 0}
    failed: List[datetime.date] = []
    missing: List[datetime.date] = []
    every = list(ter_history.months(ter_history.TER_HISTORY_START, settled))
    for m in every:
        state = states.get(m)
        if state == "MATERIALIZED":
            counts["stored"] += 1
        elif state == "MATERIALIZING":
            counts["fetching"] += 1
        elif state == "FAILED":
            counts["failed"] += 1
            failed.append(m)
        else:
            counts["missing"] += 1
            missing.append(m)
    backfills = [b for b in (data.get("partitionBackfillsOrError") or {}).get("results") or []
                 if b.get("partitionSetName") == TER_HISTORY_PARTITION_SET]
    running = next((b for b in backfills if b["status"] == "REQUESTED"), None)
    return {
        "first_month": ter_history.TER_HISTORY_START.isoformat(),
        "settled_through": settled.isoformat(),
        "total_months": len(every),
        **counts,
        # Newest first, as the page lists them.
        "failed_ranges": list(reversed(ter_history.month_ranges(failed))),
        "missing_ranges": list(reversed(ter_history.month_ranges(missing))),
        "backfill": _backfill_view(running, "months") if running else None,
        "last_backfill": _backfill_view(backfills[0], "months") if backfills and not running else None,
        "links": {
            "partitions": ui_url(f"/assets/{TER_HISTORY_ASSET}?view=partitions"),
            "job": ui_url(f"/locations/{LOCATION}/jobs/{TER_HISTORY_JOB}"),
        },
    }


def launch_missing_months(today: Optional[datetime.date] = None) -> Dict[str, Any]:
    """Starts a backfill of every settled month not stored (missing or failed), one month per
    run, launched from the ter_history_month job so its runs carry the job's name and its
    writes tag. Refused while one is running. Returns {"months": 0} when there is nothing to
    fetch."""
    status = ter_history_status(today)
    if status["backfill"]:
        raise DagsterBusy(f"A TER-history backfill is already running ({status['backfill']['done']:,} of "
                          f"{status['backfill']['months']:,} months done).")
    wanted = [m for r in status["failed_ranges"] + status["missing_ranges"]
              for m in ter_history.months(datetime.date.fromisoformat(r["start"]),
                                          datetime.date.fromisoformat(r["end"]))]
    if not wanted:
        return {"months": 0, "backfill_id": None, "url": None}
    params = {
        "selector": {"partitionSetName": TER_HISTORY_PARTITION_SET,
                     "repositorySelector": {"repositoryName": REPOSITORY, "repositoryLocationName": LOCATION}},
        "partitionNames": sorted(m.isoformat() for m in wanted),
        "title": f"TER history: {len(wanted):,} missing month{'s' if len(wanted) != 1 else ''}",
        "description": "Started from Data Management: every settled month not stored.",
        "fromFailure": False,
    }
    result = _gql(_LAUNCH_BACKFILL, {"params": params}, timeout=60)["launchPartitionBackfill"]
    if result["__typename"] != "LaunchBackfillSuccess":
        raise DagsterUnavailable(f"Dagster did not start the backfill: {result.get('message') or result['__typename']}")
    return {"months": len(wanted), "backfill_id": result["backfillId"],
            "url": ui_url(f"/runs/b/{result['backfillId']}")}


def ter_history_writing() -> bool:
    """Whether a TER-history month is queued or running in Dagster, or a backfill of them is
    under way: TER is being written outside the API. Raises DagsterUnavailable."""
    if _runs_of([TER_HISTORY_JOB]):
        return True
    data = _gql("query { partitionBackfillsOrError(status: REQUESTED, limit: 5) "
                "{ ... on PartitionBackfills { results { partitionSetName } } } }")
    return any(b.get("partitionSetName") == TER_HISTORY_PARTITION_SET
               for b in (data.get("partitionBackfillsOrError") or {}).get("results") or [])


_ACTIVE_RUNS = """
query Active($filter: RunsFilter) {
  runsOrError(filter: $filter, limit: 5) { ... on Runs { results { runId jobName status } } }
}
"""
_LAUNCH_RUN = """
mutation Launch($params: ExecutionParams!) {
  launchRun(executionParams: $params) {
    __typename
    ... on LaunchRunSuccess { run { runId } }
    ... on PythonError { message }
    ... on RunConfigValidationInvalid { errors { message } }
    ... on InvalidSubsetError { message }
    ... on PipelineNotFoundError { message }
    ... on RunConflict { message }
    ... on UnauthorizedError { message }
  }
}
"""


def launch_job(job_name: str, run_config: Optional[Dict[str, Any]] = None,
               busy_if_running: Optional[List[str]] = None) -> Dict[str, Any]:
    """Launches one run of a job; it queues like any other (the writes tag keeps two writers
    of the same data apart). Refused while a run of any job in `busy_if_running` is queued or
    running, so a second click does not queue a second refresh behind the first."""
    if busy_if_running:
        running = _runs_of(busy_if_running)
        if running:
            raise DagsterBusy(f"{running[0]['jobName']} is already {running[0]['status'].lower()} in Dagster.")
    params = {
        "selector": {"repositoryLocationName": LOCATION, "repositoryName": REPOSITORY, "jobName": job_name},
        "runConfigData": run_config or {},
        "executionMetadata": {"tags": [{"key": "myfinonce/launched_from", "value": "data-management"}]},
    }
    result = _gql(_LAUNCH_RUN, {"params": params}, timeout=30)["launchRun"]
    if result["__typename"] != "LaunchRunSuccess":
        detail = result.get("message") or "; ".join(e["message"] for e in result.get("errors") or []) or result["__typename"]
        raise DagsterUnavailable(f"Dagster did not start {job_name}: {detail}")
    run_id = result["run"]["runId"]
    return {"run_id": run_id, "url": ui_url(f"/runs/{run_id}")}


def _runs_of(job_names: List[str]) -> List[Dict[str, Any]]:
    """Queued or running runs of these jobs, newest first (one query per job, as Dagster's
    run filter takes one job name)."""
    found: List[Dict[str, Any]] = []
    for name in job_names:
        data = _gql(_ACTIVE_RUNS, {"filter": {"pipelineName": name, "statuses": _ACTIVE}})
        found += (data.get("runsOrError") or {}).get("results") or []
    return found


def launch_sync(kind: str) -> Dict[str, Any]:
    """The page's sync button for `kind`, as a Dagster run (once Dagster owns the schedule,
    so manual and scheduled runs share one history)."""
    job, op = SYNC_JOBS[kind]
    return launch_job(job, {"ops": {op: {"config": {"trigger": "manual", "variant": "standard"}}}},
                      busy_if_running=[j for j, _ in SYNC_JOBS.values()] + [REBUILD_JOB])


# --- Whether a history backfill is running, for every page's "figures are updating" ---
# /api/meta is read by every page, so this is cached and never raises.

_BACKFILL_CACHE_SECONDS = 30.0
_backfill_cache: Dict[str, Any] = {"at": 0.0, "running": False}
_backfill_cache_lock = threading.Lock()


def history_backfill_running() -> bool:
    """A NAV- or TER-history backfill is under way (cached for 30 s; False when Dagster is down)."""
    with _backfill_cache_lock:
        if time.monotonic() - _backfill_cache["at"] < _BACKFILL_CACHE_SECONDS:
            return bool(_backfill_cache["running"])
    running = False
    try:
        data = _gql("query { partitionBackfillsOrError(status: REQUESTED, limit: 5) "
                    "{ ... on PartitionBackfills { results { partitionSetName } } } }", timeout=3)
        results = (data.get("partitionBackfillsOrError") or {}).get("results") or []
        running = any(b.get("partitionSetName") in (NAV_HISTORY_PARTITION_SET, TER_HISTORY_PARTITION_SET, None)
                      for b in results)
    except DagsterUnavailable:
        running = False
    with _backfill_cache_lock:
        _backfill_cache.update(at=time.monotonic(), running=running)
    return running
