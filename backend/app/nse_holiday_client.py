"""NSE's market holiday calendar, for the holiday tile at the top of every page.

Read from the feed behind nseindia.com/resources/exchange-communication-holidays:
/api/holiday-master?type=trading and ?type=clearing. Each answers one list per segment
("CM" equity, "FO", "CD", "COM", "MF", ...) of rows like

    {"tradingDate": "10-Nov-2026", "weekDay": "Tuesday", "description": "Diwali-Balipratipada",
     "morning_session": null, "evening_session": null, "Sr_no": 19}

for the current calendar year. Three things in it matter for the tile:

- The trading and clearing lists differ. On a clearing-only day (19 Feb, 19 Mar, 1 Apr and
  26 Aug in 2026) the market trades but banks and settlement are shut. Such a day is not a
  mutual-fund business day: on each of those four days only ~5,600 schemes published a NAV,
  against ~8,700 on an ordinary one. So a day carries both flags.
- A trading-list name ending in "*" marks a special Muhurat session (Diwali Laxmi Pujan, a
  Sunday in 2026). Its hours come in a separate NSE circular and are not in the feed.
- The trading list also names holidays that fall on a weekend. They close nothing that was
  open, so the tile skips them as "next holiday"; they are kept, flagged `weekend`.
- "COM" rows carry MCX-style morning and evening sessions ("Closed" / "Open"): kept as the
  day's `commodity` note for days already in the list.

Nothing is written to disk or the database (the owner wants nothing from NSE stored; this is
the minimum to keep a header tile on every page from calling NSE on every page load): the
calendar is held in memory for CACHE_TTL, and when NSE fails the last good copy is served,
flagged stale, for up to LAST_GOOD_MAX_AGE.
"""

from __future__ import annotations

import datetime
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from app.nse_ipo_client import NseUnavailable
# The IPO client's session: it holds the cookies NSE requires, so one primed session serves both.
from app.nse_ipo_client import _nse

logger = logging.getLogger("nse_holiday_client")

SOURCE_URL = "https://www.nseindia.com/resources/exchange-communication-holidays"
CACHE_TTL = 12 * 3600
RETRY_AFTER = 600
LAST_GOOD_MAX_AGE = 7 * 86400

__all__ = ["NseUnavailable", "parse_calendar", "holiday_calendar"]


def _date(v: Any) -> Optional[datetime.date]:
    """'10-Nov-2026' (any month casing) -> date(2026, 11, 10)."""
    try:
        return datetime.datetime.strptime(str(v).strip(), "%d-%b-%Y").date()
    except ValueError:
        return None


def _text(v: Any) -> str:
    return " ".join(str(v).split()) if v is not None else ""


def _session(v: Any) -> Optional[str]:
    s = _text(v).lower()
    return "closed" if s == "closed" else "open" if s == "open" else None


def parse_calendar(trading: Any, clearing: Any) -> List[Dict[str, Any]]:
    """One row per date, oldest first, from the trading and clearing feeds."""
    days: Dict[datetime.date, Dict[str, Any]] = {}

    def entry(d: datetime.date) -> Dict[str, Any]:
        return days.setdefault(d, {
            "date": d.isoformat(),
            "name": "",
            "trading_closed": False,
            "settlement_closed": False,
            "muhurat": False,
            "weekend": d.weekday() >= 5,
            "commodity": None,
        })

    def rows(feed: Any, segment: str) -> List[Dict[str, Any]]:
        got = feed.get(segment) if isinstance(feed, dict) else None
        return [r for r in got if isinstance(r, dict)] if isinstance(got, list) else []

    equity = rows(trading, "CM")
    if not equity:
        raise NseUnavailable("NSE's holiday list has no equity (CM) rows -- has the feed changed?")
    for r in equity:
        d = _date(r.get("tradingDate"))
        if d is None:
            continue
        name = _text(r.get("description"))
        e = entry(d)
        e["trading_closed"] = True
        e["muhurat"] = name.endswith("*")
        e["name"] = name.rstrip("*").strip()
    for r in rows(clearing, "CM"):
        d = _date(r.get("tradingDate"))
        if d is None:
            continue
        e = entry(d)
        e["settlement_closed"] = True
        e["name"] = e["name"] or _text(r.get("description"))
    for r in rows(trading, "COM"):
        d = _date(r.get("tradingDate"))
        if d is None or d not in days:
            continue
        morning, evening = _session(r.get("morning_session")), _session(r.get("evening_session"))
        if morning or evening:
            days[d]["commodity"] = {"morning": morning, "evening": evening}
    return [days[d] for d in sorted(days)]


# --- fetching and caching ----------------------------------------------------------------

_lock = threading.Lock()
_good: Optional[Tuple[float, Dict[str, Any]]] = None  # (monotonic time, response)
_failed_at: Optional[float] = None
_last_error = ""


def _fetch() -> List[Dict[str, Any]]:
    trading = _nse.get_json("/api/holiday-master", {"type": "trading"})
    clearing = _nse.get_json("/api/holiday-master", {"type": "clearing"})
    return parse_calendar(trading, clearing)


def cached_calendar() -> Optional[Dict[str, Any]]:
    """The last good calendar if one is held within LAST_GOOD_MAX_AGE, without ever fetching:
    for callers that must not wait on NSE (the NAV staleness check, read on every poll).
    Deliberately not under _lock, which holiday_calendar() holds across its fetch: _good is
    replaced whole (one reference assignment), so reading it unlocked is safe."""
    good = _good
    if good and time.monotonic() - good[0] < LAST_GOOD_MAX_AGE:
        return good[1]
    return None


def holiday_calendar() -> Dict[str, Any]:
    """The calendar, from memory while fresh. Raises NseUnavailable when NSE fails and no
    good copy from within LAST_GOOD_MAX_AGE is held."""
    global _good, _failed_at, _last_error
    # Held across the fetch: every page's tile asks at once after a restart; one request serves them.
    with _lock:
        now = time.monotonic()
        if _good and now - _good[0] < CACHE_TTL:
            return _good[1]
        if _failed_at is None or now - _failed_at >= RETRY_AFTER:
            try:
                days = _fetch()
                fetched_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
                _good = (now, {"source": "NSE", "url": SOURCE_URL, "fetched_at": fetched_at, "stale": False, "days": days})
                _failed_at = None
                return _good[1]
            except NseUnavailable as e:
                _failed_at, _last_error = now, str(e)
                logger.warning("NSE holiday calendar fetch failed: %s", e)
        if _good and now - _good[0] < LAST_GOOD_MAX_AGE:
            return {**_good[1], "stale": True}
        raise NseUnavailable(_last_error or "NSE holiday calendar unavailable")
