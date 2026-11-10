"""Tests for the single AMFI merge path (_merge_amfi_payload) and the backfill's
durable resume, both introduced when the three duplicated staging-table merges
were replaced by primary-key upserts. See db/bulk.py.

test_amfi_sync_write_path.py already covers sync_daily_nav end-to-end through
the real parser; this file goes at the merge's *semantics* directly -- the
precedence rules that used to live inside a wall of correlated subqueries and
now live in SCHEME_UPDATE, where a mistake is much quieter.
"""

import datetime
import threading

import pytest

from app import amfi_sync
from app.db import bulk
from app.db import connection
from app.db import queries as db


@pytest.fixture()
def db_con(pg_db):
    db.init_db()
    yield


def _scheme(code=111111, name="Test Fund - Direct Plan - Growth", house="Test AMC",
            category="Equity Scheme - Large Cap Fund", plan="Direct", option="Growth",
            isin="INF000001"):
    return {
        "scheme_code": code, "scheme_name": name, "fund_house": house,
        "category": category, "plan_type": plan, "option_type": option, "isin": isin,
    }


def _fetch(sql, params=()):
    con = connection.get_connection()
    try:
        con.execute(sql, params)
        return con.fetchall()
    finally:
        con.close()


def test_merge_inserts_schemes_and_navs(db_con):
    sch, nav = amfi_sync._merge_amfi_payload(
        {111111: _scheme()},
        [(111111, datetime.date(2025, 2, 1), 100.5)],
        label="test",
    )
    assert (sch, nav) == (1, 1)
    assert _fetch("SELECT scheme_name, isin FROM schemes")[0] == (
        "Test Fund - Direct Plan - Growth", "INF000001")
    assert _fetch("SELECT nav FROM nav_history")[0][0] == pytest.approx(100.5)


def test_merge_is_idempotent(db_con):
    payload = ({111111: _scheme()}, [(111111, datetime.date(2025, 2, 1), 100.5)])
    for _ in range(3):
        amfi_sync._merge_amfi_payload(*payload, label="test")
    assert _fetch("SELECT COUNT(*) FROM schemes")[0][0] == 1
    assert _fetch("SELECT COUNT(*) FROM nav_history")[0][0] == 1


def test_merge_updates_a_changed_nav_in_place(db_con):
    """AMFI restates NAVs, so a re-downloaded overlapping range must correct the
    stored value -- without duplicating the (scheme_code, nav_date) row."""
    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 1), 100.5)], label="t")
    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 1), 102.25)], label="t")
    rows = _fetch("SELECT nav FROM nav_history WHERE scheme_code = 111111")
    assert len(rows) == 1
    assert rows[0][0] == pytest.approx(102.25)


def test_merge_does_not_let_a_derived_ter_overwrite_an_official_one(db_con):
    """The precedence rule with real consequences: 'official' TER comes from AMFI's
    dated Regulation 66 disclosure, and the NAV-merge fallback must not replace it.
    Every daily sync re-submits fallback TER fields, so if this rule broke, one
    sync would quietly downgrade every officially-sourced expense ratio."""
    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    con = connection.get_connection()
    try:
        con.execute("""UPDATE schemes SET expense_ratio = 0.42, ter_status = 'official',
                       ter_source = 'AMFI TER portal' WHERE scheme_code = 111111""")
    finally:
        con.close()

    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 2), 101.0)], label="t")

    ratio, status, source = _fetch(
        "SELECT expense_ratio, ter_status, ter_source FROM schemes WHERE scheme_code = 111111")[0]
    assert ratio == pytest.approx(0.42)
    assert status == "official"
    assert source == "AMFI TER portal"


def test_merge_applies_fallback_ter_when_none_is_official(db_con, monkeypatch):
    """The other half of the same rule -- a scheme with no official TER must still
    receive the fallback from get_scheme_cost_specs, or the precedence guard
    would just be a write block.

    get_scheme_cost_specs is stubbed because the real function always returns
    expense_ratio=None / status 'unknown', which would make this assertion pass
    for the wrong reason."""
    monkeypatch.setattr(
        amfi_sync.costs_data, "get_scheme_cost_specs",
        lambda code, name, category, plan: {
            "expense_ratio": 1.25, "ter_status": "unverified", "ter_source": "test fallback",
            "ter_source_url": None, "ter_as_of_date": None,
        })
    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    ratio, status = _fetch(
        "SELECT expense_ratio, ter_status FROM schemes WHERE scheme_code = 111111")[0]
    assert ratio == pytest.approx(1.25)
    assert status == "unverified"


def test_merge_does_not_erase_fund_house_or_category_with_a_blank(db_con):
    """A chunk download can arrive without AMC banner lines, so fund_house and
    category come through empty. Overwriting good stored values with those blanks
    would strip the fields every grouping and filter in the app depends on."""
    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    amfi_sync._merge_amfi_payload(
        {111111: _scheme(house="", category="")},
        [(111111, datetime.date(2025, 2, 2), 101.0)], label="t")
    house, category = _fetch(
        "SELECT fund_house, category FROM schemes WHERE scheme_code = 111111")[0]
    assert house == "Test AMC"
    assert category == "Equity Scheme - Large Cap Fund"


def test_merge_accepts_an_updated_fund_house(db_con):
    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    amfi_sync._merge_amfi_payload({111111: _scheme(house="Renamed AMC")},
                                  [(111111, datetime.date(2025, 2, 2), 101.0)], label="t")
    assert _fetch("SELECT fund_house FROM schemes WHERE scheme_code = 111111")[0][0] == "Renamed AMC"


def test_merge_keeps_a_known_isin_when_a_later_feed_omits_it(db_con):
    amfi_sync._merge_amfi_payload({111111: _scheme(isin="INF000001")},
                                  [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    amfi_sync._merge_amfi_payload({111111: _scheme(isin=None)},
                                  [(111111, datetime.date(2025, 2, 2), 101.0)], label="t")
    assert _fetch("SELECT isin FROM schemes WHERE scheme_code = 111111")[0][0] == "INF000001"


# --- reinvestment ISIN: clear when AMFI says none, keep when AMFI says nothing ----------

_HEADER_WITH_REINVEST = ("Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;"
                         "Scheme Name;Plan;Option;Net Asset Value;Date")
_HEADER_WITHOUT_REINVEST = "Scheme Code;ISIN Div Payout/ ISIN Growth;Scheme Name;Plan;Option;Net Asset Value;Date"


def _feed(header, *rows):
    return "Test Mutual Fund\n\n" + header + "\n" + "\n".join(rows) + "\n"


def _merge_feed(text, **kwargs):
    from app.amfi_client import AmfiClient

    schemes, navs = {}, []
    for meta, rec in AmfiClient().parse_amfi_nav_lines(text):
        schemes.setdefault(meta["scheme_code"], meta)
        navs.append((rec["scheme_code"], rec["nav_date"], rec["nav"]))
    return amfi_sync._merge_amfi_payload(schemes, navs, label="t", **kwargs)


def _reinvest(code=152965):
    return _fetch("SELECT isin_reinvestment FROM schemes WHERE scheme_code = %s", (code,))[0][0]


_IDCW_ROW = "152965;INF247L01DO0;INF247L01DP7;Digital India Fund;Direct Plan;IDCW;11.4082;24-Sep-2026"


def test_a_placeholder_in_a_present_reinvestment_column_clears_the_stored_isin(db_con):
    """The scheme genuinely lost its dividend option: AMFI's file still has the column and
    now says "-" for it. Under the old COALESCE the stale ISIN -- and the IDCW label it
    justifies -- survived every sync forever."""
    _merge_feed(_feed(_HEADER_WITH_REINVEST, _IDCW_ROW))
    assert _reinvest() == "INF247L01DP7"

    for placeholder in ("-", "", "None", "null"):
        _merge_feed(_feed(_HEADER_WITH_REINVEST, _IDCW_ROW))
        _merge_feed(_feed(_HEADER_WITH_REINVEST, _IDCW_ROW.replace("INF247L01DP7", placeholder)
                          .replace(";IDCW;", ";Growth;")))
        assert _reinvest() is None, f"placeholder {placeholder!r} must clear the stored ISIN"


def test_a_feed_without_the_reinvestment_column_keeps_the_stored_isin(db_con):
    _merge_feed(_feed(_HEADER_WITH_REINVEST, _IDCW_ROW))
    _merge_feed(_feed(_HEADER_WITHOUT_REINVEST,
                      "152965;INF247L01DO0;Digital India Fund;Direct Plan;IDCW;11.5;25-Sep-2026"))
    assert _reinvest() == "INF247L01DP7"


def test_a_new_scheme_never_stores_a_placeholder(db_con):
    """The hard requirement on the insert path: a fresh row holds NULL or a real ISIN, never
    whatever marker meant "clear" on its way through the merge."""
    rows = [f"{900000 + i};INF00000{i};{p};Fund {i};Direct Plan;Growth;10.0;24-Sep-2026"
            for i, p in enumerate(("-", "", "None", "null"))]
    _merge_feed(_feed(_HEADER_WITH_REINVEST, *rows))
    _merge_feed(_feed(_HEADER_WITHOUT_REINVEST, "910000;INF000099;Fund X;Direct Plan;Growth;10.0;24-Sep-2026"))

    stored = _fetch("SELECT scheme_code, isin_reinvestment FROM schemes ORDER BY scheme_code")
    assert len(stored) == 5
    assert all(value is None for _, value in stored), stored


def test_a_historical_merge_never_clears(db_con):
    """A blank in an old report describes the scheme then, not now -- the backfill and the
    per-AMC history merge with reinvestment_clears=False."""
    _merge_feed(_feed(_HEADER_WITH_REINVEST, _IDCW_ROW))
    _merge_feed(_feed(_HEADER_WITH_REINVEST, _IDCW_ROW.replace("INF247L01DP7", "-")),
                reinvestment_clears=False)
    assert _reinvest() == "INF247L01DP7"


def test_a_legacy_scheme_dict_without_the_flag_keeps_the_stored_isin(db_con):
    amfi_sync._merge_amfi_payload({111111: {**_scheme(), "isin_reinvestment": "INF000777"}},
                                  [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 2), 101.0)], label="t")
    assert _reinvest(111111) == "INF000777"


# --- plan/option provenance ------------------------------------------------------------


def _provenance(code=111111):
    return _fetch("SELECT plan_type, plan_source, option_type, option_source FROM schemes"
                  " WHERE scheme_code = %s", (code,))[0]


def test_a_source_is_stored_with_its_value(db_con):
    amfi_sync._merge_amfi_payload(
        {111111: {**_scheme(), "plan_source": "amfi", "option_source": "name"}},
        [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    assert _provenance() == ("Direct", "amfi", "Growth", "name")


def test_a_kept_value_keeps_its_source(db_con):
    """AMFI going silent keeps the stored value (COALESCE) -- and so must keep the source,
    or a value would end up credited to a signal that never produced it."""
    amfi_sync._merge_amfi_payload(
        {111111: {**_scheme(), "plan_source": "amfi", "option_source": "isin"}},
        [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    amfi_sync._merge_amfi_payload(
        {111111: {**_scheme(plan=None, option=None), "plan_source": None, "option_source": None}},
        [(111111, datetime.date(2025, 2, 2), 101.0)], label="t")
    assert _provenance() == ("Direct", "amfi", "Growth", "isin")


def test_a_new_value_brings_its_own_source(db_con):
    amfi_sync._merge_amfi_payload(
        {111111: {**_scheme(), "plan_source": "name", "option_source": "name"}},
        [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    amfi_sync._merge_amfi_payload(
        {111111: {**_scheme(plan="Regular", option="IDCW"), "plan_source": "amfi", "option_source": "isin"}},
        [(111111, datetime.date(2025, 2, 2), 101.0)], label="t")
    assert _provenance() == ("Regular", "amfi", "IDCW", "isin")


def test_a_value_stated_without_a_source_records_unknown_not_the_old_source(db_con):
    """The old source described the old writer. Leaving it beside a value some other caller
    just wrote would claim a provenance nobody established."""
    amfi_sync._merge_amfi_payload(
        {111111: {**_scheme(), "plan_source": "amfi", "option_source": "amfi"}},
        [(111111, datetime.date(2025, 2, 1), 100.0)], label="t")
    amfi_sync._merge_amfi_payload({111111: _scheme()},
                                  [(111111, datetime.date(2025, 2, 2), 101.0)], label="t")
    assert _provenance() == ("Direct", None, "Growth", None)


def test_the_parser_sources_reach_the_database(db_con):
    _merge_feed(_feed(_HEADER_WITH_REINVEST, _IDCW_ROW.replace(";IDCW;", ";Growth;")))
    assert _provenance(152965) == ("Direct", "amfi", "IDCW", "isin")


def test_merge_dedupes_repeated_nav_points_last_one_wins(db_con):
    """The feed can repeat a (scheme_code, nav_date) pair within one file. The
    upsert would survive it, but deduping first keeps the batch honest and matches
    the previous drop_duplicates() behaviour."""
    sch, nav = amfi_sync._merge_amfi_payload(
        {111111: _scheme()},
        [(111111, datetime.date(2025, 2, 1), 100.0),
         (111111, datetime.date(2025, 2, 1), 105.0)],
        label="t")
    assert nav == 1
    assert _fetch("SELECT nav FROM nav_history")[0][0] == pytest.approx(105.0)


def test_dedupe_nav_returns_primary_key_order(db_con):
    """Sorted output is what keeps the upsert's B-tree writes near-sequential --
    an ordering regression here is a pure-performance one, invisible in results."""
    rows = amfi_sync._dedupe_nav([
        (222, datetime.date(2025, 1, 2), 2.0),
        (111, datetime.date(2025, 3, 1), 3.0),
        (111, datetime.date(2025, 1, 1), 1.0),
    ])
    assert [(r[0], r[1]) for r in rows] == [
        (111, datetime.date(2025, 1, 1)),
        (111, datetime.date(2025, 3, 1)),
        (222, datetime.date(2025, 1, 2)),
    ]


def test_merge_stops_between_batches_and_keeps_committed_rows(db_con, monkeypatch):
    monkeypatch.setattr(bulk, "DEFAULT_BATCH_SIZE", 10)
    nav_rows = [(111111, datetime.date(2025, 1, 1) + datetime.timedelta(days=i), 100.0 + i)
                for i in range(100)]
    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return calls["n"] > 2

    _, nav = amfi_sync._merge_amfi_payload({111111: _scheme()}, nav_rows,
                                           label="t", should_stop=should_stop)
    assert nav == 20
    assert _fetch("SELECT COUNT(*) FROM nav_history")[0][0] == 20


# --- durable resume --------------------------------------------------------


@pytest.fixture(autouse=True)
def _restore_backfill_state():
    """BACKFILL_STATE is module-global; a test that runs the worker or sets should_stop
    must not hand that state to whichever test runs next."""
    saved = dict(amfi_sync.BACKFILL_STATE)
    yield
    amfi_sync.BACKFILL_STATE.clear()
    amfi_sync.BACKFILL_STATE.update(saved)


def _cells(n, year=2015):
    """The `n` oldest chunks of the real backfill grid from `year`, oldest first. Tests use
    real grid ranges because the progress count ignores keys that are off the grid."""
    return sorted(amfi_sync.generate_backfill_chunks(year, today=datetime.date(year + 1, 6, 30)))[:n]


def test_chunk_keys_stay_the_same_from_one_day_to_the_next():
    """The grid used to be counted back from today, so every key moved by a day each day:
    a backfill resumed on a later day matched none of its checkpoints and re-downloaded
    everything (the live table held 97 'done' ranges for a 49-chunk span)."""
    day1, day2 = datetime.date(2026, 9, 23), datetime.date(2026, 11, 8)
    done_on_day1 = {amfi_sync._chunk_unit(f, t) for f, t in amfi_sync.generate_backfill_chunks(2015, today=day1)
                    if amfi_sync._chunk_is_complete(t, day1)}
    keys_on_day2 = {amfi_sync._chunk_unit(f, t) for f, t in amfi_sync.generate_backfill_chunks(2015, today=day2)}
    assert len(done_on_day1) > 40
    assert done_on_day1 <= keys_on_day2


def test_the_start_year_does_not_change_a_chunks_key():
    today = datetime.date(2026, 11, 8)
    keys = lambda year: {amfi_sync._chunk_unit(f, t) for f, t in amfi_sync.generate_backfill_chunks(year, today=today)}
    assert keys(2020) <= keys(2015)


def test_chunks_tile_the_range_newest_first_without_gaps_or_overlaps():
    today = datetime.date(2026, 11, 8)
    chunks = amfi_sync.generate_backfill_chunks(2015, today=today)
    assert chunks[0][1] == today
    assert chunks[-1][0] <= datetime.date(2015, 1, 1)
    for (newer_from, _), (_, older_to) in zip(chunks, chunks[1:]):
        assert older_to == newer_from - datetime.timedelta(days=1)
    # Inclusive ranges: at most 89 days, inside AMFI's 90-day limit per request.
    assert all((t - f).days <= amfi_sync.BACKFILL_CHUNK_DAYS - 1 for f, t in chunks)
    assert amfi_sync.generate_backfill_chunks(2027, today=today) == []


def test_progress_ignores_checkpoints_written_on_the_old_moving_grid(db_con):
    con = connection.get_connection()
    try:
        for unit in ("2015-01-01..2015-01-12", "2026-06-27..2026-09-23"):
            bulk.checkpoint_mark(con, amfi_sync.BACKFILL_JOB, unit, "done")
        bulk.checkpoint_mark(con, amfi_sync.BACKFILL_JOB, amfi_sync._chunk_unit(*_cells(1)[0]), "done")
    finally:
        con.close()
    progress = amfi_sync.get_backfill_progress()
    assert progress["completed_chunks"] == 1
    assert progress["completed_units"] == [amfi_sync._chunk_unit(*_cells(1)[0])]


def test_the_chunk_holding_today_is_ingested_but_never_checkpointed(db_con, monkeypatch):
    """It is still gaining days. Checkpointed, the rest of its range would be skipped by
    every later run, and the daily sync never fills an older day."""
    monkeypatch.setattr(amfi_sync, "_now_ist", lambda: datetime.datetime(2026, 11, 8, 12, 0))
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)
    processed = []
    monkeypatch.setattr(amfi_sync, "backfill_single_chunk",
                        lambda f, t, **_: (processed.append((f, t)), (1, 5))[1])

    amfi_sync._historical_backfill_worker(2026, 2)

    newest, older = processed
    assert newest[1] == datetime.date(2026, 11, 8)
    assert amfi_sync.get_backfill_progress()["completed_units"] == [amfi_sync._chunk_unit(*older)]


def test_chunk_unit_is_derived_from_the_date_range_not_the_list_position(db_con):
    """Checkpoint keys must stay valid when the chunk list is regenerated with a
    different start year or a later end date -- an index-based key would silently
    mark the wrong ranges complete."""
    unit = amfi_sync._chunk_unit(datetime.date(2015, 1, 1), datetime.date(2015, 3, 30))
    assert unit == "2015-01-01..2015-03-30"


def test_backfill_skips_chunks_completed_in_a_previous_run(db_con, monkeypatch):
    """The whole point of the checkpoint table: a restarted backfill must not
    re-download an hour of work it already has."""
    chunks = _cells(3)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)

    con = connection.get_connection()
    try:
        bulk.checkpoint_mark(con, amfi_sync.BACKFILL_JOB,
                             amfi_sync._chunk_unit(*chunks[0]), "done", rows_written=10)
    finally:
        con.close()

    processed = []
    monkeypatch.setattr(amfi_sync, "backfill_single_chunk",
                        lambda f, t, **_: (processed.append((f, t)), (1, 5))[1])

    amfi_sync._historical_backfill_worker(2015, None)

    assert processed == chunks[1:], "the already-completed chunk should have been skipped"
    assert amfi_sync.get_backfill_status()["skipped_chunks"] == 1


def test_backfill_checkpoints_each_chunk_it_completes(db_con, monkeypatch):
    chunks = _cells(1)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)
    monkeypatch.setattr(amfi_sync, "backfill_single_chunk", lambda f, t, **_: (1, 5))

    amfi_sync._historical_backfill_worker(2015, None)
    assert amfi_sync.get_backfill_progress()["completed_chunks"] == 1


def test_backfill_does_not_checkpoint_a_failed_chunk(db_con, monkeypatch):
    """A failed chunk must be retried next run, not skipped as though done."""
    chunks = _cells(1)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)

    def boom(f, t, **_):
        raise RuntimeError("download failed")

    monkeypatch.setattr(amfi_sync, "backfill_single_chunk", boom)
    amfi_sync._historical_backfill_worker(2015, None)

    assert amfi_sync.get_backfill_progress()["completed_chunks"] == 0
    status = amfi_sync.get_backfill_status()
    assert "download failed" in status["last_error"]
    # The page used to say "completed!" for a run whose every chunk failed.
    assert (status["outcome"], status["failed_chunks"]) == ("failed", 1)


def _stores(n):
    """A chunk stub that reports `n` NAVs actually stored, through `stats` as the real one does."""
    def chunk(f, t, stats=None, **_):
        if stats is not None:
            stats["nav_changed"] = n
        return (1, 500)
    return chunk


def test_backfill_counts_rows_stored_not_rows_read(db_con, monkeypatch):
    """Re-running over held history reported millions "ingested" while storing nothing. A run
    that stores nothing also skips the closing full split scan (up to 15 minutes under the
    write lock, with Start refused all the while)."""
    chunks = _cells(2)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)
    scans = []
    monkeypatch.setattr(amfi_sync, "normalize_splits",
                        lambda **kw: (scans.append(kw), {"ok": True, "recent_ok": True, "rows_adjusted": 0})[1])
    monkeypatch.setattr(amfi_sync, "backfill_single_chunk", _stores(0))

    amfi_sync._historical_backfill_worker(2015, None)
    status = amfi_sync.get_backfill_status()
    assert (status["records_added"], status["outcome"]) == (0, "completed")
    assert status["last_progress_at"] is not None, "the page tells slow from stuck by it"
    assert scans == []


def test_a_failed_closing_split_repair_is_not_reported_as_completed(db_con, monkeypatch):
    chunks = _cells(1)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)
    monkeypatch.setattr(amfi_sync, "backfill_single_chunk", _stores(7))
    monkeypatch.setattr(amfi_sync, "normalize_splits", lambda **kw: {
        "ok": False, "recent_ok": True, "rows_adjusted": 0, "reason": "Full-history scan failed (timeout)"})

    amfi_sync._historical_backfill_worker(2015, None)
    status = amfi_sync.get_backfill_status()
    assert status["records_added"] == 7
    assert status["outcome"] == "failed" and "timeout" in status["splits_error"]


def test_a_gap_fill_that_fails_is_reported_not_swallowed(monkeypatch):
    """Once today's file lands, the newest stored date moves past the hole and nothing sees it
    as stale again, so a failed range has to be said at the time."""
    def chunk(f, t, stats=None, **_):
        if f.month == 8:
            raise RuntimeError("AMFI history report down")
        stats["nav_changed"] = 4
        return (1, 9)

    monkeypatch.setattr(amfi_sync, "backfill_single_chunk", chunk)
    filled, failed = amfi_sync._fill_missing_days(lambda _s: None, datetime.date(2026, 6, 1), datetime.date(2026, 9, 30))
    assert (filled, failed) == (4, ["2026-08-29..2026-09-30"])
    note = amfi_sync._fill_note(filled, failed)
    assert "Filled 4 NAVs" in note and "Could not fill 2026-08-29..2026-09-30" in note


def test_backfill_does_not_checkpoint_a_chunk_cut_short_by_a_stop(db_con, monkeypatch):
    """A stopped chunk committed a correct *prefix* of its rows. Marking it done
    would leave a permanent hole that no later run ever fills."""
    chunks = _cells(1)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)

    def stop_midway(f, t, **_):
        amfi_sync.stop_historical_backfill()
        return (1, 5)

    monkeypatch.setattr(amfi_sync, "backfill_single_chunk", stop_midway)
    amfi_sync._historical_backfill_worker(2015, None)

    assert amfi_sync.get_backfill_progress()["completed_chunks"] == 0
    # Cleared once the run is over: nothing else may act on a Stop meant for this run.
    assert amfi_sync.get_backfill_status()["should_stop"] is False
    assert amfi_sync.get_backfill_status()["outcome"] == "stopped"


def test_the_worker_passes_its_own_stop_check_to_each_chunk(db_con, monkeypatch):
    chunks = _cells(1)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)
    seen = {}

    def chunk(f, t, should_stop=None, **_):
        seen["before"] = should_stop()
        amfi_sync.stop_historical_backfill()
        seen["after"] = should_stop()
        return (1, 5)

    monkeypatch.setattr(amfi_sync, "backfill_single_chunk", chunk)
    amfi_sync._historical_backfill_worker(2015, None)
    assert seen == {"before": False, "after": True}


def test_a_stop_left_over_from_a_backfill_does_not_empty_a_catch_up_fill(db_con, monkeypatch):
    """The catch-up fills missed days through the same chunk path. It used to read the
    backfill's stop flag, which stayed set after a Stop, so every later fill merged nothing
    -- not one batch -- and still logged success."""
    from tests.test_nav_restatement import _report

    monkeypatch.setattr(bulk, "DEFAULT_BATCH_SIZE", 2)
    days = [datetime.date(2026, 9, 1) + datetime.timedelta(days=i) for i in range(6)]
    _with_payload(monkeypatch, _report([(500001, d, 100.0 + i) for i, d in enumerate(days)]))
    amfi_sync.BACKFILL_STATE["should_stop"] = True

    _, nav = amfi_sync.backfill_single_chunk(days[0], days[-1])

    assert nav == 6
    assert _fetch("SELECT COUNT(*) FROM nav_history WHERE scheme_code = 500001")[0][0] == 6


def test_a_failing_final_rebuild_still_releases_the_run(db_con, monkeypatch):
    """The closing summary rebuild ran unguarded, after the loop: one failure there left
    is_running set for good, so every later Start answered 409 until a restart."""
    # A run that stored rows: one that stored none skips the closing repair and rebuild.
    chunks = _cells(1)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(amfi_sync, "backfill_single_chunk", _stores(3))
    monkeypatch.setattr(amfi_sync, "normalize_splits", lambda **kw: {"ok": True, "recent_ok": True, "rows_adjusted": 0})

    def rebuild_fails():
        raise RuntimeError("rebuild failed")

    monkeypatch.setattr(db, "refresh_summary_table", rebuild_fails)
    amfi_sync._historical_backfill_worker(2015, None)

    status = amfi_sync.get_backfill_status()
    assert status["is_running"] is False
    assert "rebuild failed" in status["last_error"]
    assert status["finished_at"] is not None


class _FakeAmfi:
    """Stands in for AmfiClient so the chunk path can be driven without the network."""

    payload = ""

    def download_bulk_historical_report(self, from_date, to_date):
        return self.payload

    def parse_amfi_nav_lines(self, raw_text, default_amc=""):
        from app.amfi_client import AmfiClient

        return AmfiClient().parse_amfi_nav_lines(raw_text, default_amc)


AMFI_HTML_ERROR_PAGE = (
    "<!DOCTYPE html><html><head><title>View/Download NAV History</title></head>"
    "<body><form action='./DownloadNAVHistoryReport_Po.aspx'>" + "x" * 500 + "</form></body></html>"
)
AMFI_EMPTY_REPORT = "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\n" + " " * 120


def _with_payload(monkeypatch, payload):
    _FakeAmfi.payload = payload
    monkeypatch.setattr(amfi_sync, "AmfiClient", _FakeAmfi)


def test_a_chunk_that_downloads_no_report_is_not_checkpointed_as_done(db_con, monkeypatch):
    """AMFI serving its HTML form page (HTTP 200, parses to zero rows) must fail the
    chunk. Checkpointing it 'done' would make every later resume skip that range, so a
    whole backfill could report itself complete having ingested nothing."""
    chunks = _cells(1)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)
    _with_payload(monkeypatch, AMFI_HTML_ERROR_PAGE)

    with pytest.raises(amfi_sync.ChunkDownloadError):
        amfi_sync.backfill_single_chunk(*chunks[0])

    amfi_sync._historical_backfill_worker(2015, None)
    assert amfi_sync.get_backfill_progress()["completed_chunks"] == 0
    assert "not a NAV report" in amfi_sync.get_backfill_status()["last_error"]


def test_an_empty_download_fails_the_chunk_rather_than_completing_it(db_con, monkeypatch):
    chunks = _cells(1)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)
    _with_payload(monkeypatch, "")

    amfi_sync._historical_backfill_worker(2015, None)
    assert amfi_sync.get_backfill_progress()["completed_chunks"] == 0


def test_a_valid_report_with_no_rows_still_completes_the_chunk(db_con, monkeypatch):
    """A date range older than AMFI's own history is genuinely done: it must be
    checkpointed, or every future run would re-download it forever."""
    chunks = _cells(1, 2001)
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: chunks)
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)
    _with_payload(monkeypatch, AMFI_EMPTY_REPORT)

    assert amfi_sync.backfill_single_chunk(*chunks[0]) == (0, 0)
    amfi_sync._historical_backfill_worker(2001, None)
    assert amfi_sync.get_backfill_progress()["completed_chunks"] == 1


def test_start_backfill_with_resume_false_clears_prior_progress(db_con, monkeypatch):
    con = connection.get_connection()
    try:
        bulk.checkpoint_mark(con, amfi_sync.BACKFILL_JOB, amfi_sync._chunk_unit(*_cells(1)[0]), "done")
    finally:
        con.close()
    monkeypatch.setattr(amfi_sync, "generate_backfill_chunks", lambda start_year: [])
    monkeypatch.setattr(db, "refresh_summary_table", lambda: None)

    assert amfi_sync.get_backfill_progress()["completed_chunks"] == 1
    assert amfi_sync.start_historical_backfill(2015, resume=False) is True
    # The clear happens synchronously, before the worker thread is started.
    assert amfi_sync.get_backfill_progress()["completed_chunks"] == 0
    # Joined while this test's patches still hold: left running, the worker carried on into
    # the next test's setup and deadlocked against its table reset.
    for thread in threading.enumerate():
        if thread.name == amfi_sync.BACKFILL_THREAD_NAME:
            thread.join(timeout=60)
