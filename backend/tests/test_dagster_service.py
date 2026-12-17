"""app/services/dagster.py: what the API reads from Dagster's GraphQL API and launches
through it, with Dagster's answers stubbed (conftest makes every unstubbed call answer
"unavailable", so no test reaches a live Dagster)."""

import datetime

import pytest

from app.services import dagster

D = datetime.date
TODAY = D(2026, 11, 23)  # settled through 20 Nov


def _answers(monkeypatch, ranges, backfills=(), launch=None):
    """Stubs _gql: the NAV-history query gets `ranges` and `backfills`; a backfill launch is
    recorded and answered with `launch`."""
    sent = []

    def gql(query, variables=None, timeout=None):
        sent.append((query, variables))
        if "launchPartitionBackfill" in query:
            return {"launchPartitionBackfill": launch or {"__typename": "LaunchBackfillSuccess", "backfillId": "newone"}}
        return {
            "assetNodes": [{"assetPartitionStatuses": {"ranges": [
                {"status": s, "startKey": a, "endKey": b} for s, a, b in ranges]}}],
            "partitionBackfillsOrError": {"results": list(backfills)},
        }

    monkeypatch.setattr(dagster, "_gql", gql)
    monkeypatch.setattr(dagster, "NAV_HISTORY_START", D(2026, 11, 1))
    return sent


def _backfill(status="REQUESTED", **counts):
    return {"id": "b1", "status": status, "title": "NAV history", "timestamp": 1.0, "endTimestamp": None,
            "numPartitions": 20, "partitionSetName": dagster.NAV_HISTORY_PARTITION_SET,
            "partitionStatusCounts": [{"runStatus": k, "count": v} for k, v in counts.items()]}


def test_every_settled_day_is_counted_once(monkeypatch):
    _answers(monkeypatch, [
        ("MATERIALIZED", "2026-11-01", "2026-11-10"),
        ("FAILED", "2026-11-11", "2026-11-11"),
        ("MATERIALIZING", "2026-11-12", "2026-11-14"),
        # 15-17 never fetched; 18-20 stored; 21-22 not settled yet, so not counted at all.
        ("MATERIALIZED", "2026-11-18", "2026-11-22"),
    ])
    s = dagster.nav_history_status(TODAY)
    assert s["settled_through"] == "2026-11-20" and s["total_days"] == 20
    assert (s["stored"], s["failed"], s["fetching"], s["missing"]) == (13, 1, 3, 3)
    assert s["failed_ranges"] == [{"start": "2026-11-11", "end": "2026-11-11", "days": 1}]
    assert s["missing_ranges"] == [{"start": "2026-11-15", "end": "2026-11-17", "days": 3}]


def test_ranges_are_listed_newest_first(monkeypatch):
    _answers(monkeypatch, [("MATERIALIZED", "2026-11-02", "2026-11-09"), ("MATERIALIZED", "2026-11-11", "2026-11-20")])
    s = dagster.nav_history_status(TODAY)
    assert [r["start"] for r in s["missing_ranges"]] == ["2026-11-10", "2026-11-01"]


def test_the_running_backfill_is_counted_in_days(monkeypatch):
    _answers(monkeypatch, [], [_backfill(SUCCESS=6, STARTED=4, QUEUED=9, FAILURE=1)])
    bf = dagster.nav_history_status(TODAY)["backfill"]
    assert (bf["days"], bf["done"], bf["running"], bf["queued"], bf["failed"]) == (20, 6, 4, 9, 1)
    assert bf["url"].endswith("/runs/b/b1")


def test_a_finished_backfill_is_the_last_one_not_the_running_one(monkeypatch):
    _answers(monkeypatch, [], [_backfill(status="COMPLETED", SUCCESS=20)])
    s = dagster.nav_history_status(TODAY)
    assert s["backfill"] is None and s["last_backfill"]["status"] == "COMPLETED"


def test_another_jobs_backfill_is_not_the_nav_historys(monkeypatch):
    other = dict(_backfill(), partitionSetName="some_other_job_partition_set")
    _answers(monkeypatch, [], [other])
    assert dagster.nav_history_status(TODAY)["backfill"] is None


def test_missing_and_failed_days_are_launched_from_the_job(monkeypatch):
    """From the job's partition set, so the runs carry its name on the Overview timeline."""
    sent = _answers(monkeypatch, [("MATERIALIZED", "2026-11-01", "2026-11-17"), ("FAILED", "2026-11-18", "2026-11-18")])
    launched = dagster.launch_missing_days(TODAY)
    assert launched["days"] == 3 and launched["backfill_id"] == "newone"
    params = sent[-1][1]["params"]
    assert params["selector"]["partitionSetName"] == "nav_history_day_partition_set"
    assert params["partitionNames"] == ["2026-11-18", "2026-11-19", "2026-11-20"]
    assert params["title"] == "NAV history: 3 missing days"


def test_nothing_is_launched_when_every_settled_day_is_stored(monkeypatch):
    sent = _answers(monkeypatch, [("MATERIALIZED", "2026-11-01", "2026-11-20")])
    assert dagster.launch_missing_days(TODAY)["days"] == 0
    assert not any("launchPartitionBackfill" in q for q, _ in sent)


def test_a_second_backfill_is_refused_while_one_runs(monkeypatch):
    sent = _answers(monkeypatch, [], [_backfill(SUCCESS=1, QUEUED=19)])
    with pytest.raises(dagster.DagsterBusy, match="already running"):
        dagster.launch_missing_days(TODAY)
    assert not any("launchPartitionBackfill" in q for q, _ in sent)


def test_a_refused_launch_says_why(monkeypatch):
    _answers(monkeypatch, [], launch={"__typename": "PythonError", "message": "boom"})
    with pytest.raises(dagster.DagsterUnavailable, match="boom"):
        dagster.launch_missing_days(TODAY)


def test_a_sync_button_launches_its_job_with_a_manual_trigger(monkeypatch):
    sent = []

    def gql(query, variables=None, timeout=None):
        sent.append(variables)
        if "launchRun" in query:
            return {"launchRun": {"__typename": "LaunchRunSuccess", "run": {"runId": "r1"}}}
        return {"runsOrError": {"results": []}}

    monkeypatch.setattr(dagster, "_gql", gql)
    run = dagster.launch_sync("nav")
    params = sent[-1]["params"]
    assert params["selector"]["jobName"] == "nav_sync"
    assert params["runConfigData"] == {"ops": {"nav_sync_op": {"config": {"trigger": "manual", "variant": "standard"}}}}
    assert run["url"].endswith("/runs/r1")


def test_a_sync_button_is_refused_while_a_sync_job_is_queued_in_dagster(monkeypatch):
    def gql(query, variables=None, timeout=None):
        if "launchRun" in query:
            pytest.fail("must not launch")
        name = variables["filter"]["pipelineName"]
        return {"runsOrError": {"results": [{"runId": "r0", "jobName": name, "status": "QUEUED"}] if name == "full_refresh" else []}}

    monkeypatch.setattr(dagster, "_gql", gql)
    with pytest.raises(dagster.DagsterBusy, match="full_refresh is already queued"):
        dagster.launch_sync("ter")


def test_the_backfill_flag_is_cached_and_never_raises(monkeypatch):
    calls = []

    def gql(query, variables=None, timeout=None):
        calls.append(1)
        raise dagster.DagsterUnavailable("down")

    monkeypatch.setattr(dagster, "_gql", gql)
    assert dagster.history_backfill_running() is False
    assert dagster.history_backfill_running() is False
    assert len(calls) == 1, "asked again inside the cache window"


# --- TER history: one month per partition ----------------------------------------------------


def _ter_answers(monkeypatch, ranges, backfills=(), launch=None):
    sent = _answers(monkeypatch, ranges, backfills, launch)
    monkeypatch.setattr(dagster.ter_history, "TER_HISTORY_START", D(2026, 1, 1))
    return sent


def _ter_backfill(status="REQUESTED", **counts):
    return {**_backfill(status, **counts), "title": "TER history", "numPartitions": 4,
            "partitionSetName": dagster.TER_HISTORY_PARTITION_SET}


def test_every_settled_month_is_counted_once(monkeypatch):
    _ter_answers(monkeypatch, [
        ("MATERIALIZED", "2026-01-01", "2026-05-01"),
        ("FAILED", "2026-06-01", "2026-06-01"),
        ("MATERIALIZING", "2026-07-01", "2026-07-01"),
        # Aug and Sep never fetched; Oct stored. (November has not ended, so it is no partition.)
        ("MATERIALIZED", "2026-10-01", "2026-10-01"),
    ])
    s = dagster.ter_history_status(TODAY)  # 23 Nov: October has settled
    assert s["settled_through"] == "2026-10-01" and s["total_months"] == 10
    assert (s["stored"], s["failed"], s["fetching"], s["missing"]) == (6, 1, 1, 2)
    assert s["failed_ranges"] == [{"start": "2026-06-01", "end": "2026-06-01", "months": 1}]
    assert s["missing_ranges"] == [{"start": "2026-08-01", "end": "2026-09-01", "months": 2}]


def test_a_month_not_yet_settled_is_not_counted_missing(monkeypatch):
    _ter_answers(monkeypatch, [("MATERIALIZED", "2026-01-01", "2026-09-01")])
    s = dagster.ter_history_status(D(2026, 11, 3))  # the nightly sync still re-fetches October
    assert s["settled_through"] == "2026-09-01" and s["missing"] == 0


def test_only_the_ter_historys_backfill_is_its_own(monkeypatch):
    _ter_answers(monkeypatch, [], backfills=[_backfill(), _ter_backfill(SUCCESS=1, STARTED=1, QUEUED=2)])
    s = dagster.ter_history_status(TODAY)
    assert s["backfill"]["months"] == 4 and s["backfill"]["done"] == 1 and s["backfill"]["queued"] == 2
    assert "days" not in s["backfill"]


def test_missing_and_failed_months_are_launched_from_the_month_job(monkeypatch):
    sent = _ter_answers(monkeypatch, [("MATERIALIZED", "2026-01-01", "2026-08-01"), ("FAILED", "2026-09-01", "2026-09-01")])
    launched = dagster.launch_missing_months(TODAY)
    assert launched["months"] == 2 and launched["url"].endswith("/runs/b/newone")
    params = sent[-1][1]["params"]
    assert params["selector"]["partitionSetName"] == "ter_history_month_partition_set"
    assert params["partitionNames"] == ["2026-09-01", "2026-10-01"]
    assert params["title"] == "TER history: 2 missing months"


def test_nothing_is_launched_when_every_settled_month_is_stored(monkeypatch):
    sent = _ter_answers(monkeypatch, [("MATERIALIZED", "2026-01-01", "2026-10-01")])
    assert dagster.launch_missing_months(TODAY) == {"months": 0, "backfill_id": None, "url": None}
    assert not any("launchPartitionBackfill" in q for q, _ in sent)


def test_a_second_ter_backfill_is_refused_while_one_runs(monkeypatch):
    _ter_answers(monkeypatch, [], backfills=[_ter_backfill(SUCCESS=1)])
    with pytest.raises(dagster.DagsterBusy, match="TER-history backfill is already running"):
        dagster.launch_missing_months(TODAY)


def test_ter_history_is_being_written_while_a_month_runs_or_a_backfill_is_under_way(monkeypatch):
    state = {"runs": [], "backfills": []}

    def gql(query, variables=None, timeout=None):
        if "runsOrError" in query:
            return {"runsOrError": {"results": state["runs"]}}
        return {"partitionBackfillsOrError": {"results": state["backfills"]}}

    monkeypatch.setattr(dagster, "_gql", gql)
    assert dagster.ter_history_writing() is False
    state["backfills"] = [{"partitionSetName": dagster.NAV_HISTORY_PARTITION_SET}]
    assert dagster.ter_history_writing() is False, "a NAV-history backfill writes no TER"
    state["backfills"] = [{"partitionSetName": dagster.TER_HISTORY_PARTITION_SET}]
    assert dagster.ter_history_writing() is True
    state.update(backfills=[], runs=[{"runId": "r", "jobName": "ter_history_month", "status": "STARTED"}])
    assert dagster.ter_history_writing() is True
