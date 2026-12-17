"""Every job Dagster runs for the app, loaded by the code server
(`dagster api grpc -m app.orchestration.definitions`).

The jobs call the same functions the API's scheduler calls (app.amfi_sync, app.sync.jobs);
nothing here re-implements a sync. Writes take db.WRITE_LOCK, a database lock, so a run in
its own container and the API take turns exactly as two threads of the API used to.

Only what runs for real is defined here: every asset, job, schedule and sensor below does
work the app depends on.
"""

from dagster import Definitions

from app.orchestration.nav_history import (
    NAV_HISTORY_ASSETS,
    NAV_HISTORY_JOBS,
    NAV_HISTORY_SCHEDULES,
    NAV_HISTORY_SENSORS,
)
from app.orchestration.sync_jobs import MANUAL_JOBS, SYNC_JOBS, SYNC_SCHEDULES, SYNC_SENSORS
from app.orchestration.ter_history import TER_HISTORY_ASSETS, TER_HISTORY_JOBS, TER_HISTORY_SCHEDULES

defs = Definitions(
    assets=[*NAV_HISTORY_ASSETS, *TER_HISTORY_ASSETS],
    jobs=[*NAV_HISTORY_JOBS, *TER_HISTORY_JOBS, *SYNC_JOBS, *MANUAL_JOBS],
    schedules=[*NAV_HISTORY_SCHEDULES, *TER_HISTORY_SCHEDULES, *SYNC_SCHEDULES],
    sensors=[*NAV_HISTORY_SENSORS, *SYNC_SENSORS],
)
