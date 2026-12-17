"""Tests for amfi_sync.restate_recent_navs -- re-verifying a trailing window of stored
NAVs against AMFI's history report.

The daily file only carries today, so without this a NAV AMFI later corrects stays wrong
forever. The hard part is not applying corrections, it is refusing the wrong ones: until
2026-11-24 nav_history was split-normalised in place, so until those funds are restored from
AMFI a pre-split row legitimately differs from AMFI's raw figure by a clean factor. Writing
the raw value back over some rows and not others plants artificial "splits", which the split
detector would record and nav_adjusted would apply to everything before them. Several tests
below exist only to pin that refusal.
"""

import datetime
import json

import pytest

from app import amfi_sync
from app.amfi_client import AmfiClient
from app.db import connection
from app.db import queries as db

TODAY = datetime.date(2026, 9, 24)
D = datetime.date


@pytest.fixture()
def db_con(pg_db, monkeypatch):
    db.init_db()
    monkeypatch.setattr(amfi_sync, "NAV_RESTATEMENT_RETRY_COOLDOWN_SECONDS", 0)
    yield


def _report(rows):
    """AMFI's history-report layout, one row per (code, date, nav)."""
    lines = [
        "Open Ended Schemes ( Equity Scheme - Large Cap Fund )",
        "",
        "Test Mutual Fund",
        "",
        "Scheme Code;Scheme Name;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;"
        "Net Asset Value;Repurchase Price;Sale Price;Date",
    ]
    lines += [f"{code};Fund {code};-;-;{nav};0;0;{d.strftime('%d-%b-%Y')}" for code, d, nav in rows]
    return "\n".join(lines) + "\n"


def _amfi_serves(monkeypatch, payload):
    """Every day's request answered with `payload` (each day keeps only its own rows), or None
    -- what the real client answers for a form page or a failed request."""
    class FakeAmfi:
        def download_history_day(self, day, deadline_seconds=None):
            return payload

        def parse_amfi_nav_lines(self, raw_text, default_amc=""):
            return AmfiClient().parse_amfi_nav_lines(raw_text, default_amc)

    monkeypatch.setattr(amfi_sync, "AmfiClient", FakeAmfi)


def _seed(schemes, navs):
    con = connection.get_connection()
    try:
        con.executemany("INSERT INTO schemes (scheme_code, scheme_name) VALUES (%s, %s)",
                        [(c, f"Fund {c}") for c in schemes])
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)", navs)
    finally:
        con.close()


def _navs(code):
    con = connection.get_connection()
    try:
        return {d: n for d, n in con.execute(
            "SELECT nav_date, nav FROM nav_history WHERE scheme_code = %s ORDER BY nav_date", (code,)).fetchall()}
    finally:
        con.close()


def _adjusted(code):
    """What returns are computed from: nav_history with recorded splits applied."""
    con = connection.get_connection()
    try:
        return {d: n for d, n in con.execute(
            "SELECT nav_date, nav FROM nav_adjusted WHERE scheme_code = %s ORDER BY nav_date", (code,)).fetchall()}
    finally:
        con.close()


def _meta():
    raw = db.get_sync_meta_values([amfi_sync.NAV_RESTATEMENT_META_KEY]).get(amfi_sync.NAV_RESTATEMENT_META_KEY)
    return json.loads(raw) if raw else None


# --- the three verdicts -----------------------------------------------------------------


def test_a_small_restatement_is_applied(db_con, monkeypatch):
    _seed([100001], [(100001, D(2026, 9, 10), 100.0)])
    _amfi_serves(monkeypatch, _report([(100001, D(2026, 9, 10), 100.5)]))  # 0.5%

    result = amfi_sync.restate_recent_navs(today=TODAY)

    assert (result["checked"], result["restated"]) == (1, 1)
    assert _navs(100001)[D(2026, 9, 10)] == pytest.approx(100.5)


def test_an_identical_nav_is_checked_but_not_counted_as_restated(db_con, monkeypatch):
    _seed([100001], [(100001, D(2026, 9, 10), 100.1234)])
    _amfi_serves(monkeypatch, _report([(100001, D(2026, 9, 10), 100.1234)]))

    result = amfi_sync.restate_recent_navs(today=TODAY)
    assert (result["checked"], result["restated"], result["suspect_count"]) == (1, 0, 0)


def test_a_split_scaled_row_is_classified_and_never_overwritten(db_con, monkeypatch):
    """Stored on the post-split basis (a tenth of AMFI's raw pre-split figure, as the
    normaliser leaves it). Overwriting it is the double-scaling hazard."""
    _seed([100002], [(100002, D(2026, 9, 10), 10.02)])
    _amfi_serves(monkeypatch, _report([(100002, D(2026, 9, 10), 100.2)]))

    result = amfi_sync.restate_recent_navs(today=TODAY)

    assert (result["split_scaled"], result["restated"], result["suspect_count"]) == (1, 0, 0)
    assert _navs(100002)[D(2026, 9, 10)] == pytest.approx(10.02)


def test_an_unexplained_large_difference_is_suspect_and_never_overwritten(db_con, monkeypatch):
    _seed([100003], [(100003, D(2026, 9, 10), 100.0)])
    _amfi_serves(monkeypatch, _report([(100003, D(2026, 9, 10), 107.53)]))  # ~7%

    result = amfi_sync.restate_recent_navs(today=TODAY)

    assert (result["suspect_count"], result["restated"], result["split_scaled"]) == (1, 0, 0)
    assert _navs(100003)[D(2026, 9, 10)] == pytest.approx(100.0)
    sample = _meta()["suspect"][0]
    assert sample == {"scheme_code": 100003, "nav_date": "2026-09-10", "stored": 100.0,
                      "amfi": 107.53, "ratio": pytest.approx(100.0 / 107.53, abs=1e-6)}


def test_a_ratio_just_off_a_clean_factor_is_suspect_not_split_scaled(db_con, monkeypatch):
    """Split scaling explains a *clean* factor only; 1% off 10x is not one."""
    _seed([100004], [(100004, D(2026, 9, 10), 10.1)])
    _amfi_serves(monkeypatch, _report([(100004, D(2026, 9, 10), 100.0)]))

    result = amfi_sync.restate_recent_navs(today=TODAY)
    assert (result["suspect_count"], result["split_scaled"]) == (1, 0)


# --- gap fill ---------------------------------------------------------------------------


def test_a_missing_day_inside_the_window_is_filled(db_con, monkeypatch):
    _seed([100005], [(100005, D(2026, 9, 9), 100.0), (100005, D(2026, 9, 11), 100.4)])
    _amfi_serves(monkeypatch, _report([(100005, D(2026, 9, 9), 100.0), (100005, D(2026, 9, 10), 100.2),
                                       (100005, D(2026, 9, 11), 100.4)]))

    result = amfi_sync.restate_recent_navs(today=TODAY)

    assert result["gap_filled"] == 1
    assert _navs(100005)[D(2026, 9, 10)] == pytest.approx(100.2)


def test_a_day_outside_the_window_or_for_an_unknown_scheme_is_not_filled(db_con, monkeypatch):
    """Outside the window is not this step's business; a scheme the schemes table has never
    seen belongs to the daily sync, which brings its metadata with it."""
    _seed([100006], [])
    _amfi_serves(monkeypatch, _report([(100006, D(2026, 8, 1), 90.0), (777777, D(2026, 9, 10), 50.0)]))

    result = amfi_sync.restate_recent_navs(today=TODAY)

    assert result["gap_filled"] == 0
    assert _navs(100006) == {} and _navs(777777) == {}


# --- the double-scaling hazard ------------------------------------------------------------

#: AMFI's raw series for a fund that splits 10:1 on 2026-09-04. Two days sit outside the
#: 30-day window; 09-02 will be missing from the database.
SPLIT_FUND = 300001
RAW = [
    (SPLIT_FUND, D(2026, 8, 10), 100.00),
    (SPLIT_FUND, D(2026, 8, 11), 100.10),
    (SPLIT_FUND, D(2026, 9, 1), 100.20),
    (SPLIT_FUND, D(2026, 9, 2), 100.30),
    (SPLIT_FUND, D(2026, 9, 3), 100.40),
    (SPLIT_FUND, D(2026, 9, 4), 10.06),
    (SPLIT_FUND, D(2026, 9, 5), 10.07),
]
OUTSIDE = [D(2026, 8, 10), D(2026, 8, 11)]


def _seed_normalised_split_fund():
    """The state a fund the old in-place normaliser rewrote is in until it is restored from
    AMFI: raw rows ingested (minus 09-02), everything before the split rescaled onto the new
    basis by the measured ratio and rounded to 4 places, as that normaliser stored it."""
    split = D(2026, 9, 4)
    ratio = 10.06 / 100.40
    _seed([SPLIT_FUND], [(c, d, round(n * ratio, 4) if d < split else n) for c, d, n in RAW if d != D(2026, 9, 2)])
    before = _navs(SPLIT_FUND)
    assert before[D(2026, 9, 1)] == pytest.approx(10.04, abs=1e-3), "fixture: pre-split rows are rescaled"
    return before


def test_restatement_over_rewritten_history_plants_no_artificial_split(db_con, monkeypatch):
    before = _seed_normalised_split_fund()
    _amfi_serves(monkeypatch, _report([r for r in RAW if r[1] not in OUTSIDE]))

    result = amfi_sync.restate_recent_navs(today=TODAY)
    found = db.record_nav_split_events()
    after = _navs(SPLIT_FUND)

    assert result["split_scaled"] == 2, "09-01 and 09-03 differ from AMFI by the split factor"
    assert result["restated"] == 0
    assert found == {"applied": 0, "review": 0}, "nothing restatement wrote looks like a split"
    for d in OUTSIDE:
        assert after[d] == before[d], f"{d} is outside the window and must be untouched"
    for d in (D(2026, 9, 1), D(2026, 9, 3)):
        assert after[d] == before[d]
    assert _adjusted(SPLIT_FUND) == before, "and every return reads the series it read before"


def test_a_missing_pre_split_day_is_not_filled_with_a_raw_value(db_con, monkeypatch):
    """09-02 is missing, and AMFI's figure for it is on the pre-split basis while its
    stored neighbours are not. Inserting it would plant two artificial splits whose product
    is not exactly 1 -- and the normaliser would rescale all earlier history by it."""
    _seed_normalised_split_fund()
    _amfi_serves(monkeypatch, _report([r for r in RAW if r[1] not in OUTSIDE]))

    result = amfi_sync.restate_recent_navs(today=TODAY)

    assert (result["gap_filled"], result["gap_skipped"]) == (0, 1)
    assert D(2026, 9, 2) not in _navs(SPLIT_FUND)


def test_the_hazard_is_real_naively_rewriting_the_window_corrupts_older_history(db_con, monkeypatch):
    """Control for the test above: what the old "just re-merge the window" approach does to
    a fund still on the rewritten basis. AMFI's raw rows inside the window beside rescaled
    ones outside it read as a 10:1 "split" at the window's edge, which is then applied to the
    older history. If this ever stops corrupting the reading, the fixture no longer exercises
    the hazard."""
    before = _seed_normalised_split_fund()

    amfi_sync._merge_amfi_payload({SPLIT_FUND: {
        "scheme_code": SPLIT_FUND, "scheme_name": f"Fund {SPLIT_FUND}", "fund_house": "", "category": "",
        "plan_type": None, "option_type": None, "isin": None}},
        [r for r in RAW if r[1] not in OUTSIDE], label="naive")
    db.record_nav_split_events()
    after = _adjusted(SPLIT_FUND)

    assert any(after[d] != pytest.approx(before[d]) for d in OUTSIDE), "rows outside the window read rescaled again"


# --- the same hazard on the history path -----------------------------------------------
#
# A NAV-history report (a Dagster partition, the catch-up's missed days) writes AMFI's raw
# history in bulk, through ingest_history_report. The API's chunked backfill used to
# overwrite every stored NAV that differed -- the naive merge above -- so each re-run
# re-planted the split cliffs it was meant to leave alone.


def _ingest(payload, frm, to):
    amfi_sync.ingest_history_report(payload, label="test history", date_range=(frm, to))


def test_a_history_report_over_normalised_history_leaves_it_alone(db_con, monkeypatch):
    before = _seed_normalised_split_fund()

    _ingest(_report(RAW), D(2026, 8, 10), D(2026, 9, 5))
    assert db.record_nav_split_events() == {"applied": 0, "review": 0}, "the report planted no split"
    after = _navs(SPLIT_FUND)

    for d, nav in before.items():
        assert after[d] == pytest.approx(nav), f"{d} was rewritten"
    # Missing, and AMFI's raw figure sits ~10x from the stored NAV on both sides: inserting
    # it would plant two artificial splits. Left out, the same as the restatement does.
    assert D(2026, 9, 2) not in after


def test_history_into_an_empty_table_keeps_a_real_split_for_the_detector(db_con, monkeypatch):
    """The guard must not mistake a real split for a scaled neighbour. Filled newest first,
    the last pre-split day meets the stored post-split day on one side only -- the shape of a
    real split -- and must go in, or the whole pre-split history would be lost."""
    _seed([SPLIT_FUND], [])
    split = D(2026, 9, 4)
    _ingest(_report([r for r in RAW if r[1] >= split]), split, D(2026, 9, 5))
    _ingest(_report([r for r in RAW if r[1] < split]), D(2026, 8, 10), split - datetime.timedelta(days=1))

    assert _navs(SPLIT_FUND) == {d: n for _, d, n in RAW}, "stored exactly as AMFI sent it"
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}
    assert _adjusted(SPLIT_FUND)[D(2026, 9, 1)] == pytest.approx(10.04, abs=1e-3)


def test_history_applies_a_small_correction_but_not_a_large_one(db_con, monkeypatch):
    _seed([400001, 400002], [(400001, D(2026, 9, 10), 100.0), (400002, D(2026, 9, 10), 100.0)])

    _ingest(_report([(400001, D(2026, 9, 10), 101.0), (400002, D(2026, 9, 10), 107.53)]), D(2026, 9, 10), D(2026, 9, 10))

    assert _navs(400001)[D(2026, 9, 10)] == pytest.approx(101.0), "a 1% restatement is applied"
    assert _navs(400002)[D(2026, 9, 10)] == pytest.approx(100.0), "a 7.5% difference is left alone"


def test_history_fills_missing_days_of_unsplit_history(db_con, monkeypatch):
    _seed([400003], [(400003, D(2026, 9, 1), 100.0), (400003, D(2026, 9, 4), 101.0)])

    _ingest(_report([(400003, D(2026, 9, d), 100.0 + (d - 1) / 3) for d in range(1, 5)]), D(2026, 9, 1), D(2026, 9, 4))

    assert sorted(_navs(400003)) == [D(2026, 9, d) for d in range(1, 5)]


# --- dry run, persistence, failure --------------------------------------------------------


def _mixed_fixture(monkeypatch):
    _seed([100001, 100002, 100003, 100005], [
        (100001, D(2026, 9, 10), 100.0), (100002, D(2026, 9, 10), 10.02),
        (100003, D(2026, 9, 10), 100.0), (100005, D(2026, 9, 9), 100.0),
    ])
    _amfi_serves(monkeypatch, _report([
        (100001, D(2026, 9, 10), 100.5), (100002, D(2026, 9, 10), 100.2),
        (100003, D(2026, 9, 10), 107.53), (100005, D(2026, 9, 9), 100.0), (100005, D(2026, 9, 10), 100.2),
    ]))


def test_a_dry_run_computes_the_same_counts_and_writes_nothing(db_con, monkeypatch):
    _mixed_fixture(monkeypatch)
    before = {c: _navs(c) for c in (100001, 100002, 100003, 100005)}

    dry = amfi_sync.restate_recent_navs(dry_run=True, today=TODAY)

    assert {c: _navs(c) for c in before} == before
    assert _meta() is None, "a dry run must not pose as the last real run"
    real = amfi_sync.restate_recent_navs(today=TODAY)
    for key in ("checked", "restated", "gap_filled", "split_scaled", "suspect_count"):
        assert dry[key] == real[key], key
    assert dry["dry_run"] is True


def test_the_persisted_summary_has_exactly_the_shape_the_audit_reads(db_con, monkeypatch):
    _mixed_fixture(monkeypatch)
    amfi_sync.restate_recent_navs(today=TODAY)
    meta = _meta()

    assert set(meta) == {"ran_at", "window_days", "checked", "restated", "gap_filled",
                         "split_scaled", "suspect_count", "suspect"}
    assert datetime.datetime.fromisoformat(meta["ran_at"])
    assert (meta["window_days"], meta["checked"], meta["restated"], meta["gap_filled"],
            meta["split_scaled"], meta["suspect_count"]) == (30, 4, 1, 1, 1, 1)
    assert set(meta["suspect"][0]) == {"scheme_code", "nav_date", "stored", "amfi", "ratio"}
    assert isinstance(meta["suspect"][0]["scheme_code"], int)


def test_the_suspect_sample_is_capped_at_fifty(db_con, monkeypatch):
    codes = list(range(500000, 500060))
    _seed(codes, [(c, D(2026, 9, 10), 100.0) for c in codes])
    _amfi_serves(monkeypatch, _report([(c, D(2026, 9, 10), 130.0) for c in codes]))

    amfi_sync.restate_recent_navs(today=TODAY)
    meta = _meta()
    assert meta["suspect_count"] == 60 and len(meta["suspect"]) == 50


def test_a_failed_day_is_skipped_and_the_rest_still_reconciled(db_con, monkeypatch):
    """The window is fetched a day at a time; one day failing must not throw away the others
    -- and must not be mistaken for "AMFI has no NAVs that day" either."""
    _seed([100001], [(100001, D(2026, 9, 10), 100.0), (100001, D(2026, 9, 22), 100.0)])
    good = _report([(100001, D(2026, 9, 10), 100.5), (100001, D(2026, 9, 22), 100.5)])

    class FlakyAmfi:
        def download_history_day(self, day, deadline_seconds=None):
            return None if day == D(2026, 9, 22) else good

        def parse_amfi_nav_lines(self, raw_text, default_amc=""):
            return AmfiClient().parse_amfi_nav_lines(raw_text, default_amc)

    monkeypatch.setattr(amfi_sync, "AmfiClient", FlakyAmfi)
    result = amfi_sync.restate_recent_navs(today=TODAY)

    assert result["ok"] is True and result["failed_ranges"] == ["2026-09-22"]
    assert (result["checked"], result["restated"]) == (1, 1)
    assert _navs(100001) == {D(2026, 9, 10): pytest.approx(100.5), D(2026, 9, 22): pytest.approx(100.0)}


def test_an_unusable_download_writes_nothing_and_reports_failure(db_con, monkeypatch):
    """AMFI's history endpoint has been seen serving its own HTML form with HTTP 200, which
    the client answers as None (classify_history_body, tested in test_amfi_client_parsing)."""
    _seed([100001], [(100001, D(2026, 9, 10), 100.0)])
    _amfi_serves(monkeypatch, None)

    result = amfi_sync.restate_recent_navs(today=TODAY)

    assert result["ok"] is False and result["checked"] == 0
    assert _meta() is None
    assert _navs(100001)[D(2026, 9, 10)] == pytest.approx(100.0)


class TestFetchingTheDays:
    """One request per day, every scheme type at once, as everywhere NAV history is fetched;
    a failed day is retried once, after the rest, instead of at once (where the portal's form
    page came straight back)."""

    def _client(self, monkeypatch, answer):
        calls = []

        class Amfi:
            def download_history_day(self, day, deadline_seconds=None):
                calls.append(day)
                return answer(day, calls.count(day))

            def parse_amfi_nav_lines(self, raw_text, default_amc=""):
                return AmfiClient().parse_amfi_nav_lines(raw_text, default_amc)

        monkeypatch.setattr(amfi_sync, "AmfiClient", Amfi)
        return calls

    def test_every_day_of_the_window_is_asked_for_once(self, db_con, monkeypatch):
        calls = self._client(monkeypatch, lambda day, n: _report([]))
        amfi_sync.restate_recent_navs(today=TODAY)
        window = amfi_sync.NAV_RESTATEMENT_WINDOW_DAYS
        assert calls == [TODAY - datetime.timedelta(days=window - i) for i in range(window + 1)]

    def test_a_day_failing_once_is_recovered_in_the_second_pass(self, db_con, monkeypatch):
        _seed([100001], [(100001, D(2026, 9, 22), 100.0)])
        good = _report([(100001, D(2026, 9, 22), 100.5)])
        calls = self._client(monkeypatch, lambda day, n: None if (day == D(2026, 9, 22) and n == 1) else good)
        result = amfi_sync.restate_recent_navs(today=TODAY)
        assert result["failed_ranges"] == []
        assert result["restated"] == 1
        assert calls[-1] == D(2026, 9, 22), "retried last, after every other day"
        assert len(calls) == len(set(calls)) + 1, "a good day is never fetched again"

    def test_amfis_no_data_for_a_day_is_not_a_failure(self, db_con, monkeypatch):
        """A market holiday: the client answers the empty report, which adds nothing."""
        from app.amfi_client import EMPTY_HISTORY_REPORT

        self._client(monkeypatch, lambda day, n: EMPTY_HISTORY_REPORT)
        result = amfi_sync.restate_recent_navs(today=TODAY)
        assert result["failed_ranges"] == [] and result["checked"] == 0
