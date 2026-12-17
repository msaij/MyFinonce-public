"""Putting AMFI's own NAVs back where the old split normaliser rewrote them (app/sync/nav_restore.py).

The rule it is held to: afterwards nav_history holds AMFI's figures, and every NAV reads,
split-adjusted, exactly as it did before -- or the fund is left as it was, for a person.
"""

import datetime

import pytest

from app.amfi_client import AmfiClient
from app.db import connection
from app.db import queries as db
from app.sync import nav_restore

D = datetime.date
START, END = D(2026, 9, 1), D(2026, 9, 8)
SPLIT = D(2026, 9, 5)


@pytest.fixture()
def db_con(pg_db):
    db.init_db()
    yield


def _report(rows):
    """AMFI's history-report layout, one row per (code, date, nav)."""
    lines = [
        "Open Ended Schemes ( Equity Scheme - Large Cap Fund )", "", "Test Mutual Fund", "",
        "Scheme Code;Scheme Name;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;"
        "Net Asset Value;Repurchase Price;Sale Price;Date",
    ]
    lines += [f"{code};Fund {code};-;-;{nav};0;0;{d.strftime('%d-%b-%Y')}" for code, d, nav in rows]
    return "\n".join(lines) + "\n"


def _amfi_serves(monkeypatch, rows):
    """AMFI's history: each day's request answered with that day's rows."""
    class FakeAmfi:
        def download_history_day(self, day, deadline_seconds=None):
            return _report([r for r in rows if r[1] == day])

        def parse_amfi_nav_lines(self, raw_text, default_amc=""):
            return AmfiClient().parse_amfi_nav_lines(raw_text, default_amc)

    monkeypatch.setattr(nav_restore, "AmfiClient", FakeAmfi)


def _seed(rows):
    con = connection.get_connection()
    try:
        codes = sorted({c for c, _, _ in rows})
        con.executemany("INSERT INTO schemes (scheme_code, scheme_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        [(c, f"Fund {c}") for c in codes])
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)", rows)
    finally:
        con.close()


def _read(table, code):
    con = connection.get_connection()
    try:
        return {d: n for d, n in con.execute(
            f"SELECT nav_date, nav FROM {table} WHERE scheme_code = %s ORDER BY nav_date", (code,)).fetchall()}
    finally:
        con.close()


def _days(start=START, end=END):
    return [start + datetime.timedelta(days=i) for i in range((end - start).days + 1)]


def _split_fund(code, ratio=0.1):
    """AMFI's figures for a fund that splits on SPLIT, and what the old normaliser stored:
    everything before the split multiplied by the measured ratio, rounded to 4 places."""
    raw = [(code, d, round(100.0 + i, 4) if d < SPLIT else round((100.0 + i) * ratio, 4)) for i, d in enumerate(_days())]
    measured = raw[4][2] / raw[3][2]
    stored = [(c, d, round(n * measured, 4) if d < SPLIT else n) for c, d, n in raw]
    return raw, stored


def test_a_rewritten_fund_gets_amfis_figures_back_and_reads_exactly_as_before(db_con, monkeypatch):
    raw, stored = _split_fund(501)
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    read_before = _read("nav_adjusted", 501)

    assert nav_restore.fetch(start=START, through=END)["differing"] == 4, "the four pre-split days"
    assert _read("nav_history", 501) == {d: n for _, d, n in stored}, "fetching never writes a NAV"

    assert nav_restore.check() == {"ready": 1, "mismatch": 0}
    assert _read("nav_history", 501) == {d: n for _, d, n in stored}, "the check rolls back"
    assert db.list_nav_split_events()["events"] == [], "and records no split"

    assert nav_restore.apply() == {"applied": 1, "mismatch": 0}
    assert _read("nav_history", 501) == {d: n for _, d, n in raw}, "AMFI's figures, exactly"
    after = _read("nav_adjusted", 501)
    for d, was in read_before.items():
        assert after[d] == pytest.approx(was, abs=nav_restore.READ_ABS_TOLERANCE), f"{d} reads as before"
    (event,) = db.list_nav_split_events()["events"]
    assert (event["split_date"], event["status"], event["source"]) == (SPLIT, "applied", "restore")
    log = connection.get_connection()
    try:
        logged = log.execute("SELECT nav_date, stored_nav, amfi_nav FROM nav_restore_log WHERE scheme_code = 501 "
                             "ORDER BY nav_date").fetchall()
        staged = log.execute("SELECT count(*) FROM nav_restore_staging").fetchone()[0]
    finally:
        log.close()
    assert [(d, s) for d, s, _ in logged] == [(d, n) for _, d, n in stored if d < SPLIT], "every overwritten value is kept"
    assert staged == 0


def test_a_fund_already_matching_amfi_is_not_touched(db_con, monkeypatch):
    rows = [(502, d, 50.0 + i) for i, d in enumerate(_days())]
    _seed(rows)
    _amfi_serves(monkeypatch, rows)
    assert nav_restore.fetch(start=START, through=END)["differing"] == 0
    assert nav_restore.check() == {"ready": 0, "mismatch": 0}


def test_a_small_correction_by_amfi_is_taken_and_the_fund_still_passes(db_con, monkeypatch):
    stored = [(503, d, 50.0 + i) for i, d in enumerate(_days())]
    raw = [(c, d, n * 1.01 if d == D(2026, 9, 3) else n) for c, d, n in stored]
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    nav_restore.fetch(start=START, through=END)
    assert nav_restore.apply() == {"applied": 1, "mismatch": 0}
    assert _read("nav_history", 503)[D(2026, 9, 3)] == pytest.approx(52.0 * 1.01)


def test_a_difference_that_is_no_split_leaves_the_fund_as_it_was(db_con, monkeypatch):
    """Stored 3x AMFI's figure for one day: not a clean factor, not a correction. Restoring it
    would change what the fund reads, so it waits for a person."""
    stored = [(504, d, 50.0 + i) for i, d in enumerate(_days())]
    raw = [(c, d, n / 3 if d == D(2026, 9, 3) else n) for c, d, n in stored]
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    nav_restore.fetch(start=START, through=END)

    assert nav_restore.apply() == {"applied": 0, "mismatch": 1}
    assert _read("nav_history", 504) == {d: n for _, d, n in stored}
    report = nav_restore.status()
    assert report["schemes"] == {"mismatch": 1} and report["staged_rows"] == 1, "kept staged for a later decision"


def test_a_rewrite_the_detector_would_leave_for_review_fails_the_check(db_con, monkeypatch):
    """The old normaliser rescaled across any gap; the detector now leaves a jump after a long
    silence for review. Restored, such a fund would read unadjusted -- so it is not restored."""
    days = [D(2026, 7, 1), D(2026, 7, 2), D(2026, 9, 1), D(2026, 9, 2)]
    raw = [(505, days[0], 100.0), (505, days[1], 101.0), (505, days[2], 10.2), (505, days[3], 10.3)]
    ratio = 10.2 / 101.0
    stored = [(c, d, round(n * ratio, 4) if d < days[2] else n) for c, d, n in raw]
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    nav_restore.fetch(start=days[0], through=days[3])

    assert nav_restore.check() == {"ready": 0, "mismatch": 1}
    assert _read("nav_history", 505) == {d: n for _, d, n in stored}


def test_fetching_again_skips_the_days_already_done(db_con, monkeypatch):
    raw, stored = _split_fund(506)
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    assert nav_restore.fetch(start=START, through=END)["done"] == len(_days())
    assert nav_restore.fetch(start=START, through=END) == {"done": 0, "no_data": 0, "failed": 0, "differing": 0}
    assert nav_restore.status()["days"] == {"done": len(_days())}


def test_a_row_changed_after_the_fetch_is_never_overwritten_unseen(db_con, monkeypatch):
    """The nightly re-check can correct a recent NAV between the fetch and the restore. The
    restore only replaces the figure it staged; a fund with a row changed since is left alone."""
    raw, stored = _split_fund(507)
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    nav_restore.fetch(start=START, through=END)
    con = connection.get_connection()
    try:
        con.execute("UPDATE nav_history SET nav = nav * 1.001 WHERE scheme_code = 507 AND nav_date = %s", (D(2026, 9, 2),))
    finally:
        con.close()
    changed = _read("nav_history", 507)

    assert nav_restore.apply() == {"applied": 0, "mismatch": 1}
    assert _read("nav_history", 507) == changed, "nothing written"
    con = connection.get_connection()
    try:
        sample = con.execute("SELECT sample FROM nav_restore_schemes WHERE scheme_code = 507").fetchone()[0]
    finally:
        con.close()
    assert sample[0] == {"changed_since_fetch": 1}


def test_a_zero_placeholder_amfi_has_since_filled_is_restored(db_con, monkeypatch):
    stored = [(508, d, 50.0 + i) for i, d in enumerate(_days())]
    stored[3] = (508, stored[3][1], 0.0)
    raw = [(508, d, 50.0 + i) for i, d in enumerate(_days())]
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    nav_restore.fetch(start=START, through=END)

    assert nav_restore.apply() == {"applied": 1, "mismatch": 0}
    assert _read("nav_history", 508) == {d: n for _, d, n in raw}
    con = connection.get_connection()
    try:
        logged = con.execute("SELECT nav_date, stored_nav, amfi_nav FROM nav_restore_log WHERE scheme_code = 508").fetchall()
    finally:
        con.close()
    assert logged == [(stored[3][1], 0.0, 53.0)], "the value it replaced, beside AMFI's"


def test_a_fund_whose_difference_is_explained_is_restored_when_accepted(db_con, monkeypatch):
    """A stored figure 3x AMFI's (damage the old normaliser left) fails the "reads as before"
    check, as it must; once explained and accepted, it is restored, and logged."""
    stored = [(509, d, 50.0 + i) for i, d in enumerate(_days())]
    raw = [(c, d, n / 3 if d == D(2026, 9, 3) else n) for c, d, n in stored]
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    nav_restore.fetch(start=START, through=END)

    assert nav_restore.apply() == {"applied": 0, "mismatch": 1}, "not without being accepted"
    assert nav_restore.apply(accept=[509]) == {"applied": 1, "mismatch": 0}
    assert _read("nav_history", 509) == {d: n for _, d, n in raw}
    con = connection.get_connection()
    try:
        assert con.execute("SELECT count(*) FROM nav_restore_log WHERE scheme_code = 509").fetchone()[0] == 1
    finally:
        con.close()


def test_accepting_never_overrides_a_row_changed_after_the_fetch(db_con, monkeypatch):
    raw, stored = _split_fund(510)
    _seed(stored)
    _amfi_serves(monkeypatch, raw)
    nav_restore.fetch(start=START, through=END)
    con = connection.get_connection()
    try:
        con.execute("UPDATE nav_history SET nav = nav * 1.001 WHERE scheme_code = 510 AND nav_date = %s", (D(2026, 9, 2),))
    finally:
        con.close()
    changed = _read("nav_history", 510)
    assert nav_restore.apply(accept=[510]) == {"applied": 0, "mismatch": 1}
    assert _read("nav_history", 510) == changed
