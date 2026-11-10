"""IBJA bullion rates: reading the home page, dating its rates, and the fetch cache.

Hermetic -- pages are built from the markup ibjarates.com served on 2026-10-29 (today's-table
spans and the charts' HTML-escaped JSON inputs); no request leaves the test.
"""

import datetime
import html
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import ibja_client as ibja
from app.routers import bullion

D = datetime.date
GOLD = [("27/10/2026", 141431), ("28/10/2026", 142707), ("29/10/2026", 142255)]
SILVER = [("27/10/2026", 192499), ("28/10/2026", 193442), ("29/10/2026", 190478)]


def _chart(input_id, key, closes):
    data = json.dumps({"labels": [d for d, _ in closes], key: [v for _, v in closes]})
    return f'<input type="hidden" name="{input_id}" id="{input_id}" value="{html.escape(data)}" />'


def _page(gold_am="142144", gold_pm="142255", silver_am="190497", silver_pm="190478", gold=GOLD, silver=SILVER):
    return f"""
    <table id="TodayRatesTableDataYes" class="tableContainer ctrate">
      <tr><td>Gold 999</td><td><span id="lblGold999_AM">{gold_am}</span></td>
          <td><span id="lblGold999_PM">{gold_pm}</span></td></tr>
      <tr><td>Gold 995</td><td><span id="lblGold995_AM">141575</span></td>
          <td><span id="lblGold995_PM">141685</span></td></tr>
      <tr><td>Silver 999</td><td><span id="lblSilver999_AM">{silver_am}</span></td>
          <td><span id="lblSilver999_PM">{silver_pm}</span></td></tr>
    </table>
    {_chart("HdnGold", "purity999", gold) if gold is not None else ""}
    {_chart("HdnSilver", "silverRate", silver) if silver is not None else ""}
    """


@pytest.mark.parametrize("raw, expected", [("142144", 142144), ("1,42,144", 142144), (" 190478 ", 190478), (142255, 142255),
                                           ("", None), ("-", None), ("0", None), ("NA", None), (None, None)])
def test_num_reads_every_shape_and_treats_blank_as_absent(raw, expected):
    assert ibja._num(raw) == expected


def test_closing_rate_is_dated_by_the_chart_entry_it_equals():
    r = ibja.parse_page(_page(), today=D(2026, 10, 29))
    assert r["gold"] == {
        "unit": "10 g", "date": "2026-10-29", "session": "PM", "rate": 142255, "am": 142144, "pm": 142255,
        "prev_close": 142707, "prev_date": "2026-10-28",
        "history": [{"date": "2026-10-27", "close": 141431}, {"date": "2026-10-28", "close": 142707},
                    {"date": "2026-10-29", "close": 142255}],
    }
    s = r["silver"]
    assert (s["unit"], s["date"], s["rate"], s["prev_close"]) == ("1 kg", "2026-10-29", 190478, 193442)


def test_a_weekend_keeps_the_last_trading_days_date():
    # Saturday: IBJA publishes nothing, the page still shows Thursday's rates.
    assert ibja.parse_page(_page(), today=D(2026, 10, 31))["gold"]["date"] == "2026-10-29"


def test_an_opening_rate_without_its_close_is_todays():
    gold = ibja.parse_page(_page(gold_am="143000", gold_pm=""), today=D(2026, 10, 30))["gold"]
    assert (gold["date"], gold["session"], gold["rate"], gold["pm"]) == ("2026-10-30", "AM", 143000, None)
    assert (gold["prev_close"], gold["prev_date"]) == (142255, "2026-10-29")
    assert gold["history"][-1]["date"] == "2026-10-29"


def test_a_close_newer_than_the_chart_is_todays():
    gold = ibja.parse_page(_page(gold=GOLD[:2]), today=D(2026, 10, 29))["gold"]
    assert (gold["date"], gold["session"], gold["prev_close"]) == ("2026-10-29", "PM", 142707)


def test_a_date_contradicting_the_chart_is_unknown_not_guessed():
    # The chart already holds today's close, yet the table shows a different, unmatched rate.
    gold = ibja.parse_page(_page(gold_pm="150000"), today=D(2026, 10, 29))["gold"]
    assert (gold["date"], gold["rate"], gold["prev_close"], gold["prev_date"]) == (None, 150000, None, None)


def test_an_empty_todays_table_falls_back_to_the_last_close():
    gold = ibja.parse_page(_page(gold_am="", gold_pm=""), today=D(2026, 10, 30))["gold"]
    assert (gold["date"], gold["session"], gold["rate"], gold["am"], gold["pm"]) == ("2026-10-29", "PM", 142255, None, None)
    assert gold["prev_close"] == 142707


def test_an_implausible_value_is_absent_never_shown():
    # A per-gram figure where per-10 g belongs: dropped, so the chart's close is shown instead.
    gold = ibja.parse_page(_page(gold_am="14214", gold_pm="14226"), today=D(2026, 10, 29))["gold"]
    assert (gold["am"], gold["pm"], gold["rate"], gold["date"]) == (None, None, 142255, "2026-10-29")
    # Nothing readable for gold at all: gold is None, silver still read.
    r = ibja.parse_page(_page(gold_am="14214", gold_pm="14226", gold=None), today=D(2026, 10, 29))
    assert r["gold"] is None and r["silver"]["rate"] == 190478


def test_bad_chart_entries_are_dropped():
    gold = [("27/10/2026", 141431), ("not a date", 142000), ("28/10/2026", 12), ("29/10/2026", 142255)]
    closes = ibja._closes(_page(gold=gold), "gold")
    assert closes == [(D(2026, 10, 27), 141431), (D(2026, 10, 29), 142255)]


def test_a_page_with_no_rates_is_unavailable():
    with pytest.raises(ibja.IbjaUnavailable):
        ibja.parse_page("<html><body>Service temporarily unavailable</body></html>", today=D(2026, 10, 29))


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1_000_000.0)
    monkeypatch.setattr(ibja, "time", SimpleNamespace(monotonic=lambda: now.t))
    monkeypatch.setattr(ibja, "_good", None)
    monkeypatch.setattr(ibja, "_failed_at", None)
    monkeypatch.setattr(ibja, "_last_error", "")
    return now


def _serve(monkeypatch, *pages):
    calls = []

    def fetch():
        calls.append(1)
        page = pages[min(len(calls), len(pages)) - 1]
        if isinstance(page, Exception):
            raise page
        return page

    monkeypatch.setattr(ibja, "_fetch_page", fetch)
    return calls


def test_the_page_is_fetched_once_per_cache_period(monkeypatch, clock):
    calls = _serve(monkeypatch, _page())
    first = ibja.latest_rates()
    assert first["stale"] is False and first["source"] == "IBJA" and first["gold"]["rate"] == 142255
    clock.t += ibja.CACHE_TTL - 1
    ibja.latest_rates()
    assert len(calls) == 1
    clock.t += 2
    ibja.latest_rates()
    assert len(calls) == 2


def test_a_failure_serves_the_last_good_reading_as_stale_then_gives_up(monkeypatch, clock):
    calls = _serve(monkeypatch, _page(), ibja.IbjaUnavailable("IBJA answered HTTP 503"))
    ibja.latest_rates()
    clock.t += ibja.CACHE_TTL
    stale = ibja.latest_rates()
    assert stale["stale"] is True and stale["gold"]["rate"] == 142255 and len(calls) == 2
    # Not retried until RETRY_AFTER has passed.
    clock.t += ibja.RETRY_AFTER - 1
    ibja.latest_rates()
    assert len(calls) == 2
    clock.t += 1
    ibja.latest_rates()
    assert len(calls) == 3
    clock.t += ibja.LAST_GOOD_MAX_AGE
    with pytest.raises(ibja.IbjaUnavailable, match="HTTP 503"):
        ibja.latest_rates()


def test_no_good_reading_at_all_is_a_502(monkeypatch, clock):
    _serve(monkeypatch, ibja.IbjaUnavailable("could not reach IBJA: timed out"))
    with pytest.raises(HTTPException) as e:
        bullion.ibja_rates()
    assert e.value.status_code == 502 and "timed out" in e.value.detail
