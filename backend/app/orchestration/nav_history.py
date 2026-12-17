"""NAV history as Dagster partitions: one asset, `nav_history`, one partition per day from
1 April 2006, each day one request to AMFI for every kind of scheme (app/sync/nav_history.py).

What runs by itself, once deployed:
- nav_history_recent (schedule, 06:00 IST): fetches the day that settled overnight (three
  days ago), so the history stays whole without anyone launching anything.
- nav_history_finalize_sensor (every 5 min): after NAV history has changed and every
  NAV-history run and backfill has finished, and nothing has changed for a quiet spell, runs
  nav_history_finalize: the unit-split repair and the asset-class index from the oldest
  changed day on, and the summary rebuild (which tells the API to drop its caches through
  the shared data version). Not for changes only to the last FINALIZE_SKIP_RECENT_DAYS: the
  nightly full refresh repairs and rebuilds those anyway.

Older history is fetched when asked: a backfill launched from the asset's page. A backfill
runs DAYS_PER_RUN days per run, in one container (BackfillPolicy.multi_run): a day's request
takes seconds, and a container per day would spend more time starting than fetching.

How many runs download at once: the pool `amfi_history` (dagster.yaml: concurrency > pools >
default_limit). Each run is its own container; one waiting for a slot stays queued and holds
no container. Storing takes db.WRITE_LOCK, so runs store one at a time.
"""

import datetime
import json
import time
import warnings
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from dagster import (
    AssetExecutionContext,
    AssetKey,
    AssetRecordsFilter,
    BackfillPolicy,
    BetaWarning,
    Config,
    DagsterRunStatus,
    DailyPartitionsDefinition,
    DefaultScheduleStatus,
    DefaultSensorStatus,
    Failure,
    Jitter,
    MaterializeResult,
    OpExecutionContext,
    RetryPolicy,
    RunRequest,
    RunsFilter,
    ScheduleEvaluationContext,
    SensorEvaluationContext,
    SensorResult,
    asset,
    define_asset_job,
    job,
    op,
    schedule,
    sensor,
)
from dagster._core.execution.backfill import BulkActionStatus

from app import amfi_sync
from app.amfi_client import AmfiClient
from app.db import queries as db
from app.orchestration.pools import POOLS, ensure_pools
from app.sync import nav_history as days

#: Every NAV-history run waits on this pool for a download slot.
AMFI_POOL = "amfi_history"
if AMFI_POOL not in POOLS:
    raise RuntimeError(f"Pool {AMFI_POOL!r} is not in app.orchestration.pools.POOLS; add it there.")
#: Days a backfill hands each run. A day is a few seconds of download; a run's container
#: takes several to start. 15 keeps that overhead small, and a run that fails re-fetches at
#: most two weeks -- about a minute -- when re-run.
DAYS_PER_RUN = 15
#: The finalize job waits until no NAV history has arrived for this long.
FINALIZE_QUIET_SECONDS = 15 * 60
#: Changes only to days this recent need no finalize: every nightly full refresh scans the
#: last amfi_sync.NAV_SPLIT_SCAN_DAYS (60) for splits and rebuilds the summary and the whole
#: asset-class index. The 06:00 settled day is always one of them; it "changed" 8 rows on
#: every weekday (NAV-0 rows for plans not yet launched, which the daily file leaves out),
#: and each time started a 5-7 minute all-history repair that found nothing (7 runs to
#: 5 Dec 2026). Kept well inside the split window.
FINALIZE_SKIP_RECENT_DAYS = amfi_sync.NAV_RESTATEMENT_WINDOW_DAYS
TIMEZONE = "Asia/Kolkata"

_IST = ZoneInfo(TIMEZONE)

NAV_HISTORY_KEY = AssetKey("nav_history")

#: One partition per day. Dagster adds each day as it ends, in IST; the schedule below waits
#: SETTLE_DAYS before fetching one, for AMFI's late publications.
NAV_HISTORY_DAYS = DailyPartitionsDefinition(start_date=days.NAV_HISTORY_START.isoformat(), timezone=TIMEZONE)


def _today() -> datetime.date:
    return datetime.datetime.now(_IST).date()


# A run that fails is tried once more, a minute later, for a passing hiccup. No longer: a run
# waiting out its retry holds its container and a download slot (on 2026-11-22 two runs
# waiting 11-14 minutes each held both slots, stalling 950 queued behind them). Each day's
# fetch already retries on its own (fetch_day); a run that still fails ends red, to be
# re-run from the asset's page.
RUN_RETRY = RetryPolicy(max_retries=1, delay=60, jitter=Jitter.PLUS_MINUS)

# `backfill_policy` is marked beta in Dagster 1.13 and warns on every import -- once in every
# run's log. Silenced for that parameter alone: the version is pinned (requirements-dagster.txt),
# so its behaviour cannot change under us; revisit when upgrading Dagster.
warnings.filterwarnings("ignore", category=BetaWarning, message=r".*`backfill_policy`.*")


@asset(
    name="nav_history",
    partitions_def=NAV_HISTORY_DAYS,
    backfill_policy=BackfillPolicy.multi_run(max_partitions_per_run=DAYS_PER_RUN),
    pool=AMFI_POOL,
    retry_policy=RUN_RETRY,
    group_name="nav_history",
    kinds={"postgres"},
    description=("Every scheme's NAV for the day, from AMFI's history report (all scheme types in one "
                 "request), merged into nav_history and schemes as history: a raw figure never overwrites a "
                 "split-normalised NAV, and nothing stored about a scheme is overwritten."),
)
def nav_history(context: AssetExecutionContext) -> MaterializeResult:
    """Each day of the run's range, fetched and stored on its own, in date order. A day that
    fails does not stop the others: they are stored, and the run then fails naming the days
    that did not arrive, so the range shows red and its re-run fetches them (re-fetching a
    stored day changes nothing). Days AMFI says, twice, have no data are done, and counted."""
    wanted = [datetime.date.fromisoformat(k) for k in context.partition_keys]
    client = AmfiClient()
    began = time.monotonic()
    totals = {"nav_rows": 0, "nav_changed": 0, "requests": 0, "no_data_days": 0, "no_data_weekdays": 0,
              "outside_range_dropped": 0, "bytes": 0}
    failed: List[Tuple[datetime.date, str]] = []
    for day in wanted:
        try:
            fetched = days.fetch_day(client, day, log=context.log)
        except days.DayFetchFailed as e:
            context.log.error(str(e))
            failed.append((day, str(e)))
            continue
        stats: Dict[str, Any] = {}
        _, navs = amfi_sync.ingest_history_report(fetched.text, label=f"NAV history {day}", stats=stats,
                                                  client=client, date_range=(day, day))
        totals["nav_rows"] += navs
        totals["nav_changed"] += int(stats.get("nav_changed", 0))
        totals["requests"] += fetched.requests
        totals["outside_range_dropped"] += int(stats.get("outside_range", 0))
        totals["bytes"] += len(fetched.text.encode())
        if fetched.no_data:
            totals["no_data_days"] += 1
            totals["no_data_weekdays"] += int(fetched.weekday)
        context.log.info(f"{day}: {'no data at AMFI' if fetched.no_data else f'{navs:,} NAVs'}, "
                         f"{int(stats.get('nav_changed', 0)):,} new or corrected, {fetched.requests} request(s)"
                         f"{_dropped_note(stats)}.")
    totals["days"] = len(wanted)
    totals["seconds"] = round(time.monotonic() - began, 1)
    if failed:
        listed = ", ".join(str(d) for d, _ in failed[:10]) + (" ..." if len(failed) > 10 else "")
        raise Failure(
            description=(f"{len(failed)} of {len(wanted)} days did not arrive from AMFI: {listed}. The other days "
                         "were stored; re-run this range (or just those days) to fetch them."),
            metadata={**totals, "failed_days": listed},
        )
    return MaterializeResult(metadata={**totals, "first_day": str(wanted[0]), "last_day": str(wanted[-1])})


def _dropped_note(stats: Dict[str, Any]) -> str:
    n = int(stats.get("outside_range") or 0)
    return f", {n:,} rows dated outside the day dropped" if n else ""


NAV_HISTORY_ASSETS = [nav_history]
NAV_HISTORY_KEYS: List[AssetKey] = [NAV_HISTORY_KEY]

nav_history_day = define_asset_job("nav_history_day", selection=[NAV_HISTORY_KEY], partitions_def=NAV_HISTORY_DAYS,
                                   description="One day of NAV history (the schedule's).")


@schedule(cron_schedule="0 6 * * *", execution_timezone=TIMEZONE, job=nav_history_day,
          default_status=DefaultScheduleStatus.RUNNING,
          description="06:00 IST: the day that settled overnight, so the history stays whole.")
def nav_history_recent(context: ScheduleEvaluationContext):
    day = days.settled_through(_today())
    # Before the run names the pool, or the queue counts it as unlimited (pools.py).
    ensure_pools(context.instance)
    return RunRequest(run_key=f"nav-history-{day}", partition_key=day.isoformat())


# --- After a backfill: split repair and summary rebuild ------------------------------------


class FinalizeConfig(Config):
    #: The oldest day whose NAVs changed (ISO date): the repair and the index start there.
    #: Empty, as a launch from the UI leaves it: all history.
    since: str = ""


@op(retry_policy=RetryPolicy(max_retries=2, delay=600))
def repair_splits_and_rebuild_summary(context: OpExecutionContext, config: FinalizeConfig) -> None:
    """The closing step the API's chunk backfill ran after its last chunk. A backfill writes
    years-old days, which is where old redenominations live: recorded from the oldest changed
    day on, nav_adjusted reads a fund's series as continuous instead of a -90% collapse. Then
    the summary table, so returns are computed from it; its rebuild bumps the shared data
    version, and the API drops its caches."""
    since = datetime.date.fromisoformat(config.since) if config.since else None
    splits = amfi_sync.record_splits(since=since, full=since is None)
    context.log.info(f"Unit splits ({splits.get('scope', 'all history')}): {splits.get('applied', 0)} recorded, "
                     f"{splits.get('review', 0)} for review.")
    if not splits.get("ok", True):
        # The summary is still rebuilt: the NAVs stored are right, only the split repair lags.
        context.log.warning(f"The split repair did not finish: {splits.get('reason')}")
    db.refresh_summary_table()
    context.log.info("Summary table rebuilt.")
    # From the oldest changed month on, continuing from the level stored before it.
    index = amfi_sync.refresh_asset_class_index(since=since)
    context.log.info(f"Asset-class index: {index}")
    if not splits.get("ok", True):
        raise RuntimeError(f"Unit-split repair failed: {splits.get('reason')}")


@job(tags={"myfinonce/writes": "nav"}, description="Full unit-split repair, then the summary rebuild.")
def nav_history_finalize():
    repair_splits_and_rebuild_summary()


@dataclass
class FinalizeState:
    """What the finalize sensor remembers between looks (its cursor)."""
    #: The newest NAV-history materialization already looked at.
    after: int = 0
    #: NAV history changed since the last finalize was requested.
    pending: bool = False
    #: When the newest change landed (epoch seconds).
    last_change: float = 0.0
    #: The oldest day (ISO) among the changes pending; "" when none is.
    oldest: str = ""

    @classmethod
    def from_cursor(cls, cursor: Optional[str]) -> "FinalizeState":
        if not cursor:
            return cls()
        try:
            return cls(**json.loads(cursor))
        except (ValueError, TypeError):
            return cls()

    def to_cursor(self) -> str:
        return json.dumps(asdict(self))


Seen = Tuple[int, float, bool, Optional[datetime.date]]


def decide_finalize(state: FinalizeState, new: Sequence[Seen], busy: Optional[str], now: float,
                    quiet_seconds: float = FINALIZE_QUIET_SECONDS, today: Optional[datetime.date] = None,
                    skip_recent_days: int = FINALIZE_SKIP_RECENT_DAYS,
                    ) -> Tuple[FinalizeState, Optional[str], Optional[datetime.date]]:
    """Folds newly seen materializations (storage id, time, whether rows changed, the day)
    into the state, and says whether to finalize now: returns (state, None, since) to run it
    from `since` (None: all history), or (state, reason, None) not to. A day imported or
    re-fetched with nothing new needs no repair, nor do changes only to the last
    `skip_recent_days`, which the nightly refresh repairs. A change with no day counts as
    the oldest possible."""
    state = FinalizeState(**asdict(state))
    for storage_id, ts, changed, day in new:
        state.after = max(state.after, storage_id)
        if changed:
            state.pending = True
            state.last_change = max(state.last_change, ts)
            key = (day or days.NAV_HISTORY_START).isoformat()
            state.oldest = min(state.oldest, key) if state.oldest else key
    if not state.pending:
        return state, "No NAV history has changed since the last repair.", None
    if busy:
        return state, f"Waiting: {busy}.", None
    if now - state.last_change < quiet_seconds:
        return state, f"Waiting for {int(quiet_seconds - (now - state.last_change))}s with no new NAV history.", None
    oldest = datetime.date.fromisoformat(state.oldest) if state.oldest else days.NAV_HISTORY_START
    state.pending, state.oldest = False, ""
    today = today or _today()
    if oldest >= today - datetime.timedelta(days=skip_recent_days):
        return state, (f"NAV history changed only from {oldest} on, within the last {skip_recent_days} days: "
                       "the nightly full refresh repairs splits and rebuilds those."), None
    return state, None, (None if oldest <= days.NAV_HISTORY_START else oldest)


def _changed(entry) -> bool:
    mat = entry.asset_materialization
    value = (mat.metadata or {}).get("nav_changed") if mat else None
    value = getattr(value, "value", value)
    return isinstance(value, (int, float)) and value > 0


def _day(entry) -> Optional[datetime.date]:
    """The day a materialization is for, or None when it names none."""
    event = entry.dagster_event
    try:
        return datetime.date.fromisoformat(event.partition) if event and event.partition else None
    except ValueError:
        return None


_ACTIVE_RUN = [DagsterRunStatus.QUEUED, DagsterRunStatus.NOT_STARTED, DagsterRunStatus.STARTING,
               DagsterRunStatus.STARTED, DagsterRunStatus.CANCELING]
_ACTIVE_BACKFILL = [BulkActionStatus.REQUESTED, BulkActionStatus.CANCELING, BulkActionStatus.FAILING]


def _busy(instance) -> Optional[str]:
    """What is still writing NAV history (or finalizing), or None."""
    for status in _ACTIVE_BACKFILL:
        if instance.get_backfills(status=status, limit=1):
            return "a backfill is still running"
    keys = set(NAV_HISTORY_KEYS)
    for run in instance.get_runs(filters=RunsFilter(statuses=_ACTIVE_RUN), limit=500):
        if run.job_name == "nav_history_finalize":
            return "a finalize run is already going"
        if run.asset_selection and keys & set(run.asset_selection):
            return "NAV-history runs are still going"
    return None


@sensor(
    name="nav_history_finalize_sensor",
    job=nav_history_finalize,
    minimum_interval_seconds=300,
    default_status=DefaultSensorStatus.RUNNING,
    description="Runs the split repair and summary rebuild once a NAV-history backfill has settled.",
)
def nav_history_finalize_sensor(context: SensorEvaluationContext):
    state = FinalizeState.from_cursor(context.cursor)
    new: List[Seen] = []
    for key in NAV_HISTORY_KEYS:
        after = state.after
        while True:
            result = context.instance.fetch_materializations(
                AssetRecordsFilter(asset_key=key, after_storage_id=after), limit=1000, ascending=True)
            for record in result.records:
                entry = record.event_log_entry
                new.append((record.storage_id, entry.timestamp, _changed(entry), _day(entry)))
                after = record.storage_id
            if len(result.records) < 1000:
                break
    # Asking what is running costs two queries; only worth it when there is a repair to do.
    needs_repair = state.pending or any(seen[2] for seen in new)
    busy = _busy(context.instance) if needs_repair else None
    state, wait, since = decide_finalize(state, new, busy, time.time(), quiet_seconds=FINALIZE_QUIET_SECONDS)
    if wait:
        return SensorResult(skip_reason=wait, cursor=state.to_cursor())
    config = {"ops": {"repair_splits_and_rebuild_summary": {"config": {"since": since.isoformat() if since else ""}}}}
    return SensorResult(run_requests=[RunRequest(run_key=f"nav-history-finalize-{state.after}", run_config=config)],
                        cursor=state.to_cursor())


NAV_HISTORY_SENSORS = [nav_history_finalize_sensor]
NAV_HISTORY_SCHEDULES = [nav_history_recent]
NAV_HISTORY_JOBS = [nav_history_day, nav_history_finalize]
