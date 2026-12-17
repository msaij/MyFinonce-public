import datetime
import decimal
import io
import json
import logging
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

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

#: How long one socket wait may take. The portal takes 17-50 s to start answering a page
#: (measured 2026-11-22: page 1 49 s, page 213 50 s, page 426 18 s). At 30 s, every slow
#: page timed out three times and went to the one-at-a-time retry pass, which is why the
#: nightly sync took hours.
PAGE_SOCKET_TIMEOUT_SECONDS = 75.0

# --- The whole-month export ------------------------------------------------------------
#
# The portal's own "Download Excel" button asks the same API for the whole month as one
# .xlsx (excel=true, no paging): 26 s for Nov 2026's 42,506 rows on 2026-11-22, against
# hours for its 426 pages. It is checked before anything in it is used (see
# _parse_export and _verify_export); a month whose export fails any check is fetched page
# by page instead, so the worst an export can do is cost the time it took to download.

#: The whole export must arrive within this, and be no larger than EXPORT_MAX_BYTES (Nov
#: 2026 was 3.1 MB; a month is bounded by ~2,000 schemes x 31 days).
EXPORT_DEADLINE_SECONDS = 240.0
EXPORT_MAX_BYTES = 64 * 1024 * 1024
#: Pause before a failed export download gets its second try.
EXPORT_RETRY_PAUSE_SECONDS = 20.0
#: Scheme-days the export may give conflicting figures for before it is refused as broken
#: (see _settle_repeats): a share of the month's scheme-days, with a floor. 1%, not 0.1%: AMFI's
#: 06-2021 export gives 53 conflicting scheme-days of 42,948 (SBI Retirement Benefit Fund's
#: plans under one name and code), and rejecting it sent the month to ~430 pages carrying the
#: same rows. A misread file is caught by _verify_export long before this.
EXPORT_MAX_CONFLICT_FRACTION = 0.01
EXPORT_CONFLICT_FLOOR = 20

#: The export's columns, in order, as published since the 2026 regulations, and the API
#: field each one is. Matched exactly: a renamed, added or reordered column means the layout
#: changed, and a file read with the wrong layout is the one failure no later check could
#: be relied on to catch, so such a month goes page by page.
EXPORT_COLUMNS: List[Tuple[str, str]] = [
    ("NSDL Scheme Code", "NSDLSchemeCode"),
    ("Scheme Name", "Scheme_Name"),
    ("Scheme Type", "SchemeType_Desc"),
    ("Scheme Category", "SchemeCat_Desc"),
    ("TER Date", "TER_Date"),
    ("Regular Plan - Base Expense Ratio (BER) (%)", "R_BER"),
    ("Regular Plan - Brokerage cost (%)", "R_BrokerageCost"),
    ("Regular Plan - Transaction Cost incurred for the purpose of execution of trade (%)", "R_TransactionCost"),
    ("Regular Plan - Statutory Levies (including GST) (%)", "R_StatutoryLevies"),
    ("Regular Plan - Total TER (%)", "R_TER"),
    ("Direct Plan - Base Expense Ratio (BER) (%)", "D_BER"),
    ("Direct Plan - Brokerage cost (%)", "D_BrokerageCost"),
    ("Direct Plan - Transaction Cost incurred for the purpose of execution of trade (%)", "D_TransactionCost"),
    ("Direct Plan - Statutory Levies (including GST) (%)", "D_StatutoryLevies"),
    ("Direct Plan - Total TER (%)", "D_TER"),
]
#: Months before April 2026 are disclosed under Regulation 52(6A): the same fifteen columns
#: in the same order, the three cost parts named after the regulation's clauses and GST in
#: place of statutory levies -- and the JSON API names them differently too (R_BaseTER,
#: R_6A_B, R_6A_C, R_GST). Seen in the exports for 03-2026 and 06-2019 on 2026-11-22.
EXPORT_COLUMNS_52_6A: List[Tuple[str, str]] = EXPORT_COLUMNS[:5] + [
    (f"{plan} Plan - {part}", f"{p}_{key}")
    for plan, p in (("Regular", "R"), ("Direct", "D"))
    for part, key in (("Base TER (%)", "BaseTER"),
                      ("Additional expense as per Regulation 52(6A)(b) (%)", "6A_B"),
                      ("Additional expense as per Regulation 52(6A)(c) (%)", "6A_C"),
                      ("GST (%)", "GST"),
                      ("Total TER (%)", "TER"))
]
#: Each layout the export is read in; a header matching neither is refused.
EXPORT_LAYOUTS: List[List[Tuple[str, str]]] = [EXPORT_COLUMNS, EXPORT_COLUMNS_52_6A]
_TEXT_FIELDS = ("NSDLSchemeCode", "Scheme_Name", "SchemeType_Desc", "SchemeCat_Desc")
_NUMBER_FIELDS = tuple(api for _, api in EXPORT_COLUMNS[5:])
#: The ten figures by position, each under every name a layout gives it, so a row compares
#: equal to its twin whichever layout either side arrived in.
_NUMBER_SLOTS = tuple(zip(_NUMBER_FIELDS, (api for _, api in EXPORT_COLUMNS_52_6A[5:])))
_XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
#: Day 0 of Excel's 1900 date system (the 1904 system is refused, see _parse_export).
_EXCEL_EPOCH = datetime.date(1899, 12, 30)


class ExportRejected(Exception):
    """The month's export failed a check; the month is fetched page by page instead."""


def canonical_row(raw: Dict[str, Any]) -> Tuple[Any, ...]:
    """One portal row reduced to what it says, so a row from the JSON pages and the same row
    from the export compare equal: the pages send "1.7800" where the export has 1.78, and a
    date with a time and zone where the export has a day number. None for a row that cannot
    be read this way."""
    try:
        when = str(raw.get("TER_Date") or "")[:10]
        datetime.date.fromisoformat(when)
        texts = tuple("" if raw.get(f) is None else str(raw.get(f)) for f in _TEXT_FIELDS)
        numbers = []
        for aliases in _NUMBER_SLOTS:
            value = next((raw.get(a) for a in aliases if raw.get(a) not in (None, "")), None)
            numbers.append(None if value is None else
                           decimal.Decimal(str(value)).quantize(decimal.Decimal("0.000001")))
        return texts + (when,) + tuple(numbers)
    except (ValueError, decimal.InvalidOperation, TypeError):
        return None

#: Pages in a row the parallel first pass may lose before it stops sending new ones; the
#: rest go to the one-at-a-time retry pass. A portal failing everything sent in parallel
#: used to cost three attempts at every page of a ~390-page month before that pass began.
#: (On the evening of 2026-11-20 a slow portal, ~18 s a page, timed out 147 of them three
#: times each over an hour.) Scattered refusals (14 of 124 pages on 2026-11-08, 44 of ~390
#: that morning) almost never lose this many in a row.
FIRST_PASS_TRIP_FAILURES = 8

#: Pages in a row the one-at-a-time retry pass may lose before it gives up on the rest of
#: the month. A portal refusing every request for that long is down or blocking us, and
#: walking ~390 pages at up to ~1.5 min a failed page would hold the sync for hours.
RETRY_PASS_GIVE_UP_AFTER = 5


def _month_label(month: str) -> str:
    """'11-2026' -> 'Nov 2026', for progress text."""
    try:
        return datetime.datetime.strptime(month, "%m-%Y").strftime("%b %Y")
    except ValueError:
        return month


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
        progress: Optional[Callable[[str], None]] = None,
        use_export: bool = True,
    ):
        #: Try the whole-month export before paging (see fetch_month).
        self.use_export = use_export
        #: How each month was fetched: "export" or "pages".
        self.month_source: Dict[str, str] = {}
        #: Why a month's export was not used, when it was tried and failed a check.
        self.export_rejections: Dict[str, str] = {}
        #: What settling a used export's repeated rows took (see _settle_repeats).
        self.export_notes: Dict[str, str] = {}
        self.headers = {"User-Agent": user_agent, "Accept": "application/json"}
        #: Told how far a month has got ("Nov 2026: 52 of 148 pages fetched") after every
        #: page, so the job tracker can tell a slow fetch from a stuck one.
        self._progress = progress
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
        #: Page 1's `meta` per month, as the portal sent it. Recorded beside each month's
        #: contents to learn whether page 1 alone can tell a changed month from an unchanged
        #: one; see amfi_sync._record_ter_probe.
        self.first_page_meta: Dict[str, Dict[str, Any]] = {}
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
                with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=PAGE_SOCKET_TIMEOUT_SECONDS) as resp:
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

    def _give_up_on(self, month: str, pages: List[int], why: str) -> None:
        """Records pages never tried as failed, with one warning for all of them."""
        with self._failure_lock:
            self.failed_pages.extend(pages)
            self._month(month)["failed"] += len(pages)
        logger.warning(f"Giving up on {len(pages)} more TER page(s) for {month} without trying them: {why}")

    def _report(self, text: str) -> None:
        if self._progress is None:
            return
        try:
            self._progress(text)
        except Exception:  # noqa: BLE001 -- a progress display must never break a fetch
            logger.debug("TER progress callback failed", exc_info=True)

    @staticmethod
    def _usable(payload: Optional[Dict[str, Any]], page: int, page_count: Optional[int]) -> bool:
        """A page the portal answered with no rows, though its own page count says more
        follow, is a refusal in disguise. Counted as fetched, it would make the month look
        complete, and a complete month replaces what is stored for its days."""
        if payload is None:
            return False
        return page_count is None or page >= page_count or bool(payload.get("data"))

    @classmethod
    def _first_page_usable(cls, payload: Dict[str, Any]) -> bool:
        """The same rule for page 1, whose page count arrives with it. An empty page 1 that
        reports more pages used to end the month there and leave it marked clean: the sync
        then took the current month as having no disclosures and fell back to last month's,
        with nothing said. A month that really has nothing yet reports one page or none."""
        meta = payload.get("meta") or {}
        page_count = meta.get("pageCount", 1) if isinstance(meta, dict) else 1
        return cls._usable(payload, 1, page_count or 1)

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
                            "text": f"{month} is missing {m['failed']} of {m['total']} pages "
                                    f"(the portal refused them or timed out)"})
        return out

    def month_is_clean(self, month: str) -> bool:
        m = self.month_pages.get(month)
        return bool(m) and not m["first_failed"] and not m["failed"]

    def _retry_pass(self, month: str, pages: List[int], page_count: Optional[int] = None) -> Iterator[Any]:
        """Second chance for pages the first pass could not get: after a cool-down, one at
        a time, so the portal sees no burst. Yields (page, payload) for each recovered page;
        a page that fails again is recorded as failed for good, and once
        RETRY_PASS_GIVE_UP_AFTER fail in a row the rest are recorded failed without a try."""
        label = _month_label(month)
        logger.info(f"AMFI TER portal: retrying {len(pages)} page(s) of {month} one at a time "
                    f"after a {self.retry_cooldown_seconds:g}s cool-down.")
        self._report(f"{label}: waiting {self.retry_cooldown_seconds:g} s, then retrying "
                     f"{len(pages)} page(s) one at a time")
        time.sleep(self.retry_cooldown_seconds)
        recovered = 0
        failed_in_a_row = 0
        for i, page in enumerate(pages):
            if failed_in_a_row >= RETRY_PASS_GIVE_UP_AFTER:
                self._give_up_on(month, pages[i:], f"the {failed_in_a_row} before them failed in a row, "
                                                   f"so the portal is refusing for now.")
                break
            self._report(f"{label}: retrying page {i + 1} of {len(pages)} one at a time")
            payload = self._fetch_page(month, page, final=True)
            if payload is not None and not self._usable(payload, page, page_count):
                self._record_failure(month, page, "after the retry pass: it came back with no rows")
                payload = None
            if payload is None:
                failed_in_a_row += 1
                continue
            failed_in_a_row = 0
            recovered += 1
            yield page, payload
        logger.info(f"AMFI TER portal: retry pass recovered {recovered} of {len(pages)} page(s) of {month}.")

    def _download_export(self, month: str) -> bytes:
        params = {"MF_ID": "All", "Month": month, "strCat": "-1", "strType": "-1", "excel": "true"}
        url = f"{TER_API_URL}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={**self.headers, "Accept": "*/*"})
        with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=PAGE_SOCKET_TIMEOUT_SECONDS) as resp:
            if resp.status != 200:
                raise ExportRejected(f"the export answered HTTP {resp.status}")
            declared = resp.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > EXPORT_MAX_BYTES:
                raise ExportRejected(f"the export is {int(declared):,} bytes, over the {EXPORT_MAX_BYTES:,} limit")
            body, _framed = read_body(resp, EXPORT_DEADLINE_SECONDS, f"TER export of {month}")
        if len(body) > EXPORT_MAX_BYTES:
            raise ExportRejected(f"the export is {len(body):,} bytes, over the {EXPORT_MAX_BYTES:,} limit")
        return body

    @staticmethod
    def _parse_export(body: bytes, month: str, today: Optional[datetime.date] = None) -> List[Dict[str, Any]]:
        """The export's rows, in the shape the JSON pages give them, or ExportRejected.

        Every check here is about reading the file correctly; whether its contents are the
        whole month is _verify_export's job. The file is refused, not repaired, at the first
        thing it does not do exactly as expected."""
        try:
            book = zipfile.ZipFile(io.BytesIO(body))
            bad = book.testzip()
        except (zipfile.BadZipFile, ValueError, OSError) as e:
            raise ExportRejected(f"the export is not a readable spreadsheet ({e})")
        if bad is not None:
            raise ExportRejected(f"the export is damaged ({bad} fails its checksum)")
        names = set(book.namelist())
        sheets = sorted(n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        if sheets != ["xl/worksheets/sheet1.xml"]:
            raise ExportRejected(f"the export has {len(sheets)} sheets, not one")
        workbook = book.read("xl/workbook.xml") if "xl/workbook.xml" in names else b""
        # The 1904 date system numbers days from 1904-01-01: read as 1900-based, every date
        # would land four years and a day off.
        if re.search(rb'date1904="(1|true)"', workbook):
            raise ExportRejected("the export uses the 1904 date system")
        shared: List[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(book.read("xl/sharedStrings.xml")).iter(_XLSX_NS + "si"):
                shared.append("".join(t.text or "" for t in si.iter(_XLSX_NS + "t")))

        def column(ref: str) -> int:
            letters = re.match(r"([A-Z]+)\d+$", ref or "")
            if not letters:
                raise ExportRejected(f"the export has a cell without a reference ({ref!r})")
            n = 0
            for ch in letters.group(1):
                n = n * 26 + (ord(ch) - 64)
            return n - 1

        def value(cell: Any) -> Optional[str]:
            kind = cell.get("t") or "n"
            v = cell.find(_XLSX_NS + "v")
            if kind == "s":
                return shared[int(v.text)] if v is not None and v.text is not None else None
            if kind == "inlineStr":
                return "".join(t.text or "" for t in cell.iter(_XLSX_NS + "t"))
            if kind in ("n", "str"):
                return v.text if v is not None else None
            raise ExportRejected(f"the export has a cell of type {kind!r} at {cell.get('r')}")

        width = len(EXPORT_COLUMNS)
        rows: List[List[Optional[str]]] = []
        try:
            for row in ET.fromstring(book.read("xl/worksheets/sheet1.xml")).iter(_XLSX_NS + "row"):
                cells: Dict[int, Optional[str]] = {}
                for cell in row.iter(_XLSX_NS + "c"):
                    # Placed by its reference, never by position: a spreadsheet leaves empty
                    # cells out, and counting would slide every later value one column left.
                    i = column(cell.get("r"))
                    if i >= width:
                        if value(cell) not in (None, ""):
                            raise ExportRejected(f"the export has a value beyond column {width} at {cell.get('r')}")
                        continue
                    cells[i] = value(cell)
                rows.append([cells.get(i) for i in range(width)])
        except (ET.ParseError, IndexError, ValueError) as e:
            raise ExportRejected(f"the export's sheet cannot be read ({e})")

        layout = next((cols for cols in EXPORT_LAYOUTS if rows and rows[0] == [h for h, _ in cols]), None)
        if layout is None:
            raise ExportRejected(f"the export's columns are not the expected ones: {rows[0] if rows else 'none'}")
        number_fields = [api for _, api in layout[5:]]

        first_day = datetime.datetime.strptime(month, "%m-%Y").date()
        next_month = (first_day + datetime.timedelta(days=32)).replace(day=1)
        today = today or datetime.date.today()
        out: List[Dict[str, Any]] = []
        notes_started = False
        for n, cells in enumerate(rows[1:], start=2):
            serial = cells[4]
            is_data = serial is not None and re.fullmatch(r"\d+(\.0+)?", serial) is not None
            if not is_data:
                # The disclaimer and reference-period notes under the table: text in the
                # first column and nothing else. Anything else there is not understood.
                if any(c not in (None, "") for c in cells[1:]):
                    raise ExportRejected(f"the export's row {n} is neither a disclosure nor a note")
                notes_started = True
                continue
            if notes_started:
                raise ExportRejected(f"the export has a disclosure (row {n}) below its notes")
            day = _EXCEL_EPOCH + datetime.timedelta(days=int(float(serial)))
            if not (first_day <= day < next_month) or day > today:
                raise ExportRejected(f"the export's row {n} is dated {day}, outside {month} or after today")
            record: Dict[str, Any] = {}
            for (_header, api), raw in zip(layout, cells):
                record[api] = raw
            if not record["Scheme_Name"]:
                raise ExportRejected(f"the export's row {n} has no scheme name")
            for f in number_fields:
                if record[f] in (None, ""):
                    record[f] = None
                    continue
                try:
                    if not decimal.Decimal(record[f]).is_finite():
                        raise decimal.InvalidOperation
                except decimal.InvalidOperation:
                    raise ExportRejected(f"the export's row {n} has a non-number {record[f]!r} for {f}")
            record["TER_Date"] = f"{day.isoformat()}T00:00:00.000Z"
            record["Month"] = month
            out.append(record)
        # Repeated scheme-days are kept here, as AMFI sent them: the row count is checked
        # against the API's, which counts them too. _settle_repeats deals with them after.
        return out

    @staticmethod
    def _settle_repeats(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """The rows with each scheme-day once, and a note on what that took.

        AMFI's own data repeats a few scheme-days (May 2026 lists HDFC Arbitrage Fund twice on
        1 May). This used to refuse the whole export, sending a ~640-page month to the page
        by page fetch -- which carries the same repeats. Rows that agree in every field are
        one disclosure listed twice, and are kept once. Rows that disagree leave no way to
        tell which figure AMFI meant, so that scheme-day is left out and whatever is stored
        for it stays. More than a handful of disagreements is a broken file, and refused."""
        groups: Dict[Tuple[Any, Any, Any], List[Dict[str, Any]]] = {}
        for r in rows:
            groups.setdefault((r["NSDLSchemeCode"], r["Scheme_Name"], r["TER_Date"]), []).append(r)
        out: List[Dict[str, Any]] = []
        copies = 0
        conflicting: List[Tuple[Any, Any, Any]] = []
        for key, group in groups.items():
            if len(group) == 1:
                out.append(group[0])
            elif len({canonical_row(r) for r in group}) == 1:
                out.append(group[0])
                copies += len(group) - 1
            else:
                conflicting.append(key)
        limit = max(EXPORT_CONFLICT_FLOOR, EXPORT_MAX_CONFLICT_FRACTION * len(groups))
        if len(conflicting) > limit:
            raise ExportRejected(f"the export gives conflicting figures for {len(conflicting):,} scheme-days "
                                 f"(limit {int(limit):,}), e.g. {conflicting[0][1]} on {conflicting[0][2][:10]}")
        parts = []
        if copies:
            parts.append(f"{copies} repeated row(s) kept once")
        if conflicting:
            parts.append(f"{len(conflicting)} scheme-day(s) with conflicting figures left out "
                         f"(e.g. {conflicting[0][1]} on {conflicting[0][2][:10]}), keeping what is stored")
        return out, "; ".join(parts) or None

    @staticmethod
    def _verify_export(rows: List[Dict[str, Any]], first: Dict[str, Any]) -> None:
        """Checks the export against page 1 of the JSON API, fetched separately: the same number
        of rows the API says the month holds, and every row of page 1 present in the export
        with every field equal. The count catches a short file; the rows catch a misread one
        (a column read as its neighbour, dates a day out), which a count cannot."""
        meta = first.get("meta") or {}
        total = meta.get("total") if isinstance(meta, dict) else None
        if not isinstance(total, int) or total <= 0:
            raise ExportRejected(f"page 1 gives no row count to check the export against ({total!r})")
        if len(rows) != total:
            raise ExportRejected(f"the export has {len(rows):,} rows, the API says {total:,}")
        sample = first.get("data") or []
        if not sample:
            raise ExportRejected("page 1 has no rows to check the export against")
        exported = Counter(canonical_row(r) for r in rows)
        wanted = Counter(canonical_row(r) for r in sample)
        if None in wanted:
            raise ExportRejected("a page 1 row cannot be compared field by field")
        missing = wanted - exported
        if missing:
            example = next(iter(missing))
            raise ExportRejected(f"{sum(missing.values())} of page 1's {len(sample)} rows are not in the "
                                 f"export as the API gives them, e.g. {example[1]} on {example[4]}")

    def _fetch_export(self, month: str, first: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        """The month's verified export, or None (with the reason in export_rejections)."""
        label = _month_label(month)
        self._report(f"{label}: downloading the whole month")
        started = time.monotonic()
        try:
            try:
                body = self._download_export(month)
            except ExportRejected:
                raise
            except Exception as e:  # noqa: BLE001 -- a dropped connection, not a bad file
                # One more try before the ~500-page fallback: on 2026-11-22 a PC going to sleep
                # cut 08-2019's export off mid-transfer, and the month went page by page.
                logger.info(f"AMFI TER portal: {month} export download failed ({e}); trying once more "
                            f"in {EXPORT_RETRY_PAUSE_SECONDS:g}s.")
                time.sleep(EXPORT_RETRY_PAUSE_SECONDS)
                body = self._download_export(month)
            rows = self._parse_export(body, month)
            self._verify_export(rows, first)
            rows, note = self._settle_repeats(rows)
        except Exception as e:  # noqa: BLE001 -- any failure means the pages, never a partial export
            reason = str(e) if isinstance(e, ExportRejected) else f"the export could not be downloaded ({e})"
            self.export_rejections[month] = reason
            logger.warning(f"AMFI TER portal: not using the export for {month}: {reason}. Fetching it page by page.")
            return None
        if note:
            self.export_notes[month] = note
        logger.info(f"AMFI TER portal: {month} export verified, {len(rows):,} rows in "
                    f"{time.monotonic() - started:.1f}s (row count and page 1 match the API)"
                    + (f"; {note}." if note else "."))
        return rows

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

        Pages go out a few at a time (never more than worker_count in flight), so that once
        FIRST_PASS_TRIP_FAILURES fail in a row the pass can stop sending new ones: a portal
        failing everything sent in parallel gets the rest one at a time instead of three
        doomed attempts at each.
        """
        label = _month_label(month)
        self._report(f"{label}: fetching page 1")
        first = self._fetch_page(month, 1, final=False)
        if first is not None and not self._first_page_usable(first):
            logger.info(f"AMFI TER portal: page 1 of {month} came back empty although it reports "
                        f"{(first.get('meta') or {}).get('pageCount')} pages; retrying it.")
            first = None
        if first is None:
            first = dict(self._retry_pass(month, [1])).get(1)
            if first is not None and not self._first_page_usable(first):
                first = None
        if first is None:
            # Recorded, so the caller can tell "this month has nothing yet" (fall back to the
            # previous month) from "this month was never fetched" (fail, retry later).
            with self._failure_lock:
                self._month(month)["first_failed"] = 1
            return
        rows = first.get("data") or []
        meta = first.get("meta") or {}
        self.first_page_meta[month] = dict(meta) if isinstance(meta, dict) else {}
        logger.info(f"AMFI TER portal: {month} page 1 metadata: {json.dumps(meta, default=str)[:300]}")
        page_count = meta.get("pageCount", 1) or 1
        self.total_pages += page_count
        with self._failure_lock:
            self._month(month)["total"] += page_count
        self.month_source[month] = "pages"
        if rows and page_count > 1 and self.use_export:
            # Page 1 is what the export is checked against, so it is fetched either way.
            exported = self._fetch_export(month, first)
            if exported is not None:
                self.month_source[month] = "export"
                self._report(f"{label}: {len(exported):,} rows downloaded and verified")
                yield from exported
                return
        for row in rows:
            yield row
        if not rows or page_count <= 1:
            return
        fetched = 1
        self._report(f"{label}: 1 of {page_count} pages fetched")

        worker_count = min(self.max_concurrent_pages, page_count - 1)
        deferred: List[int] = []
        unsent = iter(range(2, page_count + 1))
        in_flight: Dict[Future, int] = {}
        failed_in_a_row = 0
        tripped = False
        with ThreadPoolExecutor(max_workers=worker_count) as pool:

            def send_next() -> None:
                page = next(unsent, None)
                if page is not None:
                    in_flight[pool.submit(self._fetch_page, month, page, final=False)] = page

            for _ in range(worker_count):
                send_next()
            while in_flight:
                done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                for future in done:
                    page = in_flight.pop(future)
                    payload = future.result()
                    if self._usable(payload, page, page_count):
                        failed_in_a_row = 0
                        fetched += 1
                        for row in payload.get("data") or []:
                            yield row
                    else:
                        deferred.append(page)
                        failed_in_a_row += 1
                        if not tripped and failed_in_a_row >= FIRST_PASS_TRIP_FAILURES:
                            tripped = True
                            logger.info(f"AMFI TER portal: {failed_in_a_row} pages of {month} failed in a row; "
                                        f"sending no more at once, the rest go one at a time.")
                    if not tripped:
                        send_next()
                    self._report(f"{label}: {fetched} of {page_count} pages fetched"
                                 + (f", {len(deferred)} to retry" if deferred else ""))
        deferred.extend(unsent)  # never sent, once the pass stopped early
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
