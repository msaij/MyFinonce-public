import datetime
import logging
import re
import ssl
import time
from typing import Any, Dict, Generator, List, Optional, Tuple
import urllib.request

from app import plan_variant

logger = logging.getLogger("amfi_client")



#: Whole-download deadlines. urlopen's `timeout` bounds each socket read, not the download:
#: a body that trickles in a few bytes inside every timeout never ends, and the job waiting
#: on it shows "running" for good while every other sync is refused. Several times what a
#: healthy download takes (the daily file and a day's history report are each ~1-1.5 MB and
#: arrive in a few seconds), so they only ever end a hang; a NAV-history run retries the day.
DAILY_DOWNLOAD_DEADLINE_SECONDS = 180.0
HISTORY_DOWNLOAD_DEADLINE_SECONDS = 120.0
#: How long a day's history report may take to start answering. 180 s while 89-day reports
#: were asked for (built server-side first; one took over 60 s on 2026-11-22); a day's
#: report starts in about a second, so a request still silent after this is better retried.
HISTORY_FIRST_BYTE_SECONDS = 60.0
#: The pause before a failed day's next try grows from this (app/sync/nav_history.py).
HISTORY_RETRY_PAUSE_SECONDS = 30.0

#: What AMFI's history page says for a range with nothing to report -- interval funds in
#: 2006, say. A small page carrying this sentence, unlike the bare search form (~14.5 KB) it
#: serves when it refuses a report. Seen 2026-11-22.
NO_DATA_MARKER = "no data found on the basis of selected parameters"
#: A valid report with no rows, returned for such a range: every caller then treats it as
#: done with nothing to store, where before it was retried and split as if refused.
EMPTY_HISTORY_REPORT = "Scheme Code;NAV Name;Plan;Option;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Date\n"


class TruncatedDownload(Exception):
    """A response body that ended before the server said it would."""


def read_body(resp: Any, deadline_seconds: float, what: str) -> Tuple[bytes, bool]:
    """Reads a whole response body within `deadline_seconds`. Returns (body, framed):
    `framed` is True when the body's completeness was checked against the response's own
    framing (Content-Length, or chunked encoding, which http.client itself verifies).

    read1(), not read(): one read() blocks until its whole size arrives, so a trickle could
    sit inside it past any deadline. read1() returns whatever one socket read brings, so the
    deadline is checked between pieces. It also means the short-body check http.client makes
    inside read() no longer happens -- read1() just returns b"" when the connection closes
    early -- so the length is compared here."""
    deadline = time.monotonic() + deadline_seconds
    pieces: List[bytes] = []
    size = 0
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError(f"{what}: still downloading after {deadline_seconds:g}s ({size:,} bytes so far)")
        piece = resp.read1(1 << 16)
        if not piece:
            break
        pieces.append(piece)
        size += len(piece)
    body = b"".join(pieces)
    headers = getattr(resp, "headers", None)
    chunked = "chunked" in str((headers.get("Transfer-Encoding") if headers is not None else "") or "").lower()
    expected = headers.get("Content-Length") if headers is not None else None
    if chunked:
        return body, True
    try:
        expected_size = int(expected) if expected is not None else None
    except ValueError:
        expected_size = None
    if expected_size is None:
        return body, False
    if size != expected_size:
        raise TruncatedDownload(f"{what}: received {size:,} of {expected_size:,} bytes")
    return body, True


def nav_report_is_whole(text: str) -> bool:
    """Whether a NAV report that came without Content-Length ends on a complete line.

    Such a body ends when the connection closes, so one cut off mid-transfer looks like a
    shorter file: it parses, its rows merge, and a backfill chunk is checkpointed done with
    the rest of its range missing for good. A cut almost always lands mid-row, leaving a last
    row with fewer fields than the header. Field count, not the date: AMFI does publish rows
    with an empty date (";11.3022;"), and those still carry every field."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return True
    header = next((line for line in lines if "scheme code" in line.lower()), None)
    last = lines[-1]
    if header is not None and ";" in last:
        return last.count(";") == header.count(";")
    return text.endswith("\n")


def classify_history_body(text: str, framed: bool, what: str) -> Optional[str]:
    """What AMFI's history page sent, in this order, so each check applies to what it is for:

    1. A NAV report (its "Scheme Code" header): kept, unless it arrived without framing and
       ends mid-row (cut off) -- the row check is for reports only.
    2. AMFI's "No data found" page: EMPTY_HISTORY_REPORT, a range with nothing to report.
    3. Anything else (the bare search form it serves when it refuses, an error page): None.

    Until 2026-11-23 the cut-off check ran first, on every body: an HTML page with no Content-
    Length and no closing newline read as a cut-off report, so a "No data found" answer could
    be dismissed as a broken download before it was ever recognised."""
    if "scheme code" in text[:4000].lower():
        if not framed and not nav_report_is_whole(text):
            logger.error(f"{what}: the body ends mid-row ({len(text):,} chars), so it was cut off")
            return None
        return text
    if NO_DATA_MARKER in text.lower():
        logger.info(f"{what}: AMFI has no data for this range.")
        return EMPTY_HISTORY_REPORT
    logger.warning(f"{what} is not a NAV report ({len(text):,} chars) -- the portal is likely serving its form page.")
    return None


def _read_nav_text(resp: Any, deadline_seconds: float, what: str) -> str:
    """A NAV report's text, read within the deadline and refused if it arrived incomplete."""
    body, framed = read_body(resp, deadline_seconds, what)
    text = body.decode("utf-8", errors="ignore")
    if not framed and not nav_report_is_whole(text):
        raise TruncatedDownload(f"{what}: the body ends mid-row ({len(body):,} bytes), so it was cut off")
    return text


class AmfiClient:
    """Official AMFI portal download client and robust header-aware text parser."""

    NAV_DOWNLOAD_PAGE = "https://www.amfiindia.com/net-asset-value/nav-download"
    NAV_HISTORY_URL = "https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx"
    NAV_DAILY_URL = "https://portal.amfiindia.com/spages/NAVAll.txt"

    def __init__(self, user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"):
        from app.core.config import amfi_ssl_context
        self.headers = {"User-Agent": user_agent}
        self.ssl_ctx = amfi_ssl_context()

    def download_history_day(self, day: datetime.date,
                             deadline_seconds: float = HISTORY_DOWNLOAD_DEADLINE_SECONDS) -> Optional[str]:
        """AMFI's NAV-history report for one day, every scheme type at once: the text report,
        EMPTY_HISTORY_REPORT when AMFI says it has no data for the day, or None when the
        request fails, arrives cut off, or is not a report at all (the portal's form page).

        The only history request made, by the backfill, the catch-up and the 30-day re-check
        alike. Leaving out `tp` asks for every scheme type; checked on 2026-11-23 to be exactly
        the three types' reports (open-ended, close-ended, interval) together on ten days from
        2006 to 2026, every row, NAV and scheme field. Longer ranges were refused more and more
        often (the form page, with HTTP 200), which per-type windows of 10-15 days only held
        off; any other `tp` (0, 4) gets "No data found", indistinguishable from a day with none."""
        day_str = day.strftime("%d-%b-%Y")
        url = f"{self.NAV_HISTORY_URL}?frmdt={day_str}&todt={day_str}"
        what = f"NAV history for {day_str}"
        logger.info(f"Requesting AMFI NAV history: {url}")
        req = urllib.request.Request(url, headers=self.headers)
        try:
            with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=HISTORY_FIRST_BYTE_SECONDS) as resp:
                if resp.status != 200:
                    logger.warning(f"HTTP {resp.status} for {what}")
                    return None
                raw, framed = read_body(resp, deadline_seconds, what)
        except Exception as e:
            logger.error(f"Error downloading {what}: {e}")
            return None
        return classify_history_body(raw.decode("utf-8", errors="ignore"), framed, what)

    def download_daily_report(self) -> Optional[str]:
        """Downloads the single bulk daily closing NAV file for all funds across India."""
        logger.info(f"Downloading daily NAV master feed from {self.NAV_DAILY_URL}...")
        req = urllib.request.Request(self.NAV_DAILY_URL, headers=self.headers)
        try:
            with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=30) as resp:
                if resp.status == 200:
                    return _read_nav_text(resp, DAILY_DOWNLOAD_DEADLINE_SECONDS, "NAVAll.txt")
                else:
                    logger.warning(f"HTTP {resp.status} downloading NAVAll.txt")
                    return None
        except Exception as e:
            logger.error(f"Error downloading NAVAll.txt: {e}")
            return None

    @staticmethod
    def parse_date(date_str: str) -> Optional[datetime.date]:
        """Parses dates in DD-Mon-YYYY (05-Jun-2026) or DD-MM-YYYY (05-06-2026)."""
        date_str = date_str.strip()
        if not date_str:
            return None
        for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
            try:
                return datetime.datetime.strptime(date_str, fmt).date()
            except ValueError:
                continue
        return None

    def parse_amfi_nav_lines(self, raw_text: str, default_amc: str = "") -> Generator[Tuple[Dict, Dict], None, None]:
        """
        Parses AMFI text reports line-by-line using dynamic header detection.
        Works seamlessly for both historical reports and daily NAVAll.txt.
        """
        current_category = ""
        current_amc = default_amc

        # Default fallback column index mapping
        # "isin" is a LIST of indices, not one index: AMFI's header carries two ISIN
        # columns -- "ISIN Div Payout/ISIN Growth" and "ISIN Div Reinvestment" -- and
        # which one a given row populates depends on that row's option type. A
        # Growth/IDCW-Payout row fills the first and leaves the second blank or "-";
        # an IDCW-Reinvestment row does the opposite. Recording only the first column
        # (as this did until 2026-09-12) silently dropped the ISIN of every single
        # reinvestment-option scheme in the file.
        col_map = {
            "code": 0,
            "name": 1,
            "plan": 2,
            "option": 3,
            "isin": [4, 5],
            "isin_reinvest": 5,
            "nav": 6,
            "date": 7
        }

        # Diagnostic logging added 2026-09-12 after a historical-backfill chunk hung for 60+
        # minutes with zero log output: this is the only genuinely large, pure-Python O(n)
        # loop in the whole backfill path, and it previously logged nothing between "download
        # requested" and "chunk ingested" -- a truly stuck chunk and a chunk just slowly
        # working through an unusually large response were indistinguishable from the log
        # alone. The size line below shows immediately whether a report is abnormally large;
        # the periodic line shows whether the loop is still actually advancing.
        total_lines = raw_text.count("\n") + 1
        logger.info(f"parse_amfi_nav_lines: {len(raw_text):,} chars, ~{total_lines:,} lines to process.")
        line_count = 0
        # Whether a header line has been seen yet. Rows before any header are read through
        # the fallback indices above, which say where a column *usually* is -- not that this
        # file carries it -- so they can never count as AMFI having reported the column.
        header_seen = False
        # Rows of schemes not yet launched, skipped below; counted so the log says so.
        placeholder_rows = 0

        for line in raw_text.splitlines():
            line_count += 1
            if line_count % 200_000 == 0:
                logger.info(f"parse_amfi_nav_lines: still working -- {line_count:,}/{total_lines:,} lines processed so far.")
            line = line.strip()
            if not line:
                continue

            # Check if line is a category header
            # E.g. "Open Ended Schemes ( Equity Scheme - Large Cap Fund )"
            if "schemes (" in line.lower() or "schemes(" in line.lower():
                cat_match = re.search(r"\((.*?)\)", line)
                raw_cat = cat_match.group(1).strip() if cat_match else line.strip()
                # Normalize category names to prevent duplicates
                if raw_cat.startswith("Equity Schemes - "):
                    raw_cat = "Equity Scheme - " + raw_cat[len("Equity Schemes - "):]
                elif raw_cat.startswith("Hybrid Schemes - "):
                    raw_cat = "Hybrid Scheme - " + raw_cat[len("Hybrid Schemes - "):]
                elif raw_cat.startswith("Solution Oriented Schemes ** - "):
                    raw_cat = "Solution Oriented Scheme - " + raw_cat[len("Solution Oriented Schemes ** - "):]
                if raw_cat in ("Equity Scheme - ELSS- Tax Saver Fund", "ELSS"):
                    raw_cat = "Equity Scheme - ELSS"
                elif raw_cat in ("Equity Scheme - Sectoral Fund", "Equity Scheme - Thematic Fund"):
                    raw_cat = "Equity Scheme - Sectoral/ Thematic"
                elif raw_cat == "Hybrid Scheme - Balanced Advantage Fund/ Dynamic Asset Allocation":
                    raw_cat = "Hybrid Scheme - Dynamic Asset Allocation or Balanced Advantage"
                elif raw_cat == "Hybrid Scheme - Equity Savings Fund":
                    raw_cat = "Hybrid Scheme - Equity Savings"
                elif raw_cat == "Hybrid Scheme - Multi Asset Allocation Fund":
                    raw_cat = "Hybrid Scheme - Multi Asset Allocation"
                elif "children" in raw_cat.lower() and "fund" in raw_cat.lower():
                    raw_cat = "Solution Oriented Scheme - Children's Fund"
                elif raw_cat in ("Exchange Traded Funds (ETFs", "Other Scheme - Other  ETFs"):
                    raw_cat = "Other Scheme - Other ETFs"
                elif raw_cat == "Fund of Funds Scheme (Domestic":
                    raw_cat = "Other Scheme - FoF Domestic"
                elif raw_cat == "Overseas Fund of Funds - Fund of Funds investing overseas":
                    raw_cat = "Other Scheme - FoF Overseas"
                elif raw_cat in ("Index Funds - Equity Funds", "Index Funds - Debt Funds", "Index Funds - Hybrid Fund"):
                    raw_cat = "Other Scheme - Index Funds"
                current_category = raw_cat
                continue

            # Check if line is an AMC name
            if ";" not in line:
                if "mutual fund" in line.lower() or "fund" in line.lower():
                    current_amc = line.strip()
                continue

            # Header detection line
            if "scheme code" in line.lower():
                parts_lower = [p.strip().lower() for p in line.split(";")]
                new_map = {}
                for i, col in enumerate(parts_lower):
                    if "scheme code" in col:
                        new_map["code"] = i
                    elif "scheme name" in col or "nav name" in col:
                        new_map["name"] = i
                    elif col == "plan":
                        new_map["plan"] = i
                    elif col == "option":
                        new_map["option"] = i
                    elif "isin" in col:
                        new_map.setdefault("isin", []).append(i)
                        # Which of the two ISIN columns this is matters, not just that it
                        # holds an ISIN: only a scheme with a dividend option is issued a
                        # reinvestment ISIN, so that column identifies IDCW schemes whose
                        # Option field AMFI filled in wrongly or left blank.
                        if "reinvest" in col:
                            new_map["isin_reinvest"] = i
                    elif "net asset value" in col:
                        new_map["nav"] = i
                    elif "date" in col:
                        new_map["date"] = i
                col_map.update(new_map)
                # A header that does not declare Plan, Option or the reinvestment ISIN must
                # not inherit the fallback index for it: that index then points at whatever
                # column this layout puts there (a scheme name, a NAV), which would be
                # recorded as something AMFI "stated". It matters most for the reinvestment
                # column, whose placeholder now CLEARS the stored ISIN -- a column that is not
                # in the file has to read as "not reported", never as "reported blank".
                for optional_col in ("plan", "option", "isin_reinvest"):
                    if optional_col not in new_map:
                        col_map.pop(optional_col, None)
                header_seen = True
                continue

            # Data row
            parts = [p.strip() for p in line.split(";")]
            if not parts or not parts[0].isdigit():
                continue

            try:
                code_idx = col_map.get("code", 0)
                name_idx = col_map.get("name", 1)
                plan_idx = col_map.get("plan")
                option_idx = col_map.get("option")
                isin_indices = col_map.get("isin") or []
                nav_idx = col_map.get("nav", len(parts) - 2)
                date_idx = col_map.get("date", len(parts) - 1)

                scheme_code = int(parts[code_idx])
                scheme_name = parts[name_idx] if name_idx < len(parts) else ""
                nav_str = parts[nav_idx] if nav_idx < len(parts) else ""
                date_str = parts[date_idx] if date_idx < len(parts) else ""

                plan_raw = parts[plan_idx] if plan_idx is not None and plan_idx < len(parts) else ""
                option_raw = parts[option_idx] if option_idx is not None and option_idx < len(parts) else ""
                # First non-placeholder value across every ISIN column -- see col_map's
                # comment: exactly one of them is populated per row, and which one
                # depends on the row's option type.
                isin = None
                for idx in isin_indices:
                    if idx < len(parts):
                        candidate = parts[idx]
                        if candidate and candidate not in ("-", "None", "null"):
                            isin = candidate
                            break

                reinvest_idx = col_map.get("isin_reinvest")
                reinvest_isin = parts[reinvest_idx] if reinvest_idx is not None and reinvest_idx < len(parts) else ""
                has_reinvest_isin = bool(reinvest_isin) and reinvest_isin not in ("-", "None", "null")
                # Two different kinds of "no reinvestment ISIN", and the merge treats them
                # oppositely: a header that carries the column and a row that leaves it blank
                # is AMFI saying the scheme has none (clear any stored one); a file without the
                # column says nothing at all (keep what is stored). A row too short to reach
                # the column is the second kind -- a truncated line is not a statement.
                reinvest_reported = (header_seen and reinvest_idx is not None
                                     and reinvest_idx < len(parts))

                nav_val = float(nav_str)
                nav_date = self.parse_date(date_str)
                if not nav_date:
                    continue
            except (ValueError, IndexError, TypeError):
                continue

            # A scheme AMFI lists before it has launched: no ISIN in either column and a NAV
            # of 0. That 0 is a placeholder, not a price -- stored, it failed the data audit
            # every day and would read as a fall to nothing the day before the first real NAV
            # (PGIM India Money Market Fund's eight plans, listed this way through Nov 2026).
            # The row is skipped whole; the scheme arrives with its first real NAV. A
            # segregated portfolio of written-off paper also publishes 0, often with no ISIN,
            # but that 0 is its true value, and it is named as one -- the same test the audit
            # and the screener use.
            if nav_val <= 0 and isin is None and not has_reinvest_isin and "segregat" not in scheme_name.lower():
                placeholder_rows += 1
                continue

            # Normalize Plan. AMFI leaves the Plan column blank for ~40% of rows, and for
            # those the name usually carries no hint either. This used to answer "Regular"
            # for all of them, which is a guess stated as fact: it mislabels every Direct
            # plan in that set, and because the TER matcher picks the Direct or Regular
            # column *from this field*, those funds were then given the Regular expense
            # ratio (Motilal Oswal Liquid Direct, code 145834, carried Regular's 0.41%).
            # None means "AMFI did not say" -- amfi_sync.resolve_plan_options() settles it
            # afterwards from the fund's own published Direct/Regular NAVs.
            #
            # Each value is emitted with its source ('amfi' = AMFI's Plan/Option column,
            # 'isin' = the reinvestment ISIN, 'name' = the scheme name), so the database can
            # tell a stated value from an inferred one. The branches below are the original
            # precedence verbatim; only the source is new. Where the column and the name both
            # carry the winning word, the column is credited -- it is the stronger evidence.
            name_lower = scheme_name.lower()
            plan_lower = plan_raw.lower()
            if "direct" in plan_lower or "direct" in name_lower:
                plan_type = "Direct"
                plan_source = "amfi" if "direct" in plan_lower else "name"
            elif "regular" in plan_lower or "regular" in name_lower:
                plan_type = "Regular"
                plan_source = "amfi" if "regular" in plan_lower else "name"
            else:
                plan_type = None
                plan_source = None

            # Same rule for the option: state it only where AMFI's data says it.
            #
            # The reinvestment ISIN is checked FIRST and outranks the Option column, because
            # it is structural rather than typed: a registrar only issues one to a scheme
            # that has a dividend option, whereas the Option field is free text AMFI's
            # members fill in by hand (this file carries 300+ distinct spellings of it).
            # Where the two disagree the ISIN is right -- Motilal Oswal Digital India Fund
            # 152965 is published as "Direct Plan / Growth" yet carries reinvestment ISIN
            # INF247L01DP7, which is why it and its Growth twin 152964 were indistinguishable
            # in the app. 11 schemes are mislabelled Growth this way and a further 410 carry
            # a reinvestment ISIN with no Option stated at all.
            option_lower = option_raw.lower()
            if has_reinvest_isin:
                option_type = "IDCW"
                option_source = "isin"
            elif "growth" in option_lower or "growth" in name_lower:
                option_type = "Growth"
                option_source = "amfi" if "growth" in option_lower else "name"
            elif "idcw" in option_lower or "dividend" in name_lower or "idcw" in name_lower:
                option_type = "IDCW"
                option_source = "amfi" if "idcw" in option_lower else "name"
            else:
                option_type = None
                option_source = None

            scheme_meta = {
                "scheme_code": scheme_code,
                "scheme_name": scheme_name[:500],
                "fund_house": current_amc or default_amc,
                "category": current_category,
                "plan_type": plan_type,
                "plan_source": plan_source,
                "option_type": option_type,
                "option_source": option_source,
                "isin": isin,
                # Kept rather than consumed and thrown away: it is the evidence for the
                # option above. Without it a scheme reads as IDCW with nothing in the
                # database saying why, when AMFI's own Option column says "Growth".
                "isin_reinvestment": reinvest_isin if has_reinvest_isin else None,
                # Whether None above means "AMFI says none" (True) or "not in this file"
                # (False). A separate flag rather than a sentinel string in the value, so no
                # sentinel can ever reach a stored row -- see amfi_sync._merge_amfi_payload.
                "isin_reinvestment_reported": reinvest_reported,
                # Unclaimed, bonus or legacy plan (app/plan_variant.py), read from every
                # column that can say so: the daily file's name is the fund's base name and
                # its Option column may say only "Growth", so the name alone loses it.
                "plan_variant": plan_variant.detect(scheme_name, plan_raw, option_raw),
            }

            nav_record = {
                "scheme_code": scheme_code,
                "nav_date": nav_date,
                "nav": nav_val,
            }

            yield scheme_meta, nav_record

        if placeholder_rows:
            logger.info(f"parse_amfi_nav_lines: skipped {placeholder_rows:,} row(s) with NAV 0 and no ISIN (schemes listed before launch).")
