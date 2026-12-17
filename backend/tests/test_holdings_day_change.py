"""The Holdings 1D gain on a demo portfolio of every kind of fund, checked by hand.

"1D" is each fund's LATEST published move, on the units held through it:
    units held at the previous NAV x (latest NAV - previous NAV)
Funds publish on different calendars, so their latest moves are not the same day: an equity
fund's last move on a Sunday is Thursday->Friday, a liquid fund's is Saturday->Sunday, an
overseas fund of funds runs a day behind. The tile is the sum of the column.

Market calendar of the demo (the newest NAV anywhere is Sunday 2026-11-22):
    equity, debt, IDCW  - business days, latest Fri 2026-11-20
    liquid              - every calendar day, latest Sun 2026-11-22
    overseas FoF        - a day behind, latest Thu 2026-11-19
    skipped-days debt   - no NAV Wed/Thu, so its latest move spans Tue -> Fri
    wound-up fund       - last NAV 2026-09-01, more than 30 days before the market
"""

import datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import holdings_service as svc
from tests.holdings_support import add_ok, new_portfolio, seed


@pytest.fixture(autouse=True)
def _a_fixed_today(monkeypatch):
    """Holdings values nothing dated after today; these scenarios run in late November 2026,
    so "today" is pinned after them rather than read off the wall clock."""
    monkeypatch.setattr(svc, "_today", lambda: datetime.date(2026, 11, 30))

d = datetime.date
EQ, EQ_NEW, EQ_SOLD, LIQ, LIQ_NEW, FOF, DEBT_GAP, OLD, IDCW_PAY, IDCW_RE = range(5001, 5011)


def _bdays(start, end):
    x, out = start, []
    while x <= end:
        if x.weekday() < 5:
            out.append(x)
        x += datetime.timedelta(days=1)
    return out


def _cal(start, end):
    return [start + datetime.timedelta(days=i) for i in range((end - start).days + 1)]


START = d(2026, 10, 1)
FRI, THU, SAT, SUN = d(2026, 11, 20), d(2026, 11, 19), d(2026, 11, 21), d(2026, 11, 22)


def _flat_then(days, base, last_moves):
    """NAV `base` every day, with the given {date: nav} overriding."""
    return [(x, last_moves.get(x, base)) for x in days]


@pytest.fixture()
def demo(pg_db):
    bd = _bdays(START, FRI)
    seed([
        (EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Alpha MF", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth"),
        (EQ_NEW, "Beta Large Cap Fund - Direct Plan - Growth", "Beta MF", "Equity Scheme - Large Cap Fund", "Direct", "Growth"),
        (EQ_SOLD, "Gamma Mid Cap Fund - Direct Plan - Growth", "Gamma MF", "Equity Scheme - Mid Cap Fund", "Direct", "Growth"),
        (LIQ, "Delta Liquid Fund - Direct Plan - Growth", "Delta MF", "Debt Scheme - Liquid Fund", "Direct", "Growth"),
        (LIQ_NEW, "Eta Liquid Fund - Direct Plan - Growth", "Eta MF", "Debt Scheme - Liquid Fund", "Direct", "Growth"),
        (FOF, "Theta US Equity FoF - Direct Plan - Growth", "Theta MF", "Other Scheme - FoF Overseas", "Direct", "Growth"),
        (DEBT_GAP, "Iota Credit Risk Fund - Direct Plan - Growth", "Iota MF", "Debt Scheme - Credit Risk Fund", "Direct", "Growth"),
        (OLD, "Kappa Fixed Term Plan Series 9 - Direct Plan - Growth", "Kappa MF", "Close Ended Scheme - Income", "Direct", "Growth"),
        (IDCW_PAY, "Lambda Equity Savings Fund - Direct Plan - IDCW Payout", "Lambda MF", "Hybrid Scheme - Equity Savings", "Direct", "IDCW"),
        (IDCW_RE, "Mu Balanced Advantage Fund - Direct Plan - IDCW Reinvestment", "Mu MF", "Hybrid Scheme - Dynamic Asset Allocation or Balanced Advantage", "Direct", "IDCW"),
    ], {
        EQ: _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0}),
        EQ_NEW: _flat_then(bd, 50.0, {THU: 50.0, FRI: 51.0}),
        EQ_SOLD: _flat_then(bd, 40.0, {THU: 40.0, FRI: 38.0}),
        LIQ: _flat_then(_cal(START, SUN), 1000.0, {SAT: 1000.10, SUN: 1000.25}),
        LIQ_NEW: _flat_then(_cal(START, SUN), 2000.0, {SAT: 2000.00, SUN: 2000.40}),
        FOF: _flat_then(_bdays(START, THU), 20.0, {d(2026, 11, 18): 20.0, THU: 19.5}),
        DEBT_GAP: [x for x in _flat_then(bd, 10.0, {d(2026, 11, 17): 10.0, FRI: 10.06})
                   if x[0] not in (d(2026, 11, 18), d(2026, 11, 19))],
        OLD: _flat_then(_bdays(d(2026, 8, 1), d(2026, 9, 1)), 11.0, {}),
        IDCW_PAY: _flat_then(bd, 20.0, {THU: 20.0, FRI: 18.1}),     # Rs 2 dividend, ex on Friday; market +0.5%
        IDCW_RE: _flat_then(bd, 30.0, {THU: 30.0, FRI: 28.15}),     # Rs 2 dividend, ex on Friday; market +0.5%
    })
    c = TestClient(app)
    pid = new_portfolio(c)
    buy = lambda code, day, units, **kw: add_ok(c, portfolio_id=pid, scheme_code=code, txn_type="BUY",  # noqa: E731
                                                trade_date=day.isoformat(), units=units, apply_stamp_duty=False, **kw)
    buy(EQ, d(2026, 10, 5), 100)
    buy(EQ_NEW, d(2026, 10, 5), 100)
    buy(EQ_NEW, FRI, 50)                                   # bought at Friday's NAV: not in Friday's move
    buy(EQ_SOLD, d(2026, 10, 5), 100)
    add_ok(c, portfolio_id=pid, scheme_code=EQ_SOLD, txn_type="REDEEM", trade_date=FRI.isoformat(), units=40)
    buy(LIQ, d(2026, 10, 5), 10)
    buy(LIQ_NEW, d(2026, 10, 5), 10)
    buy(LIQ_NEW, SUN, 5, nav=2000.00)                      # ordered Sunday, allotted at Saturday's NAV
    buy(FOF, d(2026, 10, 5), 100)
    buy(DEBT_GAP, d(2026, 10, 5), 1000)
    buy(OLD, d(2026, 8, 3), 100)
    buy(IDCW_PAY, d(2026, 10, 5), 100)
    add_ok(c, portfolio_id=pid, scheme_code=IDCW_PAY, txn_type="DIVIDEND_PAYOUT", trade_date=FRI.isoformat(), amount=200)
    buy(IDCW_RE, d(2026, 10, 5), 100)
    add_ok(c, portfolio_id=pid, scheme_code=IDCW_RE, txn_type="DIVIDEND_REINVEST", trade_date=FRI.isoformat(),
           amount=200, nav=28.15)
    return c, pid


EXPECTED = {
    # code: (expected 1D rupees, previous NAV date, why)
    EQ: (100 * (102.0 - 100.0), THU, "equity: Thu -> Fri on 100 units"),
    EQ_NEW: (100 * (51.0 - 50.0), THU, "50 units bought at Friday's NAV are not in Friday's move"),
    EQ_SOLD: (100 * (38.0 - 40.0), THU, "40 units sold at Friday's NAV were held through it"),
    LIQ: (10 * (1000.25 - 1000.10), SAT, "liquid: its own latest move, Sat -> Sun"),
    LIQ_NEW: (15 * (2000.40 - 2000.00), SAT, "units allotted at Saturday's NAV earned Sunday's accrual"),
    FOF: (100 * (19.5 - 20.0), d(2026, 11, 18), "overseas FoF: a day behind, Wed -> Thu"),
    DEBT_GAP: (1000 * (10.06 - 10.0), d(2026, 11, 17), "no NAV Wed/Thu: the move spans Tue -> Fri"),
    OLD: (0.0, None, "wound up: no recent NAV, no 1D move"),
    # Ex-dividend Friday: the NAV fell by the Rs 2 dividend on a +0.5% day. The holder got the
    # Rs 200 back, as cash or as new units, so the day is +0.5% -- not the dividend as a loss.
    IDCW_PAY: (100 * (18.1 - 20.0) + 200, THU, "payout: NAV drop plus the Rs 200 paid out"),
    IDCW_RE: (100 * (28.15 - 30.0) + 200, THU, "reinvest: NAV drop plus the Rs 200 reinvested"),
}


def test_the_tile_counts_dividends_as_the_return_they_are(demo):
    c, pid = demo
    k = c.get(f"/api/holdings/portfolios/{pid}/summary").json()["kpis"]
    assert k["day_change"] == pytest.approx(sum(g for g, _, _ in EXPECTED.values()))
    assert k["day_change"] == pytest.approx(142.5)


def test_e9_a_payout_recorded_on_its_later_payment_date_is_not_in_the_ex_date_move(pg_db):
    # The documented limit: a payout carries no NAV, so its date decides which move it is in.
    bd = _bdays(START, FRI)
    c, pid = _one(IDCW_PAY, "Lambda Equity Savings Fund - Direct Plan - IDCW Payout", "Hybrid Scheme - Equity Savings",
                  _flat_then(bd, 20.0, {THU: 20.0, FRI: 18.1}), option="IDCW")
    add_ok(c, portfolio_id=pid, scheme_code=IDCW_PAY, txn_type="BUY", trade_date="2026-10-05", units=100, apply_stamp_duty=False)
    add_ok(c, portfolio_id=pid, scheme_code=IDCW_PAY, txn_type="DIVIDEND_PAYOUT", trade_date=MON.isoformat(), amount=200,
           nav=18.1, nav_confirmed=True)
    p, _ = _pos(c, pid, IDCW_PAY)
    assert p["day_change"] == pytest.approx(100 * (18.1 - 20.0))


@pytest.mark.parametrize("code", sorted(EXPECTED))
def test_each_fund_shows_its_own_latest_move(demo, code):
    c, pid = demo
    p = {x["scheme_code"]: x for x in c.get(f"/api/holdings/portfolios/{pid}/summary").json()["positions"]}[code]
    gain, prev, why = EXPECTED[code]
    assert p["day_change"] == pytest.approx(gain, abs=1e-6), why
    if prev is not None:
        assert p["prev_nav_date"] == prev.isoformat(), why


def test_a_wound_up_fund_has_no_move_and_says_why(demo):
    c, pid = demo
    p = {x["scheme_code"]: x for x in c.get(f"/api/holdings/portfolios/{pid}/summary").json()["positions"]}[OLD]
    assert p["day_change"] == 0 and p["day_base"] == 0 and p["flags"]["stale_nav"]


def test_the_tile_is_the_sum_of_the_column(demo):
    c, pid = demo
    s = c.get(f"/api/holdings/portfolios/{pid}/summary").json()
    k, pos = s["kpis"], s["positions"]
    assert k["day_change"] == pytest.approx(sum(p["day_change"] for p in pos), abs=1e-6)
    assert k["day_change_pct"] == pytest.approx(k["day_change"] / sum(p["day_base"] for p in pos) * 100, abs=1e-9)


# --- Weekends and holidays ---------------------------------------------------------------
# One portfolio replayed at different moments, by loading only the NAVs that exist then.
# The 1D figure reads no clock: which NAVs are stored is all that decides it.
#   WEQ    equity, business days: Thu 100, Fri 101, Mon 99, Tue 100
#   WEQS   equity; 50 more units ordered on Saturday, allotted at Monday's NAV
#   WLIQA  liquid that publishes every day, weekend NAVs IN ADVANCE on Friday (+0.1 a day)
#   WLIQB  liquid that publishes business days only (Monday's NAV carries 3 days' accrual)
WEQ, WEQS, WLIQA, WLIQB = 5101, 5102, 5103, 5104
MON, TUE = d(2026, 11, 23), d(2026, 11, 24)


def _weekend_navs(through: datetime.date, monday_holiday: bool = False):
    eq_moves = {THU: 100.0, FRI: 101.0, MON: 99.0, TUE: 100.0}
    open_days = [x for x in _bdays(START, TUE) if not (monday_holiday and x == MON)]
    eq = [(x, eq_moves.get(x, 100.0)) for x in open_days if x <= through]
    if monday_holiday:  # the market reopens Tuesday at Monday's price level
        eq = [(x, 99.0 if x == TUE else v) for x, v in eq]
    liq_a = [(x, round(1000 + 0.1 * (x - START).days, 4)) for x in _cal(START, TUE)
             # published ahead: on Friday the file already holds Saturday's and Sunday's NAVs
             if x <= through or (through == FRI and x in (SAT, SUN))]
    liq_b = [(x, round(2000 + 0.2 * (x - START).days, 4)) for x in open_days if x <= through]
    return {WEQ: eq, WEQS: [(x, v / 2) for x, v in eq], WLIQA: liq_a, WLIQB: liq_b}


def _weekend_portfolio(through: datetime.date, monday_holiday: bool = False):
    seed([
        (WEQ, "Nu Flexi Cap Fund - Direct Plan - Growth", "Nu MF", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth"),
        (WEQS, "Xi Large Cap Fund - Direct Plan - Growth", "Xi MF", "Equity Scheme - Large Cap Fund", "Direct", "Growth"),
        (WLIQA, "Omicron Liquid Fund - Direct Plan - Growth", "Omicron MF", "Debt Scheme - Liquid Fund", "Direct", "Growth"),
        (WLIQB, "Pi Liquid Fund - Direct Plan - Growth", "Pi MF", "Debt Scheme - Liquid Fund", "Direct", "Growth"),
    ], _weekend_navs(through, monday_holiday))
    c = TestClient(app)
    pid = new_portfolio(c)
    for code, units in ((WEQ, 100), (WEQS, 100), (WLIQA, 10), (WLIQB, 10)):
        add_ok(c, portfolio_id=pid, scheme_code=code, txn_type="BUY", trade_date="2026-10-05", units=units, apply_stamp_duty=False)
    if through >= MON and not monday_holiday:
        # Ordered Saturday; the statement shows Monday's NAV (49.5) as the allotment NAV.
        add_ok(c, portfolio_id=pid, scheme_code=WEQS, txn_type="BUY", trade_date=SAT.isoformat(), units=50, nav=49.5,
               apply_stamp_duty=False, nav_confirmed=True)
    s = c.get(f"/api/holdings/portfolios/{pid}/summary").json()
    return {p["scheme_code"]: p for p in s["positions"]}, s["kpis"]


def _liq_a(x):
    return 1000 + 0.1 * (x - START).days


def _liq_b(x):
    return 2000 + 0.2 * (x - START).days


def test_friday_night_with_weekend_navs_published_ahead(pg_db, monkeypatch):
    monkeypatch.setattr(svc, "_today", lambda: FRI)
    p, k = _weekend_portfolio(FRI)
    assert p[WEQ]["day_change"] == pytest.approx(100 * (101 - 100)) and p[WEQ]["prev_nav_date"] == THU.isoformat()
    assert p[WLIQB]["day_change"] == pytest.approx(10 * (_liq_b(FRI) - _liq_b(THU)))
    # Saturday's and Sunday's NAVs, published ahead, are not today's: the fund is valued at
    # Friday's NAV and its move is Thursday -> Friday, like everyone else's.
    assert p[WLIQA]["latest_date"] == FRI.isoformat() and p[WLIQA]["prev_nav_date"] == THU.isoformat()
    assert p[WLIQA]["latest_nav"] == pytest.approx(_liq_a(FRI))
    assert p[WLIQA]["day_change"] == pytest.approx(10 * 0.1)
    assert k["day_change"] == pytest.approx(sum(x["day_change"] for x in p.values()))
    # The whole book stops at Friday too: no tile measures into the weekend.
    c = TestClient(app)
    assert c.get("/api/holdings/portfolios/all/recent-changes").json()["as_of"] == FRI.isoformat()


def test_saturday_the_weekend_nav_is_todays(pg_db, monkeypatch):
    monkeypatch.setattr(svc, "_today", lambda: SAT)
    p, _ = _weekend_portfolio(FRI)
    assert p[WLIQA]["latest_date"] == SAT.isoformat() and p[WLIQA]["prev_nav_date"] == FRI.isoformat()


def test_monday_night_moves_span_the_weekend(pg_db):
    p, k = _weekend_portfolio(MON)
    # Equity: Friday -> Monday, and the table says it starts on Friday.
    assert p[WEQ]["day_change"] == pytest.approx(100 * (99 - 101)) and p[WEQ]["prev_nav_date"] == FRI.isoformat()
    # Liquid publishing daily: only Sunday -> Monday.
    assert p[WLIQA]["day_change"] == pytest.approx(10 * (_liq_a(MON) - _liq_a(SUN))) and p[WLIQA]["prev_nav_date"] == SUN.isoformat()
    # Liquid publishing business days only: Monday's NAV carries the weekend's accrual too.
    assert p[WLIQB]["day_change"] == pytest.approx(10 * (_liq_b(MON) - _liq_b(FRI))) and p[WLIQB]["prev_nav_date"] == FRI.isoformat()
    # The 50 units ordered on Saturday were allotted at Monday's NAV: not in Friday -> Monday.
    assert p[WEQS]["units"] == pytest.approx(150)
    assert p[WEQS]["day_change"] == pytest.approx(100 * (49.5 - 50.5))


def test_a_long_weekend_spans_to_tuesday(pg_db):
    p, k = _weekend_portfolio(TUE, monday_holiday=True)
    assert p[WEQ]["prev_nav_date"] == FRI.isoformat() and p[WEQ]["day_change"] == pytest.approx(100 * (99 - 101))
    # The daily-publishing liquid fund priced the holiday too: its move is Monday -> Tuesday.
    assert p[WLIQA]["prev_nav_date"] == MON.isoformat()
    assert p[WLIQB]["prev_nav_date"] == FRI.isoformat()
    assert p[WLIQB]["day_change"] == pytest.approx(10 * (_liq_b(TUE) - _liq_b(FRI)))


# --- Transactions and data edge cases on the latest NAV date ------------------------------
# All on Friday 2026-11-20 as the latest date (equity Thu -> Fri).
FR, SW_OUT, SW_IN, SPL, NFO, LATE, MISSING = 5201, 5202, 5203, 5204, 5205, 5206, 5207


@pytest.fixture()
def edge(pg_db):
    bd = _bdays(START, FRI)
    seed([
        (FR, "Rho Small Cap Fund - Direct Plan - Growth", "Rho MF", "Equity Scheme - Small Cap Fund", "Direct", "Growth"),
        (SW_OUT, "Sigma Value Fund - Direct Plan - Growth", "Sigma MF", "Equity Scheme - Value Fund", "Direct", "Growth"),
        (SW_IN, "Tau Contra Fund - Direct Plan - Growth", "Tau MF", "Equity Scheme - Contra Fund", "Direct", "Growth"),
        (SPL, "Upsilon Nifty ETF", "Upsilon MF", "Other Scheme - Other ETFs", "Direct", "Growth"),
        (NFO, "Phi Manufacturing Fund - Direct Plan - Growth", "Phi MF", "Equity Scheme - Sectoral/ Thematic", "Direct", "Growth"),
        (LATE, "Chi Focused Fund - Direct Plan - Growth", "Chi MF", "Equity Scheme - Focused Fund", "Direct", "Growth"),
    ], {
        FR: _flat_then(bd, 10.0, {THU: 10.0, FRI: 11.0}),
        SW_OUT: _flat_then(bd, 20.0, {THU: 20.0, FRI: 19.0}),
        SW_IN: _flat_then(bd, 40.0, {THU: 40.0, FRI: 42.0}),
        # A 10:1 split, already back-adjusted in the stored history: 100 became 10.
        SPL: _flat_then(bd, 10.0, {THU: 10.0, FRI: 10.2}),
        # A new fund: its first NAV is Friday's.
        NFO: [(FRI, 10.0)],
        # A fund house that has not published Friday yet: its latest move is Wed -> Thu.
        LATE: [(x, {d(2026, 11, 18): 30.0, THU: 30.6}.get(x, 30.0)) for x in _bdays(START, THU)],
    })
    c = TestClient(app)
    pid = new_portfolio(c)
    buy = lambda code, day, units, **kw: add_ok(c, portfolio_id=pid, scheme_code=code, txn_type="BUY",  # noqa: E731
                                                trade_date=day.isoformat(), units=units, apply_stamp_duty=False, **kw)
    buy(FR, d(2026, 10, 5), 100)
    add_ok(c, portfolio_id=pid, scheme_code=FR, txn_type="REDEEM", trade_date=FRI.isoformat(), redeem_all=True)
    buy(SW_OUT, d(2026, 10, 5), 100)
    add_ok(c, portfolio_id=pid, scheme_code=SW_OUT, txn_type="SWITCH", trade_date=FRI.isoformat(), units=100,
           switch_to_scheme_code=SW_IN, switch_in_date=FRI.isoformat())
    buy(SPL, d(2026, 10, 5), 10, nav=100.0, nav_confirmed=True)     # a pre-split statement: 10 units at 100
    buy(NFO, FRI, 100)                                               # NFO units, allotted at its first NAV (Friday)
    buy(LATE, d(2026, 10, 5), 100)
    return c, pid


def _rows(c, pid):
    s = c.get(f"/api/holdings/portfolios/{pid}/summary").json()
    return {p["scheme_code"]: p for p in s["positions"]}, s["kpis"]


def test_a_full_redemption_on_the_latest_date_still_counts_its_move(edge):
    p, k = _rows(*edge)
    assert p[FR]["is_closed"] and p[FR]["units"] == 0
    assert p[FR]["day_change"] == pytest.approx(100 * (11 - 10)), "held through Thu -> Fri, sold at Friday's NAV"
    assert k["day_change"] == pytest.approx(sum(x["day_change"] for x in p.values()))


def test_a_switch_on_the_latest_date(edge):
    p, _ = _rows(*edge)
    assert p[SW_OUT]["day_change"] == pytest.approx(100 * (19 - 20)), "the switched-out units were held through Friday"
    assert p[SW_IN]["day_change"] == 0 and p[SW_IN]["day_base"] == 0, "switched in at Friday's NAV: no move yet"


def test_a_split_does_not_read_as_a_crash(edge):
    p, _ = _rows(*edge)
    assert p[SPL]["units"] == pytest.approx(100), "10 pre-split units are 100 after a 10:1 split"
    assert p[SPL]["day_change"] == pytest.approx(100 * (10.2 - 10.0))


def test_a_new_funds_first_nav_has_no_move(edge):
    p, k = _rows(*edge)
    assert p[NFO]["day_change"] == 0 and p[NFO]["day_base"] == 0
    assert k["day_change_pct"] is not None


def test_a_fund_house_not_yet_published_counts_its_own_last_move(edge):
    p, _ = _rows(*edge)
    assert p[LATE]["latest_date"] == THU.isoformat() and p[LATE]["prev_nav_date"] == d(2026, 11, 18).isoformat()
    assert p[LATE]["day_change"] == pytest.approx(100 * (30.6 - 30.0))


def test_household_view_equals_the_portfolios_added_up(pg_db):
    bd = _bdays(START, FRI)
    seed([(EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Alpha MF", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth")],
         {EQ: _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0})})
    c = TestClient(app)
    a, b = new_portfolio(c, "A"), new_portfolio(c, "B")
    for pid, day, units in ((a, d(2026, 10, 5), 100), (b, d(2026, 10, 5), 50), (b, FRI, 20)):
        add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date=day.isoformat(), units=units, apply_stamp_duty=False)
    tile = lambda pid: c.get(f"/api/holdings/portfolios/{pid}/summary").json()["kpis"]["day_change"]  # noqa: E731
    assert tile(a) == pytest.approx(200) and tile(b) == pytest.approx(100), "B's 20 Friday units have not moved"
    assert tile("all") == pytest.approx(tile(a) + tile(b))


def test_a_portfolio_bought_entirely_today_has_no_percentage(pg_db):
    bd = _bdays(START, FRI)
    seed([(EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Alpha MF", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth")],
         {EQ: _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0})})
    c = TestClient(app)
    pid = new_portfolio(c)
    add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date=FRI.isoformat(), units=10, apply_stamp_duty=False)
    k = c.get(f"/api/holdings/portfolios/{pid}/summary").json()["kpis"]
    assert k["day_change"] == 0 and k["day_change_pct"] is None


def test_a_fund_missing_from_the_price_table_says_it_has_no_move(pg_db):
    bd = _bdays(START, FRI)
    seed([(EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Alpha MF", "Equity Scheme - Flexi Cap Fund", "Direct", "Growth")],
         {EQ: _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0})})
    from app.db.connection import get_connection
    con = get_connection()
    try:  # a scheme and NAVs that arrived after the last summary rebuild
        con.execute("INSERT INTO schemes (scheme_code, scheme_name, fund_house, category, plan_type, option_type) "
                    "VALUES (5207, 'Psi Dividend Yield Fund - Direct Plan - Growth', 'Psi MF', 'Equity Scheme - Dividend Yield Fund', 'Direct', 'Growth')")
        con.executemany("INSERT INTO nav_history (scheme_code, nav_date, nav) VALUES (5207, %s, %s)",
                        [(x, 50.0 if x < FRI else 51.0) for x in bd])
    finally:
        con.close()
    c = TestClient(app)
    pid = new_portfolio(c)
    add_ok(c, portfolio_id=pid, scheme_code=5207, txn_type="BUY", trade_date="2026-10-05", units=10, apply_stamp_duty=False)
    s = c.get(f"/api/holdings/portfolios/{pid}/summary").json()
    p = s["positions"][0]
    assert p["flags"]["no_day_change"] and p["day_change"] == 0
    assert s["kpis"]["funds_without_day_change"] == 1


# --- More edge cases -----------------------------------------------------------------------
SEG, INTV, LIQR, FLAT = 5301, 5302, 5303, 5304


def _one(code, name, category, navs, option="Growth"):
    seed([(code, name, "AMC", category, "Direct", option)], {code: navs})
    c = TestClient(app)
    return c, new_portfolio(c)


def _pos(c, pid, code):
    s = c.get(f"/api/holdings/portfolios/{pid}/summary").json()
    return {p["scheme_code"]: p for p in s["positions"]}[code], s["kpis"]


def test_e1_a_previous_nav_of_zero_counts_the_rupees_but_no_percentage(pg_db):
    # A segregated portfolio of written-off paper at 0, recovering to 2 on a payout.
    bd = _bdays(START, FRI)
    c, pid = _one(SEG, "Omega Credit Risk Fund (Segregated Portfolio 1) - Direct Plan - Growth",
                  "Debt Scheme - Credit Risk Fund", [(x, 0.0 if x < FRI else 2.0) for x in bd])
    add_ok(c, portfolio_id=pid, scheme_code=SEG, txn_type="BUY", trade_date="2026-10-05", units=100, nav=0.01,
           apply_stamp_duty=False, nav_confirmed=True)
    p, k = _pos(c, pid, SEG)
    assert p["day_base"] == 0, "no base to take a percentage on"
    assert k["day_change_pct"] is None


def test_e2_an_interval_fund_publishing_weekly_moves_a_week_at_a_time(pg_db):
    fridays = [x for x in _bdays(START, FRI) if x.weekday() == 4]
    c, pid = _one(INTV, "Sigma Interval Fund Quarterly Plan - Direct Plan - Growth", "Income/Debt Oriented Schemes - Interval Fund",
                  [(x, 10.0 if x < FRI else 10.05) for x in fridays])
    add_ok(c, portfolio_id=pid, scheme_code=INTV, txn_type="BUY", trade_date=fridays[1].isoformat(), units=1000, apply_stamp_duty=False)
    p, _ = _pos(c, pid, INTV)
    assert p["prev_nav_date"] == d(2026, 11, 13).isoformat(), "its previous NAV is a week back"
    assert p["day_change"] == pytest.approx(1000 * 0.05)


def test_e3_liquid_units_redeemed_at_the_previous_nav_are_not_in_the_latest_move(pg_db):
    navs = [(x, round(1000 + 0.1 * (x - START).days, 4)) for x in _cal(START, SUN)]
    c, pid = _one(LIQR, "Tau Liquid Fund - Direct Plan - Growth", "Debt Scheme - Liquid Fund", navs)
    add_ok(c, portfolio_id=pid, scheme_code=LIQR, txn_type="BUY", trade_date="2026-10-05", units=10, apply_stamp_duty=False)
    sat_nav = dict(navs)[SAT]
    add_ok(c, portfolio_id=pid, scheme_code=LIQR, txn_type="REDEEM", trade_date=SUN.isoformat(), units=4, nav=sat_nav)
    p, _ = _pos(c, pid, LIQR)
    assert p["units"] == pytest.approx(6)
    assert p["day_change"] == pytest.approx(6 * 0.1), "the 4 units left at Saturday's NAV missed Sunday's accrual"


def test_e4_a_purchase_dated_after_the_latest_nav_is_not_in_the_move(pg_db):
    bd = _bdays(START, FRI)
    c, pid = _one(EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Equity Scheme - Flexi Cap Fund",
                  _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0}))
    add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date="2026-10-05", units=100, apply_stamp_duty=False)
    r = c.post("/api/holdings/transactions", json=dict(portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date=MON.isoformat(),
                                                        units=10, nav=103.0, apply_stamp_duty=False, nav_confirmed=True))
    p, _ = _pos(c, pid, EQ)
    assert p["day_change"] == pytest.approx(100 * 2), f"Monday's units have not moved yet (write answered {r.status_code})"


def test_e5_a_deleted_transaction_leaves_the_move(pg_db):
    bd = _bdays(START, FRI)
    c, pid = _one(EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Equity Scheme - Flexi Cap Fund",
                  _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0}))
    add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date="2026-10-05", units=100, apply_stamp_duty=False)
    t = add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date="2026-10-06", units=50, apply_stamp_duty=False)
    assert c.delete(f"/api/holdings/transactions/{t['transactions'][0]['id']}").status_code == 200
    p, _ = _pos(c, pid, EQ)
    assert p["units"] == pytest.approx(100) and p["day_change"] == pytest.approx(200)


def test_e6_an_unchanged_nav_moves_nothing_whatever_was_bought(pg_db):
    bd = _bdays(START, FRI)
    c, pid = _one(FLAT, "Upsilon Overnight Fund - Direct Plan - Growth", "Debt Scheme - Overnight Fund", [(x, 1200.0) for x in bd])
    add_ok(c, portfolio_id=pid, scheme_code=FLAT, txn_type="BUY", trade_date="2026-10-05", units=10, apply_stamp_duty=False)
    add_ok(c, portfolio_id=pid, scheme_code=FLAT, txn_type="BUY", trade_date=FRI.isoformat(), units=5, apply_stamp_duty=False)
    p, k = _pos(c, pid, FLAT)
    assert p["day_change"] == 0 and k["day_change_pct"] == pytest.approx(0.0)


def test_e7_an_archived_portfolio_is_out_of_the_household_view_but_viewable(pg_db):
    bd = _bdays(START, FRI)
    c, a = _one(EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Equity Scheme - Flexi Cap Fund",
                _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0}))
    b = new_portfolio(c, "Old")
    for pid, units in ((a, 100), (b, 50)):
        add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date="2026-10-05", units=units, apply_stamp_duty=False)
    assert c.delete(f"/api/holdings/portfolios/{b}").status_code == 200
    tile = lambda pid: c.get(f"/api/holdings/portfolios/{pid}/summary").json()["kpis"]["day_change"]  # noqa: E731
    assert tile("all") == pytest.approx(200) and tile(b) == pytest.approx(100)


def test_e8_bought_and_sold_the_same_day_at_the_latest_nav(pg_db):
    bd = _bdays(START, FRI)
    c, pid = _one(EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Equity Scheme - Flexi Cap Fund",
                  _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0}))
    add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date="2026-10-05", units=100, apply_stamp_duty=False)
    add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date=FRI.isoformat(), units=50, apply_stamp_duty=False)
    add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="REDEEM", trade_date=FRI.isoformat(), units=50)
    p, _ = _pos(c, pid, EQ)
    assert p["units"] == pytest.approx(100) and p["day_change"] == pytest.approx(100 * 2), "100 units went through Thu -> Fri"


def test_e10_missing_peer_data_is_named_not_read_as_zero(pg_db, monkeypatch):
    bd = _bdays(START, FRI)
    c, pid = _one(EQ, "Alpha Flexi Cap Fund - Direct Plan - Growth", "Equity Scheme - Flexi Cap Fund",
                  _flat_then(bd, 100.0, {THU: 100.0, FRI: 102.0}))
    add_ok(c, portfolio_id=pid, scheme_code=EQ, txn_type="BUY", trade_date="2026-10-05", units=100, apply_stamp_duty=False)
    from app import quant_analytics

    def boom(*a, **k):
        raise RuntimeError("peer query failed")
    monkeypatch.setattr(quant_analytics, "get_synthetic_category_benchmark", boom)
    k = c.get(f"/api/holdings/portfolios/{pid}/summary").json()["kpis"]
    assert k["day_benchmark_pct"] is None
    assert k["peer_comparison_incomplete"] == ["Equity Scheme - Flexi Cap Fund"]


# --- The "N market days" mark on the 1D column ----------------------------------------------

def test_market_days_mark_only_moves_longer_than_one_session(demo):
    c, pid = demo
    p = {x["scheme_code"]: x for x in c.get(f"/api/holdings/portfolios/{pid}/summary").json()["positions"]}
    assert p[EQ]["move_market_days"] == 1, "Thu -> Fri: one session"
    assert p[LIQ]["move_market_days"] == 0, "a liquid fund's Saturday -> Sunday accrual spans no session"
    assert p[FOF]["move_market_days"] == 1, "a day behind, but still one session"
    assert p[DEBT_GAP]["move_market_days"] == 3, "skipped Wed and Thu: Tue -> Fri is three sessions"


def test_a_weekend_or_holiday_is_one_session(pg_db):
    p, _ = _weekend_portfolio(MON)
    assert p[WEQ]["move_market_days"] == 1, "Fri -> Mon is one session, not three days"
    assert p[WLIQB]["move_market_days"] == 1
    from app.db.connection import get_connection
    con = get_connection()
    try:
        con.execute("TRUNCATE holding_transactions, portfolios RESTART IDENTITY CASCADE")
        con.execute("DELETE FROM nav_history")
        con.execute("DELETE FROM schemes")
    finally:
        con.close()
    p, _ = _weekend_portfolio(TUE, monday_holiday=True)
    assert p[WEQ]["move_market_days"] == 1, "Fri -> Tue over a holiday Monday is one session"
