"""AMFI's fund-performance feed (the data behind amfiindia.com/otherdata/fund-performance,
served by CRISIL through AMFI's own gateway).

Why this exists: AMFI's daily NAV file leaves the Plan and Option columns blank for about
40% of its rows, so a scheme's plan cannot be read off it. This feed publishes, per fund,
the Direct-plan and Regular-plan NAV side by side on a stated date -- which identifies our
scheme codes by arithmetic instead of by guesswork (see amfi_sync.resolve_plan_options).

It also carries each scheme's SEBI riskometer level and AUM, which AMFI publishes nowhere
else in machine-readable form: both are stored (schemes.riskometer, amfi_fund_snapshot).

The endpoints are undocumented -- they are what the page itself calls. Requests are POSTs
with a JSON body and the whole open-ended universe is ~46 sub-category calls, so this is
run at most daily, never per page view.
"""

from __future__ import annotations

import datetime
import json
import logging
import ssl
import time
import urllib.request
from typing import Any, Dict, Iterator, List, Optional, Tuple

from app.amfi_client import read_body

logger = logging.getLogger("amfi_perf_client")

#: One response must arrive whole within this (a sub-category is a few hundred KB at most).
RESPONSE_DEADLINE_SECONDS = 120.0
#: Pause before retry n is n times this.
RETRY_BACKOFF_SECONDS = 3.0


class IncompleteFeed(Exception):
    """A call the day's picture depends on failed, so the day is not used. Before this, a
    failed sub-category simply contributed no rows: a day missing a whole asset class still
    passed the row-count test, and the fund snapshot -- replaced whole -- lost those funds."""

PERF_PAGE_URL = "https://www.amfiindia.com/otherdata/fund-performance"
PERF_API_BASE = "https://www.amfiindia.com/gateway/pollingsebi/api/amfi"

#: The feed's own top-level asset classes. Their ids are stable and come back from
#: /fundperformancefilters; hard-coding the range only avoids one extra call.
CATEGORY_IDS = (1, 2, 3, 4, 5, 6)

#: Open Ended. Close Ended is maturityType 2 and is not synced: those schemes cannot be
#: bought and their NAVs are not what a holder of an open-ended plan needs matched.
MATURITY_OPEN_ENDED = 1

#: A trading day's feed lists ~2,000 funds. The feed's own report date runs on through
#: weekends and holidays, when it lists only the ~100 funds that publish a NAV every calendar
#: day -- a sample, not the day's picture: resolving against it confirms almost nothing, and
#: the fund snapshot, which is replaced whole, would lose 95% of its funds.
FULL_FEED_MIN_ROWS = 1000


class AmfiPerfClient:
    #: The last call's failure as "<endpoint>: <error>" (e.g. an HTTP 503); None after a call
    #: that answered. Kept so a caller can say WHY the feed was unusable, not only that it was.
    last_error: Optional[str] = None

    def __init__(self, user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36", timeout: int = 60):
        from app.core.config import amfi_ssl_context

        self.headers = {
            "User-Agent": user_agent,
            "Content-Type": "application/json",
            "Accept": "application/json",
            # The gateway is the site's own; identifying the page keeps the request
            # indistinguishable from what a browser on that page sends.
            "Referer": PERF_PAGE_URL,
        }
        self.timeout = timeout
        self.ssl_ctx: ssl.SSLContext = amfi_ssl_context()

    def _post(self, path: str, payload: Dict[str, Any], attempts: int = 3) -> Optional[Dict[str, Any]]:
        body = json.dumps(payload).encode()
        self.last_error = None
        last_err: Optional[Exception] = None
        for attempt in range(attempts):
            req = urllib.request.Request(f"{PERF_API_BASE}/{path}", data=body, headers=self.headers, method="POST")
            try:
                with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=self.timeout) as resp:
                    if resp.status != 200:
                        last_err = RuntimeError(f"HTTP {resp.status}")
                    else:
                        raw, _framed = read_body(resp, RESPONSE_DEADLINE_SECONDS, f"fund-performance {path}")
                        parsed = json.loads(raw.decode("utf-8", errors="ignore"))
                        if isinstance(parsed, dict):
                            return parsed
                        last_err = RuntimeError(f"answered {type(parsed).__name__}, not an object")
            except Exception as e:  # noqa: BLE001 -- retried, then reported
                last_err = e
            if attempt < attempts - 1:
                time.sleep(RETRY_BACKOFF_SECONDS * (attempt + 1))
        logger.warning(f"AMFI fund-performance {path} failed after {attempts} attempts: {last_err}")
        self.last_error = f"{path}: {last_err}"
        return None

    def _cause(self) -> str:
        """' (<endpoint>: <error>)' when the last call failed, '' when it answered."""
        return f" ({self.last_error})" if self.last_error else ""

    def report_date(self) -> Optional[str]:
        """The latest date the feed itself offers, as 'DD-Mon-YYYY'. Its own value is used
        verbatim rather than today's date: the feed lags NAVs by a day or two."""
        body = self._post("fundperformancefilters", {})
        return ((body or {}).get("data") or {}).get("reportDate")

    def sub_categories(self, category_id: int) -> List[Dict[str, Any]]:
        """The category's sub-categories. IncompleteFeed when the call fails or answers
        nothing: every category has sub-categories, so an empty answer is a failure too."""
        body = self._post("getsubcategory", {"category": category_id})
        subs = (body or {}).get("data")
        if not isinstance(subs, list) or not subs:
            raise IncompleteFeed(f"no sub-categories for category {category_id}{self._cause()}")
        return subs

    def fetch_all(self, report_date: Optional[str] = None) -> Iterator[Dict[str, Any]]:
        """Every open-ended fund the feed covers, one row per fund (not per plan).

        All or nothing: IncompleteFeed as soon as a call fails, so a caller never mistakes
        part of a day for the whole of it. A sub-category that answers with no funds is not a
        failure (some are empty on a given day); one whose call fails is."""
        report_date = report_date or self.report_date()
        if not report_date:
            raise IncompleteFeed(f"the feed gives no report date{self._cause()}")
        for category_id in CATEGORY_IDS:
            for sub in self.sub_categories(category_id):
                body = self._post("fundperformance", {
                    "maturityType": MATURITY_OPEN_ENDED,
                    "category": category_id,
                    "subCategory": sub["id"],
                    "mfid": 0,
                    "reportDate": report_date,
                })
                rows = (body or {}).get("data") if body is not None else None
                if body is None or (rows is not None and not isinstance(rows, list)):
                    raise IncompleteFeed(f"{report_date}: sub-category {sub.get('name') or sub.get('id')} "
                                         f"of category {category_id} could not be fetched{self._cause()}")
                for row in rows or []:
                    yield {**row, "_category_id": category_id, "_sub_category": sub.get("name")}

    def fetch_latest_full(self, max_days_back: int = 7,
                          min_rows: int = FULL_FEED_MIN_ROWS) -> Tuple[Optional[str], List[Dict[str, Any]]]:
        """The newest report date that carries a full trading day, with its rows; (None, [])
        when none of the last `max_days_back` days does. Saturdays and Sundays are skipped
        without a fetch; a weekday holiday gives itself away by its row count.

        IncompleteFeed, naming the endpoint and error, when the portal itself fails: no usable
        report date, or a call for a day's funds failing. That is a different fact from "no
        full trading day" and is reported as one -- the gateway's 503s of 2-3 Dec 2026 were
        shown as "no full trading day in the last week", which read as a data problem rather
        than AMFI's outage. A day whose fetch was incomplete is never returned: the attempt
        stops there, since the portal failing one day's calls will not answer an older day's
        any better."""
        raw = self.report_date()
        latest = parse_nav_date(raw)
        if latest is None:
            if raw:
                raise IncompleteFeed(f"the feed's report date {raw!r} could not be read")
            raise IncompleteFeed(f"the feed gives no report date{self._cause()}")
        for back in range(max_days_back + 1):
            day = latest - datetime.timedelta(days=back)
            if day.weekday() >= 5:
                continue
            label = day.strftime("%d-%b-%Y")
            try:
                rows = list(self.fetch_all(label))
            except IncompleteFeed as e:
                logger.warning(f"AMFI fund-performance: {e}; not using a partial day.")
                raise
            if len(rows) >= min_rows:
                return label, rows
            logger.info(f"AMFI fund-performance {label}: {len(rows)} funds, not a full trading day; trying the day before.")
        return None, []


def parse_nav_date(raw: Optional[str]) -> Optional[datetime.date]:
    """The feed states the NAV date per row ('21-Sep-2026'); it can trail the report date."""
    if not raw:
        return None
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    return None


def to_nav(raw: Any) -> Optional[float]:
    """NAVs arrive as strings, and a plan a fund does not offer comes back blank or '-'."""
    if raw in (None, "", "-", "N.A.", "NA"):
        return None
    try:
        value = float(str(raw).replace(",", ""))
    except ValueError:
        return None
    return value if value > 0 else None
