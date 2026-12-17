"""Unit splits: recorded as events, applied when NAVs are read, never written into nav_history.

A fund occasionally redenominates its units -- a Rs 1000 liquid fund rebasing to Rs 100, an
ETF splitting 10:1. The NAV drops by that factor overnight with no loss to the holder, so
every return spanning the date must be computed from a split-adjusted series. Left raw, the
ratio reads as a ~-90% collapse: DSP Gold ETF's 10:1 split on 2026-08-28 was published across
the app as the market's worst performer at -90.6%.

The adjustment used to be written into nav_history, so the stored history of every fund that
ever split stopped matching AMFI's. Now nav_history keeps AMFI's figures, nav_split_events
records each split, and the nav_adjusted view applies them.
"""

import datetime

import pytest

from app.db import connection
from app.db import queries as db

START = datetime.date(2026, 1, 1)


@pytest.fixture()
def db_con(pg_db):
    db.init_db()
    yield


def _seed(scheme_code: int, name: str, navs: list[float], category: str = "Other Scheme - Other ETFs") -> None:
    """NAVs on consecutive days from START."""
    _seed_dated(scheme_code, name, list(enumerate(navs)), category)


def _seed_dated(scheme_code: int, name: str, navs: list[tuple[int, float]],
                category: str = "Other Scheme - Other ETFs") -> None:
    """NAVs on chosen days after START, for gaps consecutive days cannot make."""
    con = connection.get_connection()
    con.execute(
        "INSERT INTO schemes (scheme_code, scheme_name, fund_house, category, plan_type, option_type) "
        "VALUES (%s, %s, 'Test AMC', %s, 'Regular', 'Growth')",
        (scheme_code, name, category),
    )
    con.executemany(
        "INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)",
        [(scheme_code, START + datetime.timedelta(days=d), nav) for d, nav in navs],
    )
    con.close()


def _query(sql: str, params: tuple) -> list:
    con = connection.get_connection()
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def _raw(scheme_code: int) -> list[float]:
    return [float(r[0]) for r in _query("SELECT nav FROM nav_history WHERE scheme_code = %s ORDER BY nav_date", (scheme_code,))]


def _adjusted(scheme_code: int) -> list[float]:
    return [float(r[0]) for r in _query("SELECT nav FROM nav_adjusted WHERE scheme_code = %s ORDER BY nav_date", (scheme_code,))]


def _events(scheme_code: int) -> list[tuple]:
    return _query("SELECT split_date, status, ratio, nominal_factor, reason FROM nav_split_events "
                  "WHERE scheme_code = %s ORDER BY split_date", (scheme_code,))


def test_a_ten_to_one_split_is_recorded_and_applied_on_read_with_amfis_navs_untouched(db_con):
    """The shape of the real DSP Gold ETF event: 152.38 -> 15.34 overnight."""
    navs = [151.31, 154.34, 152.38, 15.34, 14.99, 14.77]
    _seed(101, "Test Gold ETF", navs)

    assert db.record_nav_split_events() == {"applied": 1, "review": 0}

    assert _raw(101) == navs, "nav_history holds AMFI's figures, untouched"
    (split_date, status, ratio, nominal, reason), = _events(101)
    assert split_date == START + datetime.timedelta(days=3) and status == "applied" and reason is None
    assert ratio == pytest.approx(15.34 / 152.38) and nominal == pytest.approx(0.1)
    adjusted = _adjusted(101)
    # Every NAV before the split is put on today's unit basis by the measured ratio, so the
    # last pre-split NAV lands exactly on the first post-split one.
    assert adjusted[:3] == pytest.approx([15.2323, 15.5373, 15.3400], abs=1e-3)
    assert adjusted[3:] == pytest.approx([15.34, 14.99, 14.77]), "post-split NAVs read exactly as published"
    assert (adjusted[-1] / adjusted[0] - 1) * 100 == pytest.approx(-3.0, abs=1.0), "a real return"


def test_running_it_twice_records_nothing_new(db_con):
    """This runs after every sync."""
    _seed(102, "Test Gold ETF", [151.31, 154.34, 152.38, 15.34, 14.99])
    db.record_nav_split_events()
    assert db.record_nav_split_events() == {"applied": 0, "review": 0}
    assert len(_events(102)) == 1


def test_an_ordinary_bad_day_is_never_treated_as_a_split(db_con):
    """-8% in a day is a market move, not a redenomination."""
    _seed(103, "Test Equity Fund", [100.0, 92.0, 93.5, 91.0])
    assert db.record_nav_split_events() == {"applied": 0, "review": 0}
    assert _adjusted(103) == [100.0, 92.0, 93.5, 91.0]


def test_a_segregated_portfolios_recovery_payout_is_recorded_as_rejected(db_con):
    """A side-pocket settles with a lump-sum recovery that can land near a clean ratio.
    Applying it would fabricate continuous history for a payout that really happened, and it
    is never a split, so it waits on no one: on record as rejected, with the reason."""
    _seed(104, "Test Credit Risk Fund - Segregated Portfolio 1", [100.0, 101.0, 10.1, 10.2])
    assert db.record_nav_split_events() == {"applied": 0, "review": 0}
    (_d, status, _r, _n, reason), = _events(104)
    assert status == "rejected" and "Segregated portfolio" in reason
    assert _adjusted(104) == [100.0, 101.0, 10.1, 10.2], "a rejected split is not applied"


def test_only_the_split_fund_reads_differently(db_con):
    _seed(105, "Split Fund", [1000.0, 1010.0, 101.0, 102.0])
    _seed(106, "Quiet Fund", [50.0, 50.5, 51.0, 51.5])
    db.record_nav_split_events()

    assert _adjusted(106) == [50.0, 50.5, 51.0, 51.5]
    # 101 / 1010 = 0.1 exactly, so the two pre-split NAVs read as 100 and 101.
    assert _adjusted(105)[:2] == pytest.approx([100.0, 101.0], abs=1e-9)


def test_two_splits_compound_on_the_navs_before_both(db_con):
    """A 10:1 split, then a 1:100 consolidation: the oldest NAVs are put on today's basis by both."""
    _seed(107, "Twice Split Fund", [100.0, 10.0, 10.1, 1010.0, 1020.0])
    assert db.record_nav_split_events() == {"applied": 2, "review": 0}
    assert _adjusted(107) == pytest.approx([1000.0, 1000.0, 1010.0, 1010.0, 1020.0], abs=1e-9)
    assert _raw(107) == [100.0, 10.0, 10.1, 1010.0, 1020.0]


DEBT = "Debt Scheme - Floater Fund"


def test_a_debt_funds_halving_that_is_not_exact_is_a_write_down_and_stands(db_con):
    """DHFL Pramerica Floating Rate fell x0.516 on 2019-06-04: a credit write-down, a real loss.
    Applied as a 2:1 split, it would vanish from every return."""
    _seed(108, "Test Floating Rate Fund", [20.90, 20.92, 10.80, 10.81], category=DEBT)
    assert db.record_nav_split_events() == {"applied": 0, "review": 0}
    (_d, status, _r, nominal, reason), = _events(108)
    assert status == "rejected" and nominal == 0.5 and "write-down" in reason
    assert _adjusted(108) == [20.90, 20.92, 10.80, 10.81], "the loss stands, as AMFI published it"


def test_a_debt_funds_exact_halving_is_a_change_of_unit_size(db_con):
    """Sundaram Short Term Debt, x0.5000 on 2013-12-24: a debt fund moves under 0.1% a day,
    so only a unit change lands on the factor."""
    _seed(109, "Test Short Term Debt Fund", [21.3900, 21.3955, 10.6978, 10.70], category=DEBT)
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}


def test_a_debt_fund_reset_to_rs_10_is_a_change_of_unit_size(db_con):
    _seed(110, "Test Income Fund", [31.10, 31.1035, 10.0000, 10.0012], category=DEBT)
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}


def test_an_equity_etfs_1_to_5_split_is_applied_though_the_day_also_moved(db_con):
    """Motilal Oswal Nifty 200 Momentum 30 ETF, x0.2023 on 2022-08-16: an equity fund cannot
    lose four fifths in a day, so a clean step there is a change of unit size."""
    _seed(111, "Test Momentum ETF", [187.5, 188.9862, 38.2311, 38.4])
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}


def test_detection_reports_the_events_without_recording_them(db_con):
    _seed(108, "Split Fund", [1000.0, 1010.0, 101.0])
    con = connection.get_connection()
    try:
        events = db.find_nav_split_events(con)
    finally:
        con.close()
    assert len(events) == 1
    assert events[0]["scheme_code"] == 108 and events[0]["ratio"] == pytest.approx(0.1, abs=0.005)
    assert events[0]["prev_nav"] == 1010.0 and events[0]["nav"] == 101.0
    assert _events(108) == [], "finding is not recording"


def test_a_decision_is_never_overwritten_by_detection(db_con):
    """A person rejected a detected split (it was a real loss, say): later scans leave it."""
    _seed(109, "Test Fund", [100.0, 101.0, 10.1, 10.2])
    db.record_nav_split_events()
    con = connection.get_connection()
    con.execute("UPDATE nav_split_events SET status = 'rejected', source = 'manual' WHERE scheme_code = 109")
    con.close()

    assert db.record_nav_split_events() == {"applied": 0, "review": 0}
    assert _events(109)[0][1] == "rejected"
    assert _adjusted(109) == [100.0, 101.0, 10.1, 10.2], "a rejected split is not applied"


# --- zero placeholders and long silences ----------------------------------------------------
#
# AMFI's history carries a zero NAV on some days. Compared with the zero, a split beside one
# was never seen: Tata Ultra Short to Short Term Fund's 100x consolidation on 2012-07-03 (the
# day after a zero) stood as a +40,935% return at the top of the Overview's peer ranking.


def test_a_split_next_to_a_zero_nav_is_found_and_applied(db_con):
    """The Tata shape: 16.461, then a zero placeholder, then 1647.7584 -- Rs 10 units into Rs 1000."""
    navs = [16.43, 16.461, 0.0, 1647.7584, 1648.02]
    _seed(401, "Test Ultra Short Fund", navs)
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}

    assert _raw(401) == navs
    (split_date, status, _ratio, nominal, _reason), = _events(401)
    assert split_date == START + datetime.timedelta(days=3) and status == "applied" and nominal == 100.0
    adjusted = _adjusted(401)
    # Ratio 1647.7584 / 16.461 = 100.1007, measured against the last positive NAV.
    assert adjusted[:2] == pytest.approx([1644.6553, 1647.7584], abs=1e-3)
    assert adjusted[2] == 0.0, "the placeholder stays a placeholder"
    assert adjusted[3:] == pytest.approx([1647.7584, 1648.02])


def test_a_jump_after_a_long_silence_is_not_applied(db_con):
    """Two Escorts FMPs came back after six years of zeros at about twice their old NAV. That
    is growth over a gap, not a redenomination; applying it would invent history."""
    _seed_dated(402, "Test Fixed Maturity Plan", [(0, 11.05), (1, 11.06), (30, 0.0), (2000, 22.11), (2001, 22.12)])
    assert db.record_nav_split_events() == {"applied": 0, "review": 0}
    assert _events(402)[0][1] == "rejected" and "1999 days" in _events(402)[0][4]
    assert _adjusted(402)[:2] == [11.05, 11.06], "AMFI's figures stand"


def test_a_tenfold_step_across_a_few_missing_weeks_is_still_a_split(db_con):
    """AMFI's history skips a week or two here and there; nothing moves 10x in a month."""
    _seed_dated(404, "Test Gold ETF", [(0, 151.0), (1, 152.38), (20, 15.4), (21, 15.3)])
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}
    assert _adjusted(404)[1] == pytest.approx(15.4, abs=1e-9)


def test_a_split_across_an_ordinary_closure_is_still_applied(db_con):
    """A long weekend plus a holiday sits between two NAVs all the time."""
    _seed_dated(403, "Test Gold ETF", [(0, 151.0), (1, 152.38), (5, 15.34), (6, 15.2)])
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}
    assert _adjusted(403)[1] == pytest.approx(15.34, abs=1e-9)


# --- scoped scans ---------------------------------------------------------------------------
#
# Scanning all history (37M rows) for split events ran up against the 60s statement timeout
# and was cancelled on three nightly refreshes in a week. The nightly run scans a recent
# window; a full scan, with its own longer timeout, still runs weekly and after a backfill.


def test_a_windowed_scan_records_a_recent_split_and_leaves_older_history_unscanned(db_con):
    # Day 2 is an old 10:1 split; day 7 a recent one.
    _seed(301, "Old split fund", [100.0, 101.0, 10.1, 10.2, 10.3, 10.4, 10.5, 10.6])
    _seed(302, "Recent split fund", [50.0, 50.5, 51.0, 51.5, 52.0, 52.5, 53.0, 5.31])

    db.record_nav_split_events(since=START + datetime.timedelta(days=5))

    assert _events(301) == [], "an event before the window is not scanned"
    assert len(_events(302)) == 1, "the recent event is recorded"
    assert _adjusted(302)[0] == pytest.approx(5.01, abs=0.01), "and applies to all history before it"


def test_a_windowed_scan_compares_its_first_day_with_the_nav_before_it(db_con):
    """A split ON the window's first day: compared with nothing, it was missed."""
    _seed(304, "Edge split fund", [100.0, 101.0, 102.0, 10.3, 10.4])
    assert db.record_nav_split_events(since=START + datetime.timedelta(days=3)) == {"applied": 1, "review": 0}


def test_a_full_scan_still_finds_what_a_window_cannot(db_con):
    _seed(303, "Old split fund", [100.0, 101.0, 10.1, 10.2])
    assert db.record_nav_split_events(since=START + datetime.timedelta(days=3)) == {"applied": 0, "review": 0}
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}
    assert _adjusted(303)[1] == pytest.approx(10.1, abs=1e-9)


def test_a_full_scan_runs_under_a_longer_statement_timeout(db_con, monkeypatch):
    seen = {}
    real = db.find_nav_split_events

    def spy(con, since=None):
        seen["timeout"] = con.execute("SHOW statement_timeout").fetchone()[0]
        return real(con, since)

    monkeypatch.setattr(db, "find_nav_split_events", spy)
    db.record_nav_split_events()
    assert seen["timeout"] == "15min"
    # The pool resets it before the connection is lent out again.
    con = connection.get_connection()
    try:
        assert con.execute("SHOW statement_timeout").fetchone()[0] == "1min"
    finally:
        con.close()


# --- errors AMFI publishes and corrects ------------------------------------------------------
#
# A split moves the level for good; a wrong figure is corrected the next day. Quant Large & Mid
# Cap published a wrong NAV on 2015-05-27, and the step back the next day (x0.524) passed for
# 1:2: applied as a split, it halved nine years of the fund's history.


def _add_navs(code: int, rows: list[tuple[int, float]]) -> None:
    con = connection.get_connection()
    try:
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)",
                        [(code, START + datetime.timedelta(days=d), nav) for d, nav in rows])
    finally:
        con.close()


def test_a_figure_published_in_error_and_corrected_the_next_day_is_not_a_split(db_con):
    navs = [100.0, 101.0, 202.0, 101.5, 102.0]  # day 2 doubled, day 3 back
    _seed(501, "Test Equity Fund", navs)
    assert db.record_nav_split_events() == {"applied": 0, "review": 0}
    assert [e[1] for e in _events(501)] == ["rejected", "rejected"]
    assert "AMFI published in error" in _events(501)[0][4]
    assert _adjusted(501) == navs, "nothing applied: the series reads as AMFI published it"


def test_an_error_on_the_latest_nav_is_rejected_once_the_next_nav_corrects_it(db_con):
    """On the day it lands, an error looks exactly like a split; the next NAV tells them apart."""
    # A misplaced decimal point: 1010.0 for 101.0.
    _seed(502, "Test Equity Fund", [100.0, 101.0, 1010.0])
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}

    _add_navs(502, [(3, 101.5)])
    db.record_nav_split_events()
    assert [e[1] for e in _events(502)] == ["rejected", "rejected"]
    assert _adjusted(502) == [100.0, 101.0, 1010.0, 101.5]


def test_a_persons_decision_stands_whatever_later_navs_show(db_con):
    _seed(503, "Test Equity Fund", [100.0, 101.0, 1010.0])
    db.record_nav_split_events()
    con = connection.get_connection()
    try:
        con.execute("UPDATE nav_split_events SET source = 'manual', decided_at = now() WHERE scheme_code = 503")
    finally:
        con.close()
    _add_navs(503, [(3, 101.5)])
    db.record_nav_split_events()
    assert _events(503)[0][1] == "applied", "decided by a person: never changed by detection"


def test_a_real_split_followed_by_a_volatile_day_is_still_a_split(db_con):
    _seed(504, "Test Gold ETF", [151.31, 154.34, 152.38, 15.34, 14.1, 14.9])
    assert db.record_nav_split_events() == {"applied": 1, "review": 0}
