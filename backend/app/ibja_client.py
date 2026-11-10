"""IBJA's benchmark bullion rates -- Gold 999 per 10 g and Silver 999 per kg -- read from the
public home page at ibjarates.com, for the Calculator page's rate tiles.

IBJA (India Bullion and Jewellers Association) publishes an opening (AM) and a closing (PM)
rate on trading days, none on weekends or central-government holidays, excluding GST and
making charges. RBI prices Sovereign Gold Bond redemptions from its Gold 999 closing rate.
IBJA sells an API but offers no free one, so this reads what the page shows:

- today's table: <span id="lblGold999_AM">142144</span>, lblGold999_PM, and the same for
  Silver999. A rate not yet published is blank.
- the charts' data: hidden inputs HdnGold and HdnSilver holding HTML-escaped JSON,
  {"labels": ["29/10/2026", ...], "purity999": [...]} and {..., "silverRate": [...]}:
  about four months of closing rates, one per trading day.

Today's table carries no date. A closing rate is dated by the chart entry it equals; one
newer than the chart, or an opening rate with no closing rate yet, is today's (IBJA
publishes both on the day). A date that contradicts the chart is left unknown rather than
guessed. A value outside its metal's plausible range is treated as absent, so a page layout
change shows "unavailable", never a wrong price.

The page is fetched at most once per CACHE_TTL. When IBJA fails, the last good reading is
served, flagged stale, for up to LAST_GOOD_MAX_AGE, and a failed fetch is not retried for
RETRY_AFTER, so a dead site does not hold every request for the full timeout.
"""

from __future__ import annotations

import datetime
import html
import json
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests

logger = logging.getLogger("ibja_client")

IBJA_URL = "https://ibjarates.com/"
USER_AGENT = "myFinonce/0.1 (personal dashboard)"
TIMEOUT_SECONDS = 15
CACHE_TTL = 900
RETRY_AFTER = 120
LAST_GOOD_MAX_AGE = 3 * 86400
HISTORY_POINTS = 30

IST = ZoneInfo("Asia/Kolkata")

# Per-metal page fields, unit and plausible range. Gold at ₹30,000 per 10 g was last seen in
# 2019; a per-gram figure (~₹14,000 gold, ~₹190 silver) falls below either floor.
_METALS = {
    "gold": {"span": "Gold999", "chart": "HdnGold", "series": "purity999", "unit": "10 g", "range": (30_000, 1_000_000)},
    "silver": {"span": "Silver999", "chart": "HdnSilver", "series": "silverRate", "unit": "1 kg", "range": (30_000, 2_000_000)},
}


class IbjaUnavailable(RuntimeError):
    """IBJA could not be reached, or its page no longer has readable rates."""


# --- parsing ----------------------------------------------------------------------------

def _num(v: Any) -> Optional[float]:
    """'142144', '1,42,144' or 142144 -> 142144.0. Blank, '-', zero and junk mean absent."""
    if v is None or isinstance(v, bool):
        return None
    s = str(v).replace(",", "").strip()
    try:
        n = float(s)
    except ValueError:
        return None
    return n if n > 0 else None


def _in_range(metal: str, v: Optional[float]) -> Optional[float]:
    lo, hi = _METALS[metal]["range"]
    return v if v is not None and lo <= v <= hi else None


def _span(page: str, span_id: str) -> Optional[float]:
    m = re.search(rf'<span[^>]*\bid="{span_id}"[^>]*>([^<]*)</span>', page)
    return _num(m.group(1)) if m else None


def _date(v: Any) -> Optional[datetime.date]:
    """'29/10/2026' -> date(2026, 10, 29)."""
    try:
        return datetime.datetime.strptime(str(v).strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def _closes(page: str, metal: str) -> List[Tuple[datetime.date, float]]:
    """The chart's closing rates, oldest first; entries with a bad date or value dropped."""
    spec = _METALS[metal]
    m = re.search(rf'<input[^>]*\bid="{spec["chart"]}"[^>]*\bvalue="([^"]*)"', page)
    if not m:
        return []
    try:
        data = json.loads(html.unescape(m.group(1)))
        labels, values = data["labels"], data[spec["series"]]
    except (ValueError, KeyError, TypeError):
        return []
    out: Dict[datetime.date, float] = {}
    for label, value in zip(labels, values):
        d, v = _date(label), _in_range(metal, _num(value))
        if d and v:
            out[d] = v
    return sorted(out.items())


def _session(
    am: Optional[float], pm: Optional[float], closes: List[Tuple[datetime.date, float]], today: datetime.date
) -> Optional[Tuple[Optional[datetime.date], str, float]]:
    """(date, "AM" | "PM", rate) for the latest rate the page shows."""
    newer_than_chart = not closes or closes[-1][0] < today
    if pm is not None:
        # The last few only: an equal rate weeks back is a coincidence, not this session.
        for d, v in reversed(closes[-5:]):
            if v == pm:
                return d, "PM", pm
        return (today if newer_than_chart else None), "PM", pm
    if am is not None:
        return (today if newer_than_chart else None), "AM", am
    # Nothing in today's table (before the day's first rate, say): the chart's last close.
    if closes:
        return closes[-1][0], "PM", closes[-1][1]
    return None


def _metal(page: str, metal: str, today: datetime.date) -> Optional[Dict[str, Any]]:
    spec = _METALS[metal]
    am = _in_range(metal, _span(page, f'lbl{spec["span"]}_AM'))
    pm = _in_range(metal, _span(page, f'lbl{spec["span"]}_PM'))
    closes = _closes(page, metal)
    session = _session(am, pm, closes, today)
    if session is None:
        return None
    date, which, rate = session
    prev = [(d, v) for d, v in closes if d < date] if date else []
    history = [(d, v) for d, v in closes if not date or d <= date][-HISTORY_POINTS:]
    return {
        "unit": spec["unit"],
        "date": date.isoformat() if date else None,
        "session": which,
        "rate": rate,
        "am": am,
        "pm": pm,
        "prev_close": prev[-1][1] if prev else None,
        "prev_date": prev[-1][0].isoformat() if prev else None,
        "history": [{"date": d.isoformat(), "close": v} for d, v in history],
    }


def parse_page(page: str, today: datetime.date) -> Dict[str, Any]:
    """Gold and silver readings from the home page's HTML; a metal that can't be read is None."""
    gold, silver = _metal(page, "gold", today), _metal(page, "silver", today)
    if gold is None and silver is None:
        raise IbjaUnavailable("IBJA's page has no readable Gold 999 or Silver 999 rate (has its layout changed?)")
    return {"gold": gold, "silver": silver}


# --- fetching and caching ----------------------------------------------------------------

_lock = threading.Lock()
_good: Optional[Tuple[float, Dict[str, Any]]] = None  # (monotonic time, response)
_failed_at: Optional[float] = None
_last_error = ""


def _fetch_page() -> str:
    try:
        resp = requests.get(IBJA_URL, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_SECONDS)
    except requests.RequestException as e:
        raise IbjaUnavailable(f"could not reach IBJA: {e}") from e
    if resp.status_code != 200:
        raise IbjaUnavailable(f"IBJA answered HTTP {resp.status_code}")
    return resp.text


def latest_rates() -> Dict[str, Any]:
    """The latest IBJA reading, from cache while fresh. Raises IbjaUnavailable when IBJA fails
    and no good reading from within LAST_GOOD_MAX_AGE is held."""
    global _good, _failed_at, _last_error
    # Held across the fetch: concurrent tiles wait for one request instead of each sending one.
    with _lock:
        now = time.monotonic()
        if _good and now - _good[0] < CACHE_TTL:
            return _good[1]
        if _failed_at is None or now - _failed_at >= RETRY_AFTER:
            try:
                rates = parse_page(_fetch_page(), today=datetime.datetime.now(IST).date())
                fetched_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
                _good = (now, {"source": "IBJA", "url": IBJA_URL, "fetched_at": fetched_at, "stale": False, **rates})
                _failed_at = None
                return _good[1]
            except IbjaUnavailable as e:
                _failed_at, _last_error = now, str(e)
                logger.warning("IBJA rates fetch failed: %s", e)
        if _good and now - _good[0] < LAST_GOOD_MAX_AGE:
            return {**_good[1], "stale": True}
        raise IbjaUnavailable(_last_error or "IBJA rates unavailable")
