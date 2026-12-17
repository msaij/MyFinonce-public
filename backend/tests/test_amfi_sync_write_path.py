"""Real regression test for the DuckDB->SQLite staging-table rewrite in
amfi_sync.py's write paths (con.register/con.unregister -> write_staging_table,
UPDATE...FROM -> correlated subqueries, DELETE...USING -> WHERE EXISTS).

This is the single most important write path in the whole backend: it's the
actual mechanism the user runs to populate the (currently empty) database at
all. A previous, unfixed version of this exact SQL pattern crashed with
`sqlite3.OperationalError: near "USING": syntax error` / similar -- caught
only by this test actually exercising the real sync function end-to-end
against a real SQLite connection, not by any of the db/queries.py-focused
tests (amfi_sync.py has its own direct SQL, entirely separate from
queries.py). Only the network layer (AmfiClient.download_daily_report) is
mocked; parsing (parse_amfi_nav_lines) and every SQL statement run for real.
"""

import datetime

import pytest

from app import amfi_sync
from app.amfi_client import AmfiClient
from app.db import connection
from app.db import queries as db


# Minimal, realistic-shaped AMFI NAVAll.txt excerpt: one category header, one AMC
# name line, one column-header line, two data rows (semicolon-delimited).
SAMPLE_NAV_TEXT_V1 = """Open Ended Schemes ( Equity Scheme - Large Cap Fund )

Test Asset Management Company Ltd

Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Repurchase Price;Sale Price;Date
111111;INF000001;-;Test Large Cap Fund - Direct Plan - Growth;125.4321;0;0;01-Feb-2025
222222;INF000002;-;Test Large Cap Fund - Regular Plan - Growth;120.1234;0;0;01-Feb-2025
"""

# Same two schemes, later date, changed NAVs -- exercises the "replace matching
# nav_history records" DELETE+INSERT path (a re-sync for a date already present
# would otherwise violate the (scheme_code, nav_date) primary key without it).
SAMPLE_NAV_TEXT_V2 = """Open Ended Schemes ( Equity Scheme - Large Cap Fund )

Test Asset Management Company Ltd

Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Repurchase Price;Sale Price;Date
111111;INF000001;-;Test Large Cap Fund - Direct Plan - Growth;126.0000;0;0;01-Feb-2025
222222;INF000002;-;Test Large Cap Fund - Regular Plan - Growth;121.0000;0;0;01-Feb-2025
"""


@pytest.fixture()
def db_con(pg_db, monkeypatch):
    db.init_db()
    yield


def test_sync_daily_nav_inserts_new_schemes_and_navs(db_con, monkeypatch):
    monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: SAMPLE_NAV_TEXT_V1)

    success, msg = amfi_sync.sync_daily_nav("test")
    assert success, msg

    con = connection.get_connection()
    schemes = con.execute("SELECT scheme_code, scheme_name, plan_type FROM schemes ORDER BY scheme_code").fetchall()
    navs = con.execute("SELECT scheme_code, nav_date, nav FROM nav_history ORDER BY scheme_code").fetchall()
    con.close()

    assert len(schemes) == 2
    assert schemes[0][0] == 111111
    assert schemes[0][2] == "Direct"
    assert len(navs) == 2
    assert navs[0] == (111111, datetime.date(2025, 2, 1), 125.4321)


def test_sync_daily_nav_replaces_navs_on_the_same_date_not_duplicates(db_con, monkeypatch):
    """The exact path that needed DELETE...WHERE EXISTS (replacing DuckDB's
    DELETE...USING) to work at all -- re-syncing the same date with revised
    NAVs must update in place, not raise a PRIMARY KEY violation or leave
    stale duplicate rows."""
    monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: SAMPLE_NAV_TEXT_V1)
    success1, msg1 = amfi_sync.sync_daily_nav("test")
    assert success1, msg1

    monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: SAMPLE_NAV_TEXT_V2)
    success2, msg2 = amfi_sync.sync_daily_nav("test")
    assert success2, msg2

    con = connection.get_connection()
    navs = con.execute(
        "SELECT scheme_code, nav_date, nav FROM nav_history WHERE scheme_code = 111111"
    ).fetchall()
    con.close()

    assert len(navs) == 1  # replaced, not duplicated
    assert navs[0][2] == pytest.approx(126.0)


def test_sync_daily_nav_reports_what_it_stored_not_the_file_size(db_con, monkeypatch):
    """The 00:05 refresh re-reads the file the 23:30 sync already stored. It used to report
    "Successfully synced 14,441 NAV records" either way; a re-read must say nothing was new."""
    monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: SAMPLE_NAV_TEXT_V1)
    _, first = amfi_sync.sync_daily_nav("test")
    assert first == ("Stored 2 new or corrected NAVs. AMFI's file listed 2 schemes, "
                     "most dated 01 Feb 2025; the rest were already stored.")

    _, again = amfi_sync.sync_daily_nav("test")
    assert again == "No new NAVs: everything in AMFI's file (2 schemes, most dated 01 Feb 2025) was already stored."

    monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: SAMPLE_NAV_TEXT_V2)
    _, restated = amfi_sync.sync_daily_nav("test")
    assert restated.startswith("Stored 2 new or corrected NAVs.")


def test_daily_nav_message_names_the_date_most_of_the_file_carries():
    """A third of AMFI's file is dormant schemes listed with years-old NAVs; the date shown
    must be the one most rows carry, not the oldest or the newest."""
    d = datetime.date
    dates = [d(2026, 11, 6)] * 3 + [d(2008, 10, 2), d(2026, 11, 8)]
    assert amfi_sync._daily_nav_message(5, 0, dates) == (
        "No new NAVs: everything in AMFI's file (5 schemes, most dated 06 Nov 2026) was already stored.")
    assert amfi_sync._daily_nav_message(0, 0, []) == (
        "No new NAVs: everything in AMFI's file (0 schemes) was already stored.")


def test_sync_daily_nav_updates_existing_scheme_metadata(db_con, monkeypatch):
    """The UPDATE...FROM -> correlated-subquery rewrite: re-syncing must update
    an existing scheme's metadata (e.g. a renamed fund), not just skip it."""
    monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: SAMPLE_NAV_TEXT_V1)
    amfi_sync.sync_daily_nav("test")

    renamed_v1 = SAMPLE_NAV_TEXT_V1.replace("Test Large Cap Fund - Direct Plan - Growth", "Renamed Large Cap Fund - Direct Plan - Growth")
    monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: renamed_v1)
    success, msg = amfi_sync.sync_daily_nav("test")
    assert success, msg

    con = connection.get_connection()
    row = con.execute("SELECT scheme_name FROM schemes WHERE scheme_code = 111111").fetchone()
    con.close()
    assert row[0] == "Renamed Large Cap Fund - Direct Plan - Growth"


def test_sync_daily_nav_refreshes_summary_table(db_con, monkeypatch):
    """A successful sync must leave summary_table queryable (refresh_summary_table()
    is called at the end of the sync) -- this is what every read endpoint actually
    queries, not nav_history/schemes directly."""
    monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: SAMPLE_NAV_TEXT_V1)
    success, msg = amfi_sync.sync_daily_nav("test")
    assert success, msg

    stats = db.get_market_overview_stats()
    assert stats["total_schemes"] == 2
    assert stats["min_date"] is not None and stats["min_date"] == stats["max_date"]


class TestDailyFileChecks:
    """The daily file overwrites a scheme's NAV for its date outright, so it is read against
    what is stored before anything is written: a file whose NAVs moved implausibly en masse
    is a misread one, and is refused whole."""

    DAY = datetime.date(2026, 11, 20)

    def _seed(self, n=200, nav=100.0):
        con = connection.get_connection()
        try:
            con.executemany("INSERT INTO schemes (scheme_code, scheme_name) VALUES (%s, %s)",
                            [(500000 + i, f"Fund {i}") for i in range(n)])
            con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (%s, %s, %s)",
                            [(500000 + i, self.DAY - datetime.timedelta(days=1), nav) for i in range(n)])
        finally:
            con.close()

    def _file(self, navs):
        lines = ["Open Ended Schemes ( Equity Scheme - Large Cap Fund )", "", "Test Mutual Fund", "",
                 "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date"]
        lines += [f"{500000 + i};INF{i:06d};-;Fund {i};{nav};{self.DAY:%d-%b-%Y}" for i, nav in navs.items()]
        return "\n".join(lines) + "\n"

    def _navs_on_day(self):
        con = connection.get_connection()
        try:
            return dict(con.execute("SELECT scheme_code, nav FROM nav_history WHERE nav_date = %s", (self.DAY,)).fetchall())
        finally:
            con.close()

    def _sync(self, monkeypatch, text):
        monkeypatch.setattr(AmfiClient, "download_daily_report", lambda self: text)
        return amfi_sync.sync_daily_nav("test", refresh_summary=False)

    def test_an_ordinary_day_is_stored(self, db_con, monkeypatch):
        self._seed()
        ok, msg = self._sync(monkeypatch, self._file({i: 101.5 for i in range(200)}))
        assert ok, msg
        assert len(self._navs_on_day()) == 200

    def test_a_few_unit_splits_do_not_stop_the_file(self, db_con, monkeypatch):
        self._seed()
        navs = {i: 101.5 for i in range(200)}
        navs.update({i: 10.15 for i in range(20)})  # 20 schemes split 10:1 the same day
        ok, msg = self._sync(monkeypatch, self._file(navs))
        assert ok, msg

    def test_a_file_that_moves_every_scheme_is_refused_and_nothing_is_written(self, db_con, monkeypatch):
        """The shape of a misplaced column: every NAV off by an order of magnitude."""
        self._seed()
        ok, msg = self._sync(monkeypatch, self._file({i: 1015.0 for i in range(200)}))
        assert ok is False
        assert "was not stored" in msg and "200 of the 200 schemes" in msg
        assert self._navs_on_day() == {}

    def test_a_short_file_is_stored_but_reported_as_a_failure(self, db_con, monkeypatch):
        """Merging cannot remove anything, so what the file has is kept; the failure makes it
        visible and gets it fetched again."""
        self._seed()
        ok, msg = self._sync(monkeypatch, self._file({i: 101.5 for i in range(100)}))
        assert ok is False and "looks incomplete" in msg
        assert len(self._navs_on_day()) == 100

    def test_a_first_sync_into_an_empty_database_is_not_judged(self, db_con, monkeypatch):
        ok, msg = self._sync(monkeypatch, self._file({i: 101.5 for i in range(5)}))
        assert ok, msg
