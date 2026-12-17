"""The official TER sync end to end, against a real (test) database: which of AMFI's codes our
schemes are tied to, and what the write guard lets through. The portal is replaced by a client
that hands back the given rows; everything after the download runs for real."""

import datetime

import pytest

from app import amfi_sync
from app.amfi_ter_client import AmfiTerClient
from app.db import connection
from app.db import queries as db

MONTH = "11-2026"


def _row(code, name, day, r_ter, d_ter=0.0):
    def parts(ter):
        return ("0", "0") if not ter else (f"{ter - 0.1:.4f}", "0.1000")
    r_ber, r_stat = parts(r_ter)
    d_ber, d_stat = parts(d_ter)
    return {
        "NSDLSchemeCode": code, "Scheme_Name": name, "SchemeType_Desc": "Open Ended",
        "SchemeCat_Desc": "Other Scheme - ETFs", "TER_Date": f"2026-11-{day:02d}T00:00:00.000Z",
        "R_BER": r_ber, "R_BrokerageCost": "0", "R_TransactionCost": "0", "R_StatutoryLevies": r_stat,
        "R_TER": f"{r_ter:.4f}", "D_BER": d_ber, "D_BrokerageCost": "0", "D_TransactionCost": "0",
        "D_StatutoryLevies": d_stat, "D_TER": f"{d_ter:.4f}", "Month": MONTH,
    }


def _portal(rows, lost_pages=0):
    """A client whose month is exactly `rows`, fetched with `lost_pages` of 100 pages lost."""
    class Portal(AmfiTerClient):
        def __init__(self, *a, **k):
            super().__init__(retry_cooldown_seconds=0)

        def fetch_month(self, month):
            self.month_pages[month] = {"total": 100, "failed": lost_pages, "first_failed": 0}
            self.failed_pages.extend(range(lost_pages))
            self.total_pages += 100
            self.month_source[month] = "export"
            yield from rows
    return Portal


def _schemes(*rows):
    con = connection.get_connection()
    try:
        for code, name, plan in rows:
            con.execute("INSERT INTO schemes (scheme_code, scheme_name, plan_type) VALUES (%s, %s, %s)",
                        (code, name, plan))
    finally:
        con.close()


def _sync(monkeypatch, rows, lost_pages=0):
    monkeypatch.setattr(amfi_sync, "AmfiTerClient", _portal(rows, lost_pages))
    stats = {}
    ok, msg = amfi_sync._sync_official_ter_impl(months=[MONTH], stats=stats)
    return ok, msg, stats


def _days(code):
    """{date: total TER} for every day stored for one scheme."""
    con = connection.get_connection()
    try:
        rows = con.execute("SELECT ter_date, valid_to, total_ter_pct FROM ter_history WHERE scheme_code = %s",
                           (code,)).fetchall()
    finally:
        con.close()
    out = {}
    for start, end, ter in rows:
        d = start
        while d <= end:
            out[d] = round(float(ter), 4)
            d += datetime.timedelta(days=1)
    return out


def _current(code):
    con = connection.get_connection()
    try:
        return con.execute("SELECT expense_ratio, ter_as_of_date FROM schemes WHERE scheme_code = %s",
                           (code,)).fetchone()
    finally:
        con.close()


def nov(day):
    return datetime.date(2026, 11, day)


class TestRenamedFund:
    """Zerodha renamed three funds on 5 Nov 2026 and kept their codes. The code is one fund,
    so all its days belong to our scheme, which carries the new name -- whichever row arrives
    first. The export (sorted by name) always delivers the old name first."""

    ROWS = ([_row("ZERO/1", "Zerodha BSE SENSEX Index Fund", d, 0, 0.45) for d in (2, 3, 4)]
            + [_row("ZERO/1", "Zerodha CASE BSE SENSEX Index Fund", d, 0, 0.45) for d in range(5, 21)])

    @pytest.mark.parametrize("order", ["old name first", "new name first"])
    def test_every_day_of_the_code_reaches_the_scheme(self, pg_db, monkeypatch, order):
        _schemes((153932, "Zerodha CASE BSE SENSEX Index Fund", "Direct"))
        rows = self.ROWS if order == "old name first" else list(reversed(self.ROWS))
        ok, msg, stats = _sync(monkeypatch, rows)
        assert ok, msg
        assert sorted(_days(153932)) == [nov(d) for d in range(2, 21)]
        assert _current(153932) == (pytest.approx(0.45), nov(20))


class TestCodesSharingANormalizedName:
    """The normalized name strips "Growth" and "IDCW", so SBI's two liquid ETFs -- separate
    codes, separate funds, 0.29% and 0.36% -- share one. Each of our schemes must read its own."""

    def _rows(self, idcw_ter=0.36):
        return ([_row("SBI/0194", "SBI NIFTY 1D Rate Liquid ETF - Growth", d, 0.29) for d in range(1, 20)]
                + [_row("SBI/0173", "SBI NIFTY 1D Rate Liquid ETF - IDCW", d, idcw_ter) for d in range(1, 20)])

    def test_each_scheme_reads_the_code_named_exactly_as_it_is(self, pg_db, monkeypatch):
        _schemes((153796, "SBI NIFTY 1D Rate Liquid ETF - Growth", "Regular"),
                 (152168, "SBI NIFTY 1D Rate Liquid ETF - IDCW", "Regular"))
        ok, msg, _ = _sync(monkeypatch, self._rows())
        assert ok, msg
        assert set(_days(153796).values()) == {0.29}
        assert set(_days(152168).values()) == {0.36}
        assert float(_current(153796)[0]) == pytest.approx(0.29)
        assert float(_current(152168)[0]) == pytest.approx(0.36)

    def test_tied_by_full_name_even_when_the_fetch_lost_pages(self, pg_db, monkeypatch):
        """Tying by name needs no comparison of figures, so a partial fetch cannot mislead it --
        the way the old merge-if-consistent rule was misled on 2026-11-21."""
        _schemes((153796, "SBI NIFTY 1D Rate Liquid ETF - Growth", "Regular"),
                 (152168, "SBI NIFTY 1D Rate Liquid ETF - IDCW", "Regular"))
        growth_only_some_days = [r for r in self._rows() if "Growth" in r["Scheme_Name"]][:7]
        idcw_other_days = [r for r in self._rows() if "IDCW" in r["Scheme_Name"]][17:]
        _sync(monkeypatch, growth_only_some_days + idcw_other_days, lost_pages=5)
        assert set(_days(153796).values()) == {0.29}
        assert set(_days(152168).values()) == {0.36}

    def _untied(self):
        # Our scheme's name matches neither code exactly, so it cannot be tied to one.
        _schemes((900, "SBI NIFTY 1D Rate Liquid ETF", "Regular"))

    def test_untied_and_conflicting_codes_are_skipped(self, pg_db, monkeypatch):
        self._untied()
        _sync(monkeypatch, self._rows())
        assert _days(900) == {}

    def test_untied_codes_that_agree_are_merged_on_a_complete_fetch(self, pg_db, monkeypatch):
        self._untied()
        ok, msg, _ = _sync(monkeypatch, self._rows(idcw_ter=0.29))
        assert ok, msg
        assert set(_days(900).values()) == {0.29} and len(_days(900)) == 19

    def test_untied_codes_are_not_merged_when_the_fetch_lost_pages(self, pg_db, monkeypatch):
        """Whether they agree cannot be judged from part of the month."""
        self._untied()
        _sync(monkeypatch, self._rows(idcw_ter=0.29), lost_pages=5)
        assert _days(900) == {}


class TestTheWriteGuardInTheSync:
    def test_writes_merge_while_replacing_is_held_off(self, pg_db, monkeypatch):
        """A complete fetch would replace the days it spans; for now it merges, so a stored day
        the batch leaves out survives, and the log records what a replace would have removed."""
        assert amfi_sync.TER_AUTHORITATIVE_WRITES is False
        _schemes((153932, "Zerodha CASE BSE SENSEX Index Fund", "Direct"))
        _sync(monkeypatch, [_row("ZERO/1", "Zerodha CASE BSE SENSEX Index Fund", d, 0, 0.45) for d in range(1, 21)])
        without_day_10 = [_row("ZERO/1", "Zerodha CASE BSE SENSEX Index Fund", d, 0, 0.45)
                          for d in range(1, 21) if d != 10]
        ok, msg, stats = _sync(monkeypatch, without_day_10)
        assert ok, msg
        assert nov(10) in _days(153932)
        assert stats["write_mode"] == "merge"
        log = db.list_ter_writes(1)[0]
        assert log["unrepeated_days"] == 1 and log["removed_days"] == 0
        assert "via export" in log["label"]

    def test_a_refused_write_fails_the_sync_and_stores_nothing(self, pg_db, monkeypatch):
        codes = [(10_000 + i, f"Fund {i}", "Direct") for i in range(10)]
        _schemes(*codes)
        _sync(monkeypatch, [_row(f"C/{i}", f"Fund {i}", d, 0, 0.50) for i in range(10) for d in range(1, 21)])
        before = {c: _days(c) for c, _, _ in codes}
        before_current = {c: _current(c) for c, _, _ in codes}
        ok, msg, stats = _sync(monkeypatch, [_row(f"C/{i}", f"Fund {i}", d, 0, 0.95)
                                             for i in range(10) for d in range(1, 21)])
        assert ok is False and "not stored" in msg
        assert stats["write_mode"] == "refused"
        assert {c: _days(c) for c, _, _ in codes} == before
        assert {c: _current(c) for c, _, _ in codes} == before_current

    def test_the_sync_can_be_undone_including_current_ter(self, pg_db, monkeypatch):
        _schemes((153932, "Zerodha CASE BSE SENSEX Index Fund", "Direct"))
        _sync(monkeypatch, [_row("ZERO/1", "Zerodha CASE BSE SENSEX Index Fund", d, 0, 0.45) for d in range(1, 11)])
        before = (_days(153932), _current(153932))
        _sync(monkeypatch, [_row("ZERO/1", "Zerodha CASE BSE SENSEX Index Fund", d, 0, 0.40) for d in range(11, 16)])
        assert _current(153932)[1] == nov(15)
        assert db.undo_last_ter_write()["undone"]
        assert (_days(153932), _current(153932)) == before

    def test_the_message_says_how_the_month_was_fetched_and_what_the_write_did(self, pg_db, monkeypatch):
        _schemes((153932, "Zerodha CASE BSE SENSEX Index Fund", "Direct"))
        ok, msg, stats = _sync(monkeypatch, [_row("ZERO/1", "Zerodha CASE BSE SENSEX Index Fund", d, 0, 0.45)
                                             for d in range(1, 6)])
        assert "11-2026 as one verified download" in msg
        assert f"Write #{stats['write_id']}: 0 stored day(s) corrected, 5 added, 0 removed." in msg


class TestSchemesWithNoPlanStated:
    """Groww Nifty Cements ETF carries no plan label, so the matcher would not pick a column,
    and the 0.0% an old version stored stayed as its 'official' TER."""

    def test_a_single_plan_fund_reads_the_only_columns_amfi_fills(self, pg_db, monkeypatch):
        _schemes((154476, "Groww Nifty Cements ETF", None))
        ok, msg, _ = _sync(monkeypatch, [_row("GROW/1", "Groww Nifty Cements ETF", d, 0, 0.47) for d in range(1, 11)])
        assert ok, msg
        assert set(_days(154476).values()) == {0.47}
        assert float(_current(154476)[0]) == pytest.approx(0.47)

    def test_a_fund_publishing_both_plans_is_still_not_guessed(self, pg_db, monkeypatch):
        _schemes((900, "Two Plan Fund", None), (901, "Two Plan Fund - Direct Plan", "Direct"))
        _sync(monkeypatch, [_row("TWO/1", "Two Plan Fund", d, 1.2, 0.5) for d in range(1, 11)])
        assert _days(900) == {}, "no plan, and AMFI fills both: which one is ours is unknown"
        assert set(_days(901).values()) == {0.5}

    def test_a_fund_switching_columns_mid_month_is_not_guessed(self, pg_db, monkeypatch):
        _schemes((902, "Odd ETF", None))
        rows = ([_row("ODD/1", "Odd ETF", d, 0, 0.3) for d in range(1, 6)]
                + [_row("ODD/1", "Odd ETF", d, 0.3, 0) for d in range(6, 11)])
        _sync(monkeypatch, rows)
        assert _days(902) == {}


class TestSinglePlanEvidence:
    """An ETF has one unit class. AMFI fills one plan's columns for it, which is evidence for
    the plan label the app gives it; a new fund house's not-yet-started plan, published as
    zeros, is not."""

    def _source(self, code):
        con = connection.get_connection()
        try:
            return con.execute("SELECT plan_type, plan_source FROM schemes WHERE scheme_code = %s", (code,)).fetchone()
        finally:
            con.close()

    def test_an_etf_with_one_plan_published_is_recorded_as_single_plan(self, pg_db, monkeypatch):
        _schemes((910, "Sample Nifty 50 ETF", "Regular"), (911, "Sample Gold ETF", None))
        _sync(monkeypatch, [_row("ETF/1", "Sample Nifty 50 ETF", d, 0, 0.15) for d in range(1, 6)]
              + [_row("ETF/2", "Sample Gold ETF", d, 0, 0.5) for d in range(1, 6)])
        assert self._source(910) == ("Regular", "single_plan")
        assert self._source(911) == ("Regular", "single_plan"), "unlabelled: given the single-plan convention"
        assert set(_days(911).values()) == {0.5}

    def test_an_unlabelled_plan_of_a_new_fund_house_is_not_given_the_other_plans_figure(self, pg_db, monkeypatch):
        """JioBlackRock published its Regular plans at 0% for months. An unlabelled scheme of
        such a fund may be the Regular plan; reading the Direct figure for it would be a guess."""
        _schemes((912, "New House Overnight Fund", None))
        _sync(monkeypatch, [_row("NEW/1", "New House Overnight Fund", d, 0, 0.2) for d in range(1, 6)])
        assert _days(912) == {}
        assert self._source(912) == (None, None)

    def test_a_recorded_source_is_never_replaced(self, pg_db, monkeypatch):
        _schemes((913, "Stated Nifty ETF", "Regular"))
        con = connection.get_connection()
        try:
            con.execute("UPDATE schemes SET plan_source = 'amfi' WHERE scheme_code = 913")
        finally:
            con.close()
        _sync(monkeypatch, [_row("ETF/3", "Stated Nifty ETF", d, 0, 0.1) for d in range(1, 6)])
        assert self._source(913) == ("Regular", "amfi")
