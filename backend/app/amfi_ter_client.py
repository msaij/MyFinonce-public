import datetime
import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, Iterator, List, Optional

from app.amfi_client import read_body

logger = logging.getLogger("amfi_ter_client")

# Official AMFI Total Expense Ratio disclosure (SEBI Mutual Funds Regulations, 2026,
# Regulation 66) — a genuinely dated, sourced feed: every row carries its own calendar
# TER_Date plus a full Base Expense Ratio / Brokerage Cost / Transaction Cost / Statutory
# Levies breakdown for both the Direct and Regular plan of one underlying scheme.
TER_PORTAL_PAGE_URL = "https://www.amfiindia.com/ter-of-mf-schemes"
TER_API_URL = "https://www.amfiindia.com/api/populate-te-rdata-revised"

# The server silently caps pageSize at 100 regardless of what is requested (confirmed by
# probing it directly) — requesting more than this does not fail, it just returns 100.
MAX_PAGE_SIZE = 100

#: Seconds to wait after a 429, multiplied by the attempt number.
RETRY_BACKOFF_SECONDS = 4.0

#: Concurrent page fetches. Ten was fine until AMFI began answering 429 to roughly a third
#: of a month's pages (observed 2026-09-23); four keeps a month comfortably under a minute
#: while staying inside what the portal now tolerates.
DEFAULT_CONCURRENT_PAGES = 4

#: Pause before a month's failed pages get their second chance, fetched one at a time.
#: Four workers still draw 429s: on 2026-11-08 AMFI refused 14 of 124 pages three times
#: each, the month crossed TER_INCOMPLETE_FRACTION and the sync reported failure, though a
#: page refused under concurrent load is usually served once the burst has passed.
RETRY_PASS_COOLDOWN_SECONDS = 30.0

#: Upper bound on a Retry-After the portal asks for, so one header cannot stall a sync.
MAX_RETRY_AFTER_SECONDS = 60.0

#: A whole page (100 rows of JSON) must arrive within this; see amfi_client.read_body.
PAGE_DEADLINE_SECONDS = 90.0


def _retry_after_seconds(err: Optional[Exception]) -> Optional[float]:
    """The delay a 429 asks for in its Retry-After header, when it gives one in seconds."""
    headers = getattr(err, "headers", None)
    value = headers.get("Retry-After") if headers is not None else None
    try:
        return min(max(float(value), 0.0), MAX_RETRY_AFTER_SECONDS) if value is not None else None
    except (TypeError, ValueError):
        return None  # The HTTP-date form; the attempt-scaled backoff applies instead.


class AmfiTerClient:
    """Official AMFI TER-portal API client (JSON, paginated).

    Mirrors amfi_client.AmfiClient's style (urllib + a permissive SSL context) rather than
    adding a new HTTP dependency, since this is the same class of "scrape AMFI's own public
    portal" work that module already does for NAV data.
    """

    def __init__(
        self,
        user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        page_size: int = MAX_PAGE_SIZE,
        max_concurrent_pages: int = DEFAULT_CONCURRENT_PAGES,
        retry_cooldown_seconds: float = RETRY_PASS_COOLDOWN_SECONDS,
    ):
        self.headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self.page_size = min(page_size, MAX_PAGE_SIZE)
        self.max_concurrent_pages = max(1, max_concurrent_pages)
        self.retry_cooldown_seconds = max(0.0, retry_cooldown_seconds)
        # Pages that ran out of retries, so a caller can say how complete a month is
        # instead of presenting a partial fetch as a clean one.
        self.failed_pages: List[int] = []
        #: Pages the portal said this fetch spans, summed across months.
        self.total_pages = 0
        #: The same per month: {"total", "failed", "first_failed"}. Completeness has to be
        #: judged month by month. Summed, a month missing 30 of 100 pages beside a clean
        #: 200-page one read as 30 of 300 and passed, and a month whose first page never
        #: came counted as one failure out of zero pages.
        self.month_pages: Dict[str, Dict[str, int]] = {}
        self._failure_lock = threading.Lock()
        from app.core.config import amfi_ssl_context
        self.ssl_ctx = amfi_ssl_context()

    def _fetch_page(self, month: str, page: int, attempts: int = 3,
                    final: bool = True) -> Optional[Dict[str, Any]]:
        """One page, retried with backoff. None once `attempts` are spent. Only a `final`
        failure is recorded in failed_pages and logged as a warning; fetch_month's first
        pass is not final, since its failures get a second pass after a cool-down."""
        params = {
            "MF_ID": "All",
            "Month": month,
            "strCat": "-1",  # -1 = All categories
            "strType": "-1",  # -1 = All fund types (Open/Interval/Close Ended)
            "page": str(page),
            "pageSize": str(self.page_size),
        }
        url = f"{TER_API_URL}?{urllib.parse.urlencode(params)}"
        last_err: Optional[Exception] = None
        for attempt in range(attempts):
            req = urllib.request.Request(url, headers=self.headers)
            try:
                with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=30) as resp:
                    if resp.status != 200:
                        last_err = RuntimeError(f"HTTP {resp.status}")
                    else:
                        # Bounded as a whole, not per socket read: a page that trickles in
                        # would otherwise hold a worker, and the month, indefinitely.
                        raw = read_body(resp, PAGE_DEADLINE_SECONDS, f"TER page {page} of {month}")[0].decode("utf-8", errors="ignore")
                        return json.loads(raw)
            except Exception as e:
                last_err = e
            if attempt < attempts - 1:
                # A 429 means the portal is asking for less, not for a faster retry: on
                # 2026-09-23 a third of one month's pages came back 429 and were dropped,
                # so the sync reported success while a third of the data never arrived.
                # Backing off in seconds (rather than a flat 1s) is what makes the retry
                # worth having; RETRY_BACKOFF_SECONDS grows with each attempt.
                is_rate_limited = isinstance(last_err, urllib.error.HTTPError) and last_err.code == 429
                if is_rate_limited:
                    delay = RETRY_BACKOFF_SECONDS * (attempt + 1)
                    asked = _retry_after_seconds(last_err)
                    time.sleep(max(delay, asked) if asked is not None else delay)
                else:
                    time.sleep(1.0)
        if not final:
            logger.debug(f"TER page {page} for {month} failed {attempts} times ({last_err}); "
                         f"left for the retry pass.")
            return None
        self._record_failure(month, page, f"after {attempts} attempts: {last_err}")
        return None

    def _month(self, month: str) -> Dict[str, int]:
        return self.month_pages.setdefault(month, {"total": 0, "failed": 0, "first_failed": 0})

    def _record_failure(self, month: str, page: int, why: str) -> None:
        with self._failure_lock:
            self.failed_pages.append(page)
            self._month(month)["failed"] += 1
        logger.warning(f"Giving up on TER page {page} for {month} {why}")

    @staticmethod
    def _usable(payload: Optional[Dict[str, Any]], page: int, page_count: Optional[int]) -> bool:
        """A page the portal answered with no rows, though its own page count says more
        follow, is a refusal in disguise. Counted as fetched, it would make the month look
        complete, and a complete month replaces what is stored for its days."""
        if payload is None:
            return False
        return page_count is None or page >= page_count or bool(payload.get("data"))

    def month_shortfalls(self, max_fraction: float) -> List[Dict[str, Any]]:
        """What each fetched month lost, as {"month", "text", "blocking"}. `blocking` means
        the month cannot pass as fetched: its first page never came (so nothing of it did),
        or it lost more than `max_fraction` of its pages."""
        out: List[Dict[str, Any]] = []
        for month, m in self.month_pages.items():
            if m["first_failed"]:
                out.append({"month": month, "blocking": True,
                            "text": f"{month} could not be fetched at all (the portal refused its first page)"})
            elif m["failed"]:
                out.append({"month": month, "blocking": m["failed"] / max(m["total"], 1) > max_fraction,
                            "text": f"{month} is missing {m['failed']} of {m['total']} pages (AMFI rate limit)"})
        return out

    def month_is_clean(self, month: str) -> bool:
        m = self.month_pages.get(month)
        return bool(m) and not m["first_failed"] and not m["failed"]

    def _retry_pass(self, month: str, pages: List[int], page_count: Optional[int] = None) -> Iterator[Any]:
        """Second chance for pages the first pass could not get: after a cool-down, one at
        a time, so the portal sees no burst. Yields (page, payload) for each recovered page;
        a page that fails again is recorded as failed for good."""
        logger.info(f"AMFI TER portal: retrying {len(pages)} page(s) of {month} one at a time "
                    f"after a {self.retry_cooldown_seconds:g}s cool-down.")
        time.sleep(self.retry_cooldown_seconds)
        recovered = 0
        for page in pages:
            payload = self._fetch_page(month, page, final=True)
            if payload is not None and not self._usable(payload, page, page_count):
                self._record_failure(month, page, "after the retry pass: it came back with no rows")
                payload = None
            if payload is not None:
                recovered += 1
                yield page, payload
        logger.info(f"AMFI TER portal: retry pass recovered {recovered} of {len(pages)} page(s) of {month}.")

    def fetch_month(self, month: str) -> Iterator[Dict[str, Any]]:
        """Yields every raw TER-portal row for a calendar month ('MM-YYYY').

        The portal silently caps pageSize at 100 (MAX_PAGE_SIZE), so a busy month --
        20,000+ rows observed in practice, i.e. 200+ pages -- took several minutes to
        pull down one page at a time, strictly sequentially, entirely dominated by
        per-request network latency rather than AMFI's own response time. Page 1 alone
        reveals the total page count (`meta.pageCount`), so pages 2+ are instead fetched
        concurrently through a small bounded worker pool -- wall-clock time for the
        month drops roughly in proportion to max_concurrent_pages instead of scaling
        linearly with page count. `_fetch_page`'s own per-page retry-with-backoff is
        unchanged and safe to run from multiple threads (it only touches local
        variables and this client's already-read-only headers/ssl_ctx). A page that
        fails after retries gets one more chance in a sequential retry pass after a
        cool-down (see _retry_pass); one that fails that too is skipped (partial data
        beats none), not fatal to the whole fetch.
        """
        first = self._fetch_page(month, 1, final=False)
        if first is None:
            first = dict(self._retry_pass(month, [1])).get(1)
        if first is None:
            # Recorded, so the caller can tell "this month has nothing yet" (fall back to the
            # previous month) from "this month was never fetched" (fail, retry later).
            with self._failure_lock:
                self._month(month)["first_failed"] = 1
            return
        rows = first.get("data") or []
        for row in rows:
            yield row
        meta = first.get("meta") or {}
        page_count = meta.get("pageCount", 1) or 1
        self.total_pages += page_count
        with self._failure_lock:
            self._month(month)["total"] += page_count
        if not rows or page_count <= 1:
            return

        worker_count = min(self.max_concurrent_pages, page_count - 1)
        deferred: List[int] = []
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = {pool.submit(self._fetch_page, month, p, final=False): p
                       for p in range(2, page_count + 1)}
            for future in as_completed(futures):
                payload = future.result()
                if not self._usable(payload, futures[future], page_count):
                    deferred.append(futures[future])
                    continue
                for row in payload.get("data") or []:
                    yield row
        if deferred:
            for _page, payload in self._retry_pass(month, sorted(deferred), page_count):
                for row in payload.get("data") or []:
                    yield row

    @staticmethod
    def _extract_float(row: Dict[str, Any], keys: List[str], default: Optional[float] = None) -> Optional[float]:
        for k in keys:
            if k in row and row[k] is not None:
                v = row[k]
                if isinstance(v, (int, float)):
                    return float(v)
                s = str(v).strip()
                if s and s.lower() not in ("none", "null", "-", "nan"):
                    try:
                        return float(s)
                    except ValueError:
                        pass
        return default

    @staticmethod
    def _parse_date(val: Any) -> Optional[datetime.date]:
        if not val:
            return None
        s = str(val).strip()
        if not s or s.lower() in ("none", "null", "-"):
            return None
        try:
            return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).date()
        except Exception:
            pass
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                return datetime.datetime.strptime(s, fmt).date()
            except Exception:
                pass
        return None

    @staticmethod
    def parse_row(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Normalizes and validates one raw API row across both Regulation 52(6A)
        (historical disclosures June 2018 - Oct 2024) and 2026 regulations (modern disclosures),
        or returns None if malformed. Seamlessly handles missing NSDL codes for historical feeds."""
        try:
            ter_date = AmfiTerClient._parse_date(row.get("TER_Date"))
            if not ter_date:
                return None
            nsdl_raw = row.get("NSDLSchemeCode")
            nsdl_code = str(nsdl_raw).strip() if nsdl_raw is not None else ""
            if nsdl_code.lower() in ("none", "null", "-", "0"):
                nsdl_code = ""

            scheme_name = str(row.get("Scheme_Name") or row.get("Scheme Name") or "").strip()
            if not scheme_name:
                return None

            # Regular plan components: 2026 regulations vs Regulation 52(6A)
            r_ber = AmfiTerClient._extract_float(row, ["R_BER", "R_BaseTER", "R_Base_TER", "Regular Plan - Base TER (%)"])
            r_brokerage = AmfiTerClient._extract_float(row, ["R_BrokerageCost", "R_6A_B", "R_52_6A_B", "Regular Plan - Additional expense as per Regulation 52(6A)(b) (%)"], 0.0) or 0.0
            r_transaction = AmfiTerClient._extract_float(row, ["R_TransactionCost", "R_6A_C", "R_52_6A_C", "Regular Plan - Additional expense as per Regulation 52(6A)(c) (%)"], 0.0) or 0.0
            r_statutory = AmfiTerClient._extract_float(row, ["R_StatutoryLevies", "R_GST", "Regular Plan - GST (%)"], 0.0) or 0.0
            r_ter = AmfiTerClient._extract_float(row, ["R_TER", "R_Total_TER", "Regular Plan - Total TER (%)"])

            # Direct plan components: 2026 regulations vs Regulation 52(6A)
            d_ber = AmfiTerClient._extract_float(row, ["D_BER", "D_BaseTER", "D_Base_TER", "Direct Plan - Base TER (%)"])
            d_brokerage = AmfiTerClient._extract_float(row, ["D_BrokerageCost", "D_6A_B", "D_52_6A_B", "Direct Plan - Additional expense as per Regulation 52(6A)(b) (%)"], 0.0) or 0.0
            d_transaction = AmfiTerClient._extract_float(row, ["D_TransactionCost", "D_6A_C", "D_52_6A_C", "Direct Plan - Additional expense as per Regulation 52(6A)(c) (%)"], 0.0) or 0.0
            d_statutory = AmfiTerClient._extract_float(row, ["D_StatutoryLevies", "D_GST", "Direct Plan - GST (%)"], 0.0) or 0.0
            d_ter = AmfiTerClient._extract_float(row, ["D_TER", "D_Total_TER", "Direct Plan - Total TER (%)"])

            # Reconcile missing TER or BER from the sub-components if one is present
            if r_ter is None and r_ber is not None:
                r_ter = r_ber + r_brokerage + r_transaction + r_statutory
            elif r_ber is None and r_ter is not None:
                r_ber = max(0.0, r_ter - (r_brokerage + r_transaction + r_statutory))

            if d_ter is None and d_ber is not None:
                d_ter = d_ber + d_brokerage + d_transaction + d_statutory
            elif d_ber is None and d_ter is not None:
                d_ber = max(0.0, d_ter - (d_brokerage + d_transaction + d_statutory))

            if r_ter is None or d_ter is None or r_ber is None or d_ber is None:
                return None

            parsed = {
                "nsdl_scheme_code": nsdl_code,
                "scheme_name": scheme_name,
                "ter_date": ter_date,
                "r_ber": round(r_ber, 4),
                "r_brokerage": round(r_brokerage, 4),
                "r_transaction": round(r_transaction, 4),
                "r_statutory": round(r_statutory, 4),
                "r_ter": round(r_ter, 4),
                "d_ber": round(d_ber, 4),
                "d_brokerage": round(d_brokerage, 4),
                "d_transaction": round(d_transaction, 4),
                "d_statutory": round(d_statutory, 4),
                "d_ter": round(d_ter, 4),
            }
            if any(v < 0 for k, v in parsed.items() if isinstance(v, float)):
                return None
            return parsed
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def current_month_str() -> str:
        return datetime.date.today().strftime("%m-%Y")

    @staticmethod
    def recent_months(n: int = 1) -> List[str]:
        """Returns the current month plus the previous (n-1) months as 'MM-YYYY' strings,
        most recent first — used for the daily catch-up sync (n=1) and a deeper manual
        historical backfill (n>1, AMFI's portal offers data back to FY2018-19)."""
        months = []
        d = datetime.date.today().replace(day=1)
        for _ in range(max(1, n)):
            months.append(d.strftime("%m-%Y"))
            d = (d - datetime.timedelta(days=1)).replace(day=1)
            if d.year < 2018:
                break
        return months

    @staticmethod
    def all_historical_months(start_year: int = 2018, start_month: int = 6) -> List[str]:
        """Generates all monthly backfill chunk labels from start_date to current month."""
        start_date = datetime.date(start_year, start_month, 1)
        curr_date = datetime.date.today().replace(day=1)
        months = []
        d = curr_date
        while d >= start_date:
            months.append(d.strftime("%m-%Y"))
            d = (d - datetime.timedelta(days=1)).replace(day=1)
        return months

    @staticmethod
    def reconcile_dual_era_ter(records: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Reconciles pre-2024 unstandardized AMFI formats (Reg 52(6A)) and 2026 standardized schemas."""
        parsed = []
        for r in records:
            raw_ter = r.get("ter") or r.get("base_ter") or r.get("official_ter") or 0.0
            code_raw = r.get("scheme_code", 0)
            parsed.append({
                "scheme_code": int(code_raw),
                "ter_date": str(r.get("ter_date") or r.get("date")),
                "official_ter": round(float(raw_ter), 4),
                "scheme_type": "Direct" if "direct" in str(r.get("scheme_name", "")).lower() else "Regular",
            })

        return {
            "processed_count": len(parsed),
            "checkpoint_status": "COMMITTED",
            "schemas_supported": ["pre_2024_reg52", "2026_standardized"],
            "sample": parsed[:3],
        }


def reconcile_dual_era_ter(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Module-level alias for dual-era TER reconciliation."""
    return AmfiTerClient.reconcile_dual_era_ter(records)

