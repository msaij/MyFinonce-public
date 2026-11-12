"""NSE holiday calendar: parsing of the trading and clearing feeds, and the in-memory cache.

Hermetic -- the NSE session is replaced with canned payloads trimmed from the live 2026 feed.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import nse_holiday_client as hol
from app.routers import market_calendar


def _row(date, desc, morning=None, evening=None):
    return {"tradingDate": date, "weekDay": "", "description": desc, "morning_session": morning, "evening_session": evening, "Sr_no": 1}


TRADING = {
    "CM": [
        _row("15-Aug-2026", "Independence Day"),
        _row("08-Nov-2026", "Diwali Laxmi Pujan*"),
        _row("10-Nov-2026", "Diwali-Balipratipada"),
        _row("24-NOV-2026", "Prakash Gurpurb Sri Guru Nanak Dev"),
        _row("bad date", "Junk"),
    ],
    "COM": [
        _row("10-Nov-2026", "Diwali-Balipratipada", "Closed", "Open"),
        _row("25-Dec-2026", "Christmas", "Closed", "Closed"),  # not an equity holiday in this trim
    ],
}
CLEARING = {
    "CM": [
        _row("19-Feb-2026", "Chhatrapati Shivaji Maharaj Jayanti"),
        _row("10-Nov-2026", "Diwali (Bali Pratipada)"),
        _row("24-Nov-2026", "Guru Nanak Jayanti"),
    ],
}


def test_trading_and_clearing_lists_merge_into_one_row_per_date():
    days = {d["date"]: d for d in hol.parse_calendar(TRADING, CLEARING)}
    assert list(days) == sorted(days)
    assert days["2026-11-10"] == {
        "date": "2026-11-10", "name": "Diwali-Balipratipada", "trading_closed": True, "settlement_closed": True,
        "muhurat": False, "weekend": False, "commodity": {"morning": "closed", "evening": "open"},
    }
    # A clearing-only day: the market trades, banks and settlement don't. It keeps the clearing name.
    feb = days["2026-02-19"]
    assert (feb["trading_closed"], feb["settlement_closed"], feb["name"]) == (False, True, "Chhatrapati Shivaji Maharaj Jayanti")
    # The trading list's name wins over the clearing list's spelling, whatever the month casing.
    assert days["2026-11-24"]["name"] == "Prakash Gurpurb Sri Guru Nanak Dev"


def test_a_starred_name_is_a_muhurat_session_and_weekends_are_flagged():
    days = {d["date"]: d for d in hol.parse_calendar(TRADING, CLEARING)}
    assert days["2026-11-08"]["muhurat"] is True and days["2026-11-08"]["name"] == "Diwali Laxmi Pujan"
    assert days["2026-11-08"]["weekend"] is True and days["2026-08-15"]["weekend"] is True
    assert days["2026-11-10"]["weekend"] is False


def test_commodity_sessions_only_annotate_days_already_listed():
    days = {d["date"]: d for d in hol.parse_calendar(TRADING, CLEARING)}
    assert "2026-12-25" not in days
    assert days["2026-11-24"]["commodity"] is None


def test_a_feed_without_equity_rows_is_unavailable_not_an_empty_calendar():
    with pytest.raises(hol.NseUnavailable, match="no equity"):
        hol.parse_calendar({"CM": []}, CLEARING)
    with pytest.raises(hol.NseUnavailable):
        hol.parse_calendar("<html>blocked</html>", CLEARING)


def test_both_feeds_are_asked_for(monkeypatch):
    asked = []

    def get_json(path, params=None):
        asked.append((path, params))
        return TRADING if params == {"type": "trading"} else CLEARING

    monkeypatch.setattr(hol._nse, "get_json", get_json)
    assert any(d["date"] == "2026-11-10" for d in hol._fetch())
    assert asked == [("/api/holiday-master", {"type": "trading"}), ("/api/holiday-master", {"type": "clearing"})]


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1_000_000.0)
    monkeypatch.setattr(hol, "time", SimpleNamespace(monotonic=lambda: now.t))
    monkeypatch.setattr(hol, "_good", None)
    monkeypatch.setattr(hol, "_failed_at", None)
    monkeypatch.setattr(hol, "_last_error", "")
    return now


def _serve(monkeypatch, *results):
    calls = []

    def fetch():
        calls.append(1)
        r = results[min(len(calls), len(results)) - 1]
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(hol, "_fetch", fetch)
    return calls


def test_nse_is_asked_once_per_cache_period(monkeypatch, clock):
    calls = _serve(monkeypatch, hol.parse_calendar(TRADING, CLEARING))
    first = hol.holiday_calendar()
    assert first["stale"] is False and first["source"] == "NSE" and len(first["days"]) == 5
    clock.t += hol.CACHE_TTL - 1
    hol.holiday_calendar()
    assert len(calls) == 1
    clock.t += 2
    hol.holiday_calendar()
    assert len(calls) == 2


def test_a_failure_serves_the_last_good_calendar_as_stale_then_gives_up(monkeypatch, clock):
    calls = _serve(monkeypatch, hol.parse_calendar(TRADING, CLEARING), hol.NseUnavailable("NSE /api/holiday-master failed: HTTP 403"))
    hol.holiday_calendar()
    clock.t += hol.CACHE_TTL
    stale = hol.holiday_calendar()
    assert stale["stale"] is True and len(stale["days"]) == 5 and len(calls) == 2
    clock.t += hol.RETRY_AFTER - 1
    hol.holiday_calendar()
    assert len(calls) == 2
    clock.t += 1
    hol.holiday_calendar()
    assert len(calls) == 3
    clock.t += hol.LAST_GOOD_MAX_AGE
    with pytest.raises(hol.NseUnavailable, match="HTTP 403"):
        hol.holiday_calendar()


def test_no_calendar_at_all_is_a_502(monkeypatch, clock):
    _serve(monkeypatch, hol.NseUnavailable("could not open an NSE session: timed out"))
    with pytest.raises(HTTPException) as e:
        market_calendar.holiday_calendar()
    assert e.value.status_code == 502 and "timed out" in e.value.detail
