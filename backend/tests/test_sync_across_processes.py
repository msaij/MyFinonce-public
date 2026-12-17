"""Sync jobs across processes (the API and Dagster runs): the claim and the running job's
state live in the database; one setting says which scheduler runs the schedule; the API
warms its pages after a change made elsewhere. A raw connection stands in for the other
process: an advisory lock and a sync_meta row are all that tell two processes apart."""

import datetime
import json

import psycopg
import pytest

from app.core.config import settings
from app.db import queries as db
from app.services import warm
from app.sync import jobs, ownership, scheduler


@pytest.fixture()
def other_process(pg_db):
    """A connection holding the job claim, as a Dagster run mid-job would."""
    conn = psycopg.connect(pg_db, autocommit=True)
    yield conn
    conn.close()


def _hold_claim(conn, state):
    conn.execute("SELECT pg_advisory_lock(%s)", (jobs.SYNC_JOB_LOCK_KEY,))
    db.set_sync_meta_value(jobs.CURRENT_JOB_META_KEY, json.dumps(state))


RUNNING_ELSEWHERE = {"is_running": True, "kind": "full", "trigger": "scheduled_00:05", "step": "Syncing today's NAVs",
                     "started_at": 1.0, "step_started_at": 2.0, "step_detail": "", "last_progress_at": 2.0, "where": "dagster"}


def test_a_job_running_in_another_process_is_shown_and_blocks_this_one(other_process):
    _hold_claim(other_process, RUNNING_ELSEWHERE)
    activity = jobs.current_sync_activity()
    assert (activity["kind"], activity["step"], activity["where"]) == ("full", "Syncing today's NAVs", "dagster")
    assert jobs.get_sync_job_status()["is_running"] is True

    ran = []
    assert jobs.run_sync_job("nav", "scheduled_23:30", lambda t, s: ran.append(1) or {"ok": True}) is None
    assert ran == [], "a job ran on top of one running in another process"
    started, busy = jobs.start_sync_job("nav", "manual")
    assert not started and "Full refresh (scheduled_00:05), in Dagster" == busy


def test_a_dead_processs_last_state_is_not_shown_as_running(pg_db):
    """A container killed mid-job leaves its last published state, but loses its connection,
    and the lock with it: the lock is what says whether it still runs."""
    db.set_sync_meta_value(jobs.CURRENT_JOB_META_KEY, json.dumps(RUNNING_ELSEWHERE))
    assert jobs.current_sync_activity() is None
    assert jobs.run_sync_job("nav", "test", lambda t, s: {"ok": True}) == {"ok": True}


def test_this_processs_job_holds_the_claim_publishes_its_steps_and_lets_go(pg_db):
    seen = {}

    def body(trigger, step):
        step("Working", "3 of 9")
        with psycopg.connect(pg_db, autocommit=True) as c:  # as another process sees it
            seen["claim_free"] = c.execute("SELECT pg_try_advisory_lock(%s)", (jobs.SYNC_JOB_LOCK_KEY,)).fetchone()[0]
        seen["published"] = json.loads(db.get_sync_meta_values([jobs.CURRENT_JOB_META_KEY])[jobs.CURRENT_JOB_META_KEY])
        return {"ok": True}

    jobs.run_sync_job("ter", "test", body)
    assert seen["claim_free"] is False
    assert (seen["published"]["kind"], seen["published"]["step_detail"], seen["published"]["where"]) == ("ter", "3 of 9", "api")
    after = json.loads(db.get_sync_meta_values([jobs.CURRENT_JOB_META_KEY])[jobs.CURRENT_JOB_META_KEY])
    assert after["is_running"] is False
    with psycopg.connect(pg_db, autocommit=True) as c:
        assert c.execute("SELECT pg_try_advisory_lock(%s)", (jobs.SYNC_JOB_LOCK_KEY,)).fetchone()[0] is True


def test_a_job_that_raises_still_lets_go_of_the_claim(pg_db):
    def boom(trigger, step):
        raise RuntimeError("AMFI down")

    assert jobs.run_sync_job("full", "test", boom)["ok"] is False
    assert jobs._CLAIM_CONN is None
    with psycopg.connect(pg_db, autocommit=True) as c:
        assert c.execute("SELECT pg_try_advisory_lock(%s)", (jobs.SYNC_JOB_LOCK_KEY,)).fetchone()[0] is True


def test_a_dagster_process_does_not_warm_pages_the_api_serves(pg_db, monkeypatch):
    warmed = []
    monkeypatch.setattr(jobs, "_warm_pages", lambda *a: warmed.append(1))
    monkeypatch.setattr(jobs, "_WHERE", "dagster")
    jobs.run_sync_job("nav", "test", lambda t, s: {"ok": True})
    assert warmed == []
    monkeypatch.setattr(jobs, "_WHERE", "api")
    jobs.run_sync_job("nav", "test", lambda t, s: {"ok": True})
    assert warmed == [1]


def test_the_api_warms_its_pages_once_an_outside_change_is_done(other_process, monkeypatch):
    calls = []
    monkeypatch.setattr(warm, "pending", lambda: True)
    monkeypatch.setattr(warm, "newest_window_end", lambda: datetime.date(2026, 11, 20))
    monkeypatch.setattr(warm, "rewarm", lambda before: calls.append(before) or 3)
    jobs._WARM_WANTED.clear()

    _hold_claim(other_process, RUNNING_ELSEWHERE)
    jobs.warm_after_outside_change(True)
    assert calls == [], "warmed while the job that changed the data was still running"

    other_process.execute("SELECT pg_advisory_unlock(%s)", (jobs.SYNC_JOB_LOCK_KEY,))
    jobs.warm_after_outside_change(False)
    assert calls == [datetime.date(2026, 11, 20)]
    jobs.warm_after_outside_change(False)
    assert len(calls) == 1, "warmed twice for one change"


def test_the_newest_window_end_is_the_market_date_the_pages_asked_against():
    warm.forget()
    try:
        assert warm.newest_window_end() is None
        warm.note("overview", datetime.date(2025, 11, 20), datetime.date(2026, 11, 20))
        warm.note("quant", datetime.date(2024, 1, 1), datetime.date(2024, 6, 30), 118482)
        assert warm.newest_window_end() == datetime.date(2026, 11, 20)
    finally:
        warm.forget()


# --- Who runs the schedule --------------------------------------------------------------------


def test_the_schedule_belongs_to_the_api_until_switched(pg_db):
    assert ownership.schedule_owner() == "api"
    ownership.set_schedule_owner("dagster")
    assert ownership.schedule_owner(strict=True) == "dagster"
    with pytest.raises(ValueError):
        ownership.set_schedule_owner("cron")
    db.set_sync_meta_value(ownership.SCHEDULE_OWNER_KEY, "garbage")
    assert ownership.schedule_owner() == "api"


def test_the_apis_scheduled_jobs_skip_while_dagster_owns_the_schedule(pg_db):
    ran = []
    job = scheduler._if_api_owns(lambda trigger: ran.append(trigger))
    job("scheduled_00:05")
    ownership.set_schedule_owner("dagster")
    job("scheduled_00:05")
    ownership.set_schedule_owner("api")
    job("heartbeat")
    assert ran == ["scheduled_00:05", "heartbeat"]


def test_the_owner_can_be_switched_from_the_api_and_needs_the_token(pg_db, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(settings, "enable_sync_daemon", False)
    monkeypatch.setattr(settings, "admin_token_optional", False)
    monkeypatch.setattr(settings, "admin_token", "s3cret")
    with TestClient(app) as client:
        assert client.get("/api/admin/sync/schedule-owner").json()["owner"] == "api"
        assert client.post("/api/admin/sync/schedule-owner", json={"owner": "dagster"}).status_code == 401
        ok = client.post("/api/admin/sync/schedule-owner", json={"owner": "dagster"}, headers={"X-Admin-Token": "s3cret"})
        assert ok.status_code == 200
        assert client.get("/api/admin/status").json()["schedule_owner"] == "dagster"
        bad = client.post("/api/admin/sync/schedule-owner", json={"owner": "cron"}, headers={"X-Admin-Token": "s3cret"})
        assert bad.status_code == 422


# --- Retrying a failed nightly TER fetch ---------------------------------------------------------

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
NOW_IST = datetime.datetime(2026, 11, 23, 9, 0, tzinfo=IST)
NOW = NOW_IST.timestamp()
SLOT = datetime.datetime(2026, 11, 23, 0, 5, tzinfo=IST).timestamp()


@pytest.mark.parametrize(
    "full, ter, due",
    [
        (None, None, False),                                                   # no refresh yet: it fetches TER itself
        ({"ok": True, "finished_at": SLOT - 3600}, None, False),               # last night's refresh not yet run
        ({"ok": True, "finished_at": SLOT + 600}, {"ok": True, "finished_at": SLOT + 1800}, False),
        ({"ok": True, "finished_at": SLOT + 600}, {"ok": False, "finished_at": SLOT + 1800}, True),   # failed, 8 h ago
        ({"ok": True, "finished_at": SLOT + 600}, {"ok": False, "finished_at": NOW - 3600}, False),   # failed an hour ago
        ({"ok": True, "finished_at": SLOT + 600}, {"ok": True, "finished_at": SLOT - 7 * 3600}, True),  # yesterday's
        # Fetched by an evening refresh (by hand) within 6 h of the slot: the night's, so the 00:05
        # refresh skipped its own and nothing fetches it again on the next wake (11-28 23:30).
        ({"ok": True, "finished_at": SLOT + 600}, {"ok": True, "finished_at": SLOT - 2100}, False),
        ({"ok": True, "finished_at": SLOT + 600}, {"ok": True, "finished_at": SLOT - 6 * 3600 + 60}, False),
        ({"ok": True, "finished_at": SLOT + 600}, {"ok": True, "finished_at": SLOT - 6 * 3600 - 60}, True),
        ({"ok": True, "finished_at": SLOT + 600, "result": {"ter": {"ok": True}}}, None, False),     # old-style record
    ],
)
def test_a_failed_nightly_ter_fetch_is_retried_every_few_hours(full, ter, due):
    assert scheduler.ter_due({"full": full, "ter": ter}, NOW, NOW_IST) is due
