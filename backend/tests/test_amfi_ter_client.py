"""Tests for amfi_ter_client.py's concurrent pagination. fetch_month() used to walk
pages strictly sequentially (its own docstring explains the ~200-pages/month problem
that caused, at MAX_PAGE_SIZE=100 rows/page); these pin down that switching pages 2+
to a bounded concurrent fetch didn't change *what* rows come out, only how fast.
_fetch_page() itself (the actual HTTP call + retry/backoff) is mocked throughout --
no network access, no real retry-sleep delay.
"""

import json
import threading
import urllib.error
import urllib.parse
from email.message import Message
from unittest.mock import call, patch

from app.amfi_ter_client import MAX_RETRY_AFTER_SECONDS, AmfiTerClient, _retry_after_seconds


def _page(rows, page_count):
    return {"data": rows, "meta": {"pageCount": page_count}}


class TestFetchMonthPagination:
    def test_single_page_month_needs_no_pool(self):
        client = AmfiTerClient()
        with patch.object(client, "_fetch_page", return_value=_page([{"id": 1}, {"id": 2}], 1)) as mock_fetch:
            rows = list(client.fetch_month("09-2026"))
        assert rows == [{"id": 1}, {"id": 2}]
        mock_fetch.assert_called_once_with("09-2026", 1, final=False)

    def test_multi_page_month_yields_every_row_from_every_page(self):
        client = AmfiTerClient(max_concurrent_pages=3)
        pages = {
            1: _page([{"id": 1}], 4),
            2: _page([{"id": 2}], 4),
            3: _page([{"id": 3}], 4),
            4: _page([{"id": 4}], 4),
        }

        def fake_fetch(month, page, attempts=3, **_):
            return pages[page]

        with patch.object(client, "_fetch_page", side_effect=fake_fetch):
            rows = list(client.fetch_month("09-2026"))

        # Pages 2+ are fetched concurrently now -- order across pages is no longer
        # guaranteed, so compare as a set of ids rather than an exact sequence.
        assert {r["id"] for r in rows} == {1, 2, 3, 4}
        assert len(rows) == 4

    def test_a_page_that_fails_after_retries_is_skipped_not_fatal(self):
        client = AmfiTerClient(retry_cooldown_seconds=0)
        pages = {
            1: _page([{"id": 1}], 3),
            2: None,  # exhausted retries, per _fetch_page's own contract
            3: _page([{"id": 3}], 3),
        }

        def fake_fetch(month, page, attempts=3, **_):
            return pages[page]

        with patch.object(client, "_fetch_page", side_effect=fake_fetch):
            rows = list(client.fetch_month("09-2026"))

        assert {r["id"] for r in rows} == {1, 3}

    def test_first_page_failure_yields_nothing(self):
        client = AmfiTerClient(retry_cooldown_seconds=0)
        with patch.object(client, "_fetch_page", return_value=None) as mock_fetch:
            rows = list(client.fetch_month("09-2026"))
        assert rows == []
        # Tried in the first pass and once more in the retry pass, then given up.
        assert [c.kwargs.get("final") for c in mock_fetch.call_args_list] == [False, True]

    def test_empty_first_page_stops_immediately_without_spawning_a_pool(self):
        client = AmfiTerClient()
        with patch.object(client, "_fetch_page", return_value=_page([], 5)) as mock_fetch:
            rows = list(client.fetch_month("09-2026"))
        assert rows == []
        mock_fetch.assert_called_once()


class _Resp:
    """Framed like the portal's real answers (Content-Length set) and read the way
    read_body reads, one piece at a time."""

    status = 200

    def __init__(self, body):
        self._body = body
        self._pos = 0
        self.headers = {"Content-Length": str(len(body))}

    def read(self):
        return self._body

    def read1(self, n=-1):
        piece = self._body[self._pos:self._pos + (n if n > 0 else len(self._body))]
        self._pos += len(piece)
        return piece

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _portal(refuse, page_count=3):
    """A fake urlopen for the TER API: `refuse(page, call_no)` says whether the call_no-th
    request for that page gets a 429. Patched in for real, so _fetch_page's own retry and
    failure bookkeeping run unmocked."""
    calls = {}
    lock = threading.Lock()

    def urlopen(req, context=None, timeout=None):
        page = int(urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)["page"][0])
        with lock:
            calls[page] = calls.get(page, 0) + 1
            n = calls[page]
        if refuse(page, n):
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", Message(), None)
        return _Resp(json.dumps(_page([{"id": page}], page_count)).encode())

    return urlopen


class TestRetryPass:
    """AMFI answers 429 to some pages even at four concurrent requests: on 2026-11-08 it
    refused 14 of 124 pages three times each and the month's TER sync was reported failed.
    A page refused under a burst is usually served once the burst is over."""

    def test_a_page_refused_in_the_first_pass_is_recovered_after_the_cool_down(self):
        client = AmfiTerClient()
        # Page 2 is refused for all three first-pass attempts, then served.
        portal = _portal(lambda page, n: page == 2 and n <= 3)
        with patch("app.amfi_ter_client.urllib.request.urlopen", side_effect=portal), \
                patch("app.amfi_ter_client.time.sleep") as sleep:
            rows = list(client.fetch_month("11-2026"))

        assert sorted(r["id"] for r in rows) == [1, 2, 3]
        assert client.failed_pages == []
        assert call(client.retry_cooldown_seconds) in sleep.call_args_list

    def test_a_page_refused_in_both_passes_is_recorded_as_failed(self):
        client = AmfiTerClient()
        portal = _portal(lambda page, n: page == 2)
        with patch("app.amfi_ter_client.urllib.request.urlopen", side_effect=portal), \
                patch("app.amfi_ter_client.time.sleep"):
            rows = list(client.fetch_month("11-2026"))

        assert sorted(r["id"] for r in rows) == [1, 3]
        assert client.failed_pages == [2], "recorded once, by the pass that gave up for good"
        assert client.total_pages == 3

    def test_a_page_served_empty_is_a_refusal_not_a_fetched_page(self):
        """Counted as fetched, an empty page made the month look complete, and a complete
        month replaces the stored days -- dropping the ones that page should have carried."""
        client = AmfiTerClient()

        def urlopen(req, context=None, timeout=None):
            page = int(urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)["page"][0])
            return _Resp(json.dumps(_page([] if page == 2 else [{"id": page}], 3)).encode())

        with patch("app.amfi_ter_client.urllib.request.urlopen", side_effect=urlopen), \
                patch("app.amfi_ter_client.time.sleep"):
            rows = list(client.fetch_month("11-2026"))

        assert sorted(r["id"] for r in rows) == [1, 3]
        assert client.failed_pages == [2]
        assert client.month_pages["11-2026"] == {"total": 3, "failed": 1, "first_failed": 0}

    def test_a_month_whose_first_page_never_came_is_marked_so(self):
        """It used to count as 1 failure out of 0 pages, so a fallback month fetched next
        diluted it to nothing."""
        client = AmfiTerClient()
        with patch("app.amfi_ter_client.urllib.request.urlopen", side_effect=_portal(lambda p, n: True)), \
                patch("app.amfi_ter_client.time.sleep"):
            assert list(client.fetch_month("11-2026")) == []
        assert client.month_pages["11-2026"]["first_failed"] == 1
        assert not client.month_is_clean("11-2026")
        (short,) = client.month_shortfalls(0.10)
        assert short["blocking"] and "could not be fetched at all" in short["text"]

    def test_a_month_without_refusals_never_waits_for_a_cool_down(self):
        client = AmfiTerClient()
        with patch("app.amfi_ter_client.urllib.request.urlopen", side_effect=_portal(lambda p, n: False)), \
                patch("app.amfi_ter_client.time.sleep") as sleep:
            rows = list(client.fetch_month("11-2026"))
        assert len(rows) == 3
        sleep.assert_not_called()


def test_retry_after_is_read_in_seconds_and_capped():
    def err(value):
        headers = Message()
        if value is not None:
            headers["Retry-After"] = value
        return urllib.error.HTTPError("u", 429, "Too Many Requests", headers, None)

    assert _retry_after_seconds(err("7")) == 7.0
    assert _retry_after_seconds(err("3600")) == MAX_RETRY_AFTER_SECONDS
    assert _retry_after_seconds(err("Wed, 21 Oct 2026 07:28:00 GMT")) is None
    assert _retry_after_seconds(err(None)) is None


class TestParseRow:
    def test_regulation_52_6a_historical_feed_without_nsdl_code(self):
        row = {
            "NSDLSchemeCode": None,
            "Scheme_Name": "HDFC Top 100 Fund",
            "TER_Date": "2023-04-10T00:00:00.000Z",
            "R_BaseTER": "1.7000",
            "R_6A_B": "0.0000",
            "R_6A_C": "0.0500",
            "R_GST": "0.1100",
            "R_TER": "1.8600",
            "D_BaseTER": "0.9500",
            "D_6A_B": "0.0000",
            "D_6A_C": "0.0500",
            "D_GST": "0.0700",
            "D_TER": "1.0700",
        }
        parsed = AmfiTerClient.parse_row(row)
        assert parsed is not None
        assert parsed["scheme_name"] == "HDFC Top 100 Fund"
        assert parsed["nsdl_scheme_code"] == ""
        assert parsed["r_ber"] == 1.70
        assert parsed["r_ter"] == 1.86
        assert parsed["d_ber"] == 0.95
        assert parsed["d_ter"] == 1.07

    def test_2026_regulations_modern_feed_with_nsdl_code(self):
        row = {
            "NSDLSchemeCode": "MF-HDFC-001",
            "Scheme_Name": "HDFC Top 100 Fund",
            "TER_Date": "2026-03-01",
            "R_BER": "1.60",
            "R_BrokerageCost": "0.04",
            "R_TransactionCost": "0.02",
            "R_StatutoryLevies": "0.08",
            "R_TER": "1.74",
            "D_BER": "0.85",
            "D_BrokerageCost": "0.04",
            "D_TransactionCost": "0.02",
            "D_StatutoryLevies": "0.05",
            "D_TER": "0.96",
        }
        parsed = AmfiTerClient.parse_row(row)
        assert parsed is not None
        assert parsed["nsdl_scheme_code"] == "MF-HDFC-001"
        assert parsed["r_ber"] == 1.60
        assert parsed["r_ter"] == 1.74
        assert parsed["d_ber"] == 0.85
        assert parsed["d_ter"] == 0.96

    def test_missing_ber_derives_from_total_and_components(self):
        row = {
            "Scheme_Name": "SBI Bluechip Fund",
            "TER_Date": "2024-06-01",
            "R_6A_B": 0.0,
            "R_6A_C": 0.05,
            "R_GST": 0.10,
            "R_TER": 1.65,
            "D_6A_B": 0.0,
            "D_6A_C": 0.05,
            "D_GST": 0.08,
            "D_TER": 0.85,
        }
        parsed = AmfiTerClient.parse_row(row)
        assert parsed is not None
        assert parsed["r_ber"] == round(1.65 - 0.15, 4)
        assert parsed["d_ber"] == round(0.85 - 0.13, 4)

    def test_negative_ter_is_rejected(self):
        row = {
            "Scheme_Name": "Invalid Negative Fund",
            "TER_Date": "2024-06-01",
            "R_BER": -1.5,
            "R_TER": 1.5,
            "D_BER": 0.5,
            "D_TER": 0.5,
        }
        assert AmfiTerClient.parse_row(row) is None

    def test_missing_scheme_name_or_date_returns_none(self):
        row_no_name = {"TER_Date": "2024-06-01", "R_TER": 1.5, "D_TER": 0.5, "R_BER": 1.5, "D_BER": 0.5}
        row_no_date = {"Scheme_Name": "Test Fund", "R_TER": 1.5, "D_TER": 0.5, "R_BER": 1.5, "D_BER": 0.5}
        assert AmfiTerClient.parse_row(row_no_name) is None
        assert AmfiTerClient.parse_row(row_no_date) is None



def test_a_single_plan_etf_reads_the_columns_amfi_actually_filled():
    """AMFI discloses an ETF's one plan under the Direct columns and publishes the Regular ones
    as 0.0000. We label ETFs "Regular", so 108 live ETFs came out with a TER of exactly 0 --
    Nippon Gold BeES shows 0.8100 on AMFI. All-zero columns mean the plan does not exist."""
    from app import amfi_sync

    zeros = {f"r_{k}": 0.0 for k in ("ber", "brokerage", "transaction", "statutory", "ter")}
    row = {**zeros, "d_ber": 0.69, "d_brokerage": 0.0, "d_transaction": 0.0, "d_statutory": 0.12, "d_ter": 0.81}
    assert amfi_sync._ter_columns_for(row, "r_", {"r_"}) == "d_"
    # A fund we DO hold in both plans keeps each plan's own columns, zeros and all.
    assert amfi_sync._ter_columns_for(row, "r_", {"r_", "d_"}) == "r_"
    # A real Regular disclosure is never swapped.
    real = {**row, "r_ber": 1.5, "r_ter": 1.7}
    assert amfi_sync._ter_columns_for(real, "r_", {"r_"}) == "r_"
    # Both sets zero: nothing better to read.
    assert amfi_sync._ter_columns_for({**zeros, **{f"d_{k}": 0.0 for k in ("ber", "brokerage", "transaction", "statutory", "ter")}}, "r_", {"r_"}) == "r_"
