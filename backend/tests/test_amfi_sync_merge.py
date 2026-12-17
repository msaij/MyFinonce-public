"""Tests for the single AMFI merge path (_merge_amfi_payload), introduced when the three
duplicated staging-table merges were replaced by primary-key upserts (see db/bulk.py), how
a NAV-history report is stored through it, and the catch-up's missed-day fill.

test_amfi_sync_write_path.py already covers sync_daily_nav end-to-end through
the real parser; this file goes at the merge's *semantics* directly -- the
precedence rules that used to live inside a wall of correlated subqueries and
now live in SCHEME_UPDATE, where a mistake is much quieter.
"""

import datetime

import pytest

from app.sync import jobs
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


# --- the catch-up's missed days -------------------------------------------------
#
# Fetched one day at a time, every scheme type at once, exactly as a NAV-history partition
# is (app/sync/nav_history.fetch_day). The API's chunked backfill these tests used to cover
# is gone: the NAV history is Dagster's (tests/test_orchestration_nav_history.py).


def _fetching(monkeypatch, fail_on=()):
    """fetch_day stubbed: each day gets one row for scheme 500001, except those in `fail_on`."""
    from tests.test_nav_restatement import _report
    from app.sync.nav_history import DayFetchFailed, FetchedDay

    asked = []

    def fetch(client, day, **_):
        asked.append(day)
        if day in fail_on:
            raise DayFetchFailed(f"AMFI sent no NAV-history report for {day} in 4 requests")
        return FetchedDay(day, _report([(500001, day, 100.0 + day.day)]), 1)

    monkeypatch.setattr(amfi_sync, "fetch_day", fetch)
    return asked


def test_missed_days_are_fetched_one_day_at_a_time_and_stored(db_con, monkeypatch):
    """From the newest stored day, which can be partial (a weekend carries only the liquid
    funds), up to the day before the expected one, which today's file brings."""
    asked = _fetching(monkeypatch)
    steps = []
    filled, failed = amfi_sync._fill_missing_days(lambda name, detail="": steps.append(detail),
                                                  datetime.date(2026, 9, 1), datetime.date(2026, 9, 4))
    assert asked == [datetime.date(2026, 9, d) for d in (1, 2, 3)]
    assert (filled, failed) == (3, [])
    assert _fetch("SELECT COUNT(*) FROM nav_history WHERE scheme_code = 500001")[0][0] == 3
    assert steps[0] == "2026-09-01 (to 2026-09-03)"


def test_a_missed_day_that_fails_is_reported_not_swallowed(db_con, monkeypatch):
    """Once today's file lands, the newest stored date moves past the hole and nothing sees
    it as stale again, so a failed day has to be said at the time. The days around it are
    still stored."""
    _fetching(monkeypatch, fail_on={datetime.date(2026, 9, 2)})
    filled, failed = amfi_sync._fill_missing_days(lambda *_: None, datetime.date(2026, 9, 1), datetime.date(2026, 9, 4))
    assert (filled, failed) == (2, ["2026-09-02"])
    note = jobs._fill_note(filled, failed)
    assert "Filled 2 NAVs" in note and "Could not fill 2026-09-02" in note
    assert "re-check" in note and "backfill" not in note.lower()


def test_nothing_is_fetched_when_at_most_a_day_behind(monkeypatch):
    asked = _fetching(monkeypatch)
    assert amfi_sync._fill_missing_days(lambda *_: None, datetime.date(2026, 9, 3), datetime.date(2026, 9, 4)) == (0, [])
    assert amfi_sync._fill_missing_days(lambda *_: None, None, datetime.date(2026, 9, 4)) == (0, [])
    assert asked == []


def test_a_history_report_never_overwrites_what_is_stored_about_a_scheme(db_con):
    """22 Nov 2026: history windows rewrote today's names, plans and SEBI categories with the
    report's old ones. A history report may add a scheme and fill a blank, nothing more."""
    con = connection.get_connection()
    try:
        con.execute("""INSERT INTO schemes (scheme_code, scheme_name, fund_house, category, plan_type, plan_source,
                                            option_type, option_source, isin)
                       VALUES (111111, 'Fund A - Direct Plan - Growth', 'A Mutual Fund',
                               'Equity Scheme - Large Cap Fund', 'Direct', 'amfi', 'Growth', 'amfi', 'INF111'),
                              (222222, 'Fund B', NULL, NULL, NULL, NULL, NULL, NULL, NULL)""")
    finally:
        con.close()
    old_report = (
        "Scheme Code;Scheme Name;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Repurchase Price;Sale Price;Date\n"
        "Open Ended Schemes ( Income )\n\nOld Name Mutual Fund\n\n"
        "111111;Fund A Regular Plan Dividend 2010 name;INF999;-;10.5;;;05-Jan-2010\n"
        "222222;Fund B 2010 name;INF222;-;11.5;;;05-Jan-2010\n"
        "333333;Fund C, closed in 2012;INF333;-;12.5;;;05-Jan-2010\n"
    )
    amfi_sync.ingest_history_report(old_report, label="test history")
    con = connection.get_connection()
    try:
        rows = {r[0]: r[1:] for r in con.execute(
            "SELECT scheme_code, scheme_name, fund_house, category, plan_type, option_type, isin FROM schemes").fetchall()}
        navs = con.execute("SELECT count(*) FROM nav_history").fetchone()[0]
    finally:
        con.close()
    assert rows[111111] == ("Fund A - Direct Plan - Growth", "A Mutual Fund", "Equity Scheme - Large Cap Fund",
                            "Direct", "Growth", "INF111"), "stored metadata was overwritten by an old report"
    # Blanks are filled; the name, already stored, is not replaced.
    assert rows[222222][0] == "Fund B"
    assert rows[222222][1] == "Old Name Mutual Fund" and rows[222222][5] == "INF222"
    # A scheme the database does not know is added from the report.
    assert rows[333333][0] == "Fund C, closed in 2012"
    assert navs == 3


def test_a_history_report_turns_other_into_idcw_only_on_a_real_reinvestment_isin(db_con):
    """23 Nov 2026: the backfill filled in reinvestment ISINs for five closed UTI dividend
    options and left them "Other". A real reinvestment ISIN of the scheme's own settles it;
    a repeated main ISIN, a placeholder, or a stated Growth does not move."""
    con = connection.get_connection()
    try:
        con.execute("""INSERT INTO schemes (scheme_code, scheme_name, option_type, option_source, isin) VALUES
                       (126630, 'UTI FTIF - Annual Div Option', 'Other', NULL, 'INF789F010T0'),
                       (106526, 'PineBridge - Bonus Option', 'Other', NULL, 'INF178L01BX2'),
                       (129286, 'IL&FS Series 1B', 'Other', NULL, 'INF613Q01033'),
                       (111111, 'Fund A - Growth', 'Growth', 'amfi', 'INF111111111')""")
    finally:
        con.close()
    report = (
        "Scheme Code;Scheme Name;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Repurchase Price;Sale Price;Date\n"
        "Close Ended Schemes ( Income )\n\nA Mutual Fund\n\n"
        "126630;UTI FTIF - Annual Div Option;INF789F010T0;INF789F011T8;10.5;;;05-Jan-2014\n"
        "106526;PineBridge - Bonus Option;INF178L01BX2;INF178L01BX2;11.5;;;05-Jan-2014\n"
        "129286;IL&FS Series 1B;INF613Q01033;Redeemed;12.5;;;05-Jan-2014\n"
        "111111;Fund A - Growth;INF111111111;INF111111129;13.5;;;05-Jan-2014\n"
    )
    amfi_sync.ingest_history_report(report, label="test history")
    stored = {r[0]: r[1:] for r in _fetch("SELECT scheme_code, option_type, option_source, isin_reinvestment FROM schemes")}
    assert stored[126630] == ("IDCW", "isin", "INF789F011T8")
    assert stored[106526][:2] == ("Other", None), "a repeated main ISIN is no reinvestment ISIN"
    assert stored[129286][:2] == ("Other", None), "a placeholder is no reinvestment ISIN"
    assert stored[111111][:2] == ("Growth", "amfi"), "history never overrides a stated option"


def test_the_migration_relabels_other_only_on_a_real_reinvestment_isin(db_con):
    from app.db import migrate

    con = connection.get_connection()
    try:
        con.execute("""INSERT INTO schemes (scheme_code, scheme_name, option_type, isin, isin_reinvestment) VALUES
                       (1, 'Div Option', 'Other', 'INF789F010T0', 'INF789F011T8'),
                       (2, 'Bonus Option', 'Other', 'INF178L01BX2', 'INF178L01BX2'),
                       (3, 'Redeemed', 'Other', 'INF613Q01033', 'Redeemed'),
                       (4, 'Growth', 'Growth', 'INF111111111', 'INF111111129'),
                       (5, 'Unknown', 'Other', 'INF222222222', NULL)""")
        con.execute(migrate.OTHER_WITH_REINVESTMENT_ISIN_SQL)
        con.execute(migrate.OTHER_WITH_REINVESTMENT_ISIN_SQL)  # idempotent
    finally:
        con.close()
    stored = dict(_fetch("SELECT scheme_code, option_type FROM schemes"))
    assert stored == {1: "IDCW", 2: "Other", 3: "Other", 4: "Growth", 5: "Other"}


def test_the_daily_file_still_updates_names_and_plans(db_con):
    """The daily file is today's word on a scheme: it keeps overwriting, as before."""
    con = connection.get_connection()
    try:
        con.execute("INSERT INTO schemes (scheme_code, scheme_name, plan_type) VALUES (111111, 'Old name', 'Regular')")
    finally:
        con.close()
    amfi_sync._merge_amfi_payload(
        {111111: {"scheme_code": 111111, "scheme_name": "New name", "fund_house": "A", "category": "C",
                  "plan_type": "Direct", "option_type": "Growth", "isin": "INF1", "isin_reinvestment": None}},
        [(111111, datetime.date(2026, 11, 20), 10.0)], label="test daily")
    con = connection.get_connection()
    try:
        assert con.execute("SELECT scheme_name, plan_type FROM schemes WHERE scheme_code = 111111").fetchone() == ("New name", "Direct")
    finally:
        con.close()


def test_rows_dated_outside_the_asked_range_are_not_stored(db_con):
    report = ("Scheme Code;Scheme Name;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Repurchase Price;Sale Price;Date\n"
              "111111;Fund A;INF111;-;10.5;;;02-Jan-2018\n"
              "111111;Fund A;INF111;-;10.6;;;03-Jan-2018\n"
              "111111;Fund A;INF111;-;99.9;;;15-Jan-2018\n")
    stats = {}
    _, navs = amfi_sync.ingest_history_report(report, label="t", stats=stats,
                                              date_range=(datetime.date(2018, 1, 1), datetime.date(2018, 1, 10)))
    assert navs == 2
    assert (stats["outside_range"], stats["distinct_dates"], stats["first_date"], stats["last_date"]) == (1, 2, "2018-01-02", "2018-01-03")
    con = connection.get_connection()
    try:
        assert con.execute("SELECT max(nav_date) FROM nav_history").fetchone()[0] == datetime.date(2018, 1, 3)
    finally:
        con.close()
