"""The fund-performance feed is read for the newest FULL trading day, not its own latest
report date: over a weekend or holiday that date lists ~100 funds, and the fund snapshot
built from it is replaced whole."""

from app.amfi_perf_client import AmfiPerfClient


class FakeFeed(AmfiPerfClient):
    def __init__(self, report_date, sizes):
        self._report_date = report_date
        self.sizes = sizes  # report date label -> number of funds it lists
        self.fetched = []

    def report_date(self):
        return self._report_date

    def fetch_all(self, report_date=None):
        self.fetched.append(report_date)
        return iter([{"schemeName": f"Fund {i}"} for i in range(self.sizes.get(report_date, 0))])


def test_a_full_trading_day_is_used_as_it_is():
    feed = FakeFeed("25-Sep-2026", {"25-Sep-2026": 2025})
    label, rows = feed.fetch_latest_full()
    assert (label, len(rows), feed.fetched) == ("25-Sep-2026", 2025, ["25-Sep-2026"])


def test_a_weekend_report_date_steps_back_to_friday_without_fetching_the_weekend():
    # The real case of 28 Sep 2026: the feed reported Sunday the 27th.
    feed = FakeFeed("27-Sep-2026", {"27-Sep-2026": 98, "26-Sep-2026": 82, "25-Sep-2026": 2025})
    label, rows = feed.fetch_latest_full()
    assert (label, len(rows)) == ("25-Sep-2026", 2025)
    assert feed.fetched == ["25-Sep-2026"]


def test_a_weekday_holiday_is_recognised_by_its_row_count():
    # Friday 2 Oct 2026, Gandhi Jayanti: a weekday that lists only the daily-NAV funds.
    feed = FakeFeed("02-Oct-2026", {"02-Oct-2026": 90, "01-Oct-2026": 2070})
    label, rows = feed.fetch_latest_full()
    assert (label, len(rows)) == ("01-Oct-2026", 2070)
    assert feed.fetched == ["02-Oct-2026", "01-Oct-2026"]


def test_no_full_day_in_the_window_returns_nothing_rather_than_a_sample():
    feed = FakeFeed("25-Sep-2026", {"25-Sep-2026": 90})
    assert feed.fetch_latest_full(max_days_back=3) == (None, [])


def test_no_report_date_is_a_portal_failure_not_an_empty_week():
    import pytest
    from app.amfi_perf_client import IncompleteFeed
    with pytest.raises(IncompleteFeed, match="no report date"):
        FakeFeed(None, {}).fetch_latest_full()


def test_a_garbled_report_date_says_what_it_was():
    import pytest
    from app.amfi_perf_client import IncompleteFeed
    with pytest.raises(IncompleteFeed, match="'sometime' could not be read"):
        FakeFeed("sometime", {}).fetch_latest_full()


class _Portal(AmfiPerfClient):
    """The real fetch_all over a fake gateway: `fail` names the calls that fail after retries."""

    def __init__(self, fail=()):
        super().__init__()
        self.fail = set(fail)

    def _post(self, path, payload, attempts=3):
        self.last_error = None
        failed = (("filters",) in self.fail if path == "fundperformancefilters"
                  else ("sub", payload["category"]) in self.fail if path == "getsubcategory"
                  else ("funds", payload["subCategory"]) in self.fail)
        if failed:
            # What the real _post records after its retries run out.
            self.last_error = f"{path}: HTTP Error 503: Service Unavailable"
            return None
        if path == "fundperformancefilters":
            return {"data": {"reportDate": "25-Sep-2026"}}
        if path == "getsubcategory":
            return {"data": [{"id": payload["category"] * 10 + i, "name": f"Sub {i}"} for i in range(2)]}
        return {"data": [{"schemeName": f"Fund {payload['subCategory']}-{i}"} for i in range(100)]}


def test_a_whole_day_is_every_category_and_sub_category():
    label, rows = _Portal().fetch_latest_full()
    assert (label, len(rows)) == ("25-Sep-2026", 6 * 2 * 100)


def test_a_failed_sub_category_makes_the_day_unusable_not_smaller():
    """It used to contribute no rows: 1,100 of 1,200 funds still passed the row-count test, and
    the snapshot -- replaced whole -- lost that sub-category's funds."""
    import pytest
    from app.amfi_perf_client import IncompleteFeed
    with pytest.raises(IncompleteFeed, match="sub-category Sub 1 of category 3 could not be fetched "
                                             r"\(fundperformance: HTTP Error 503"):
        _Portal(fail={("funds", 31)}).fetch_latest_full()


def test_a_failed_category_listing_makes_the_day_unusable():
    import pytest
    from app.amfi_perf_client import IncompleteFeed
    with pytest.raises(IncompleteFeed, match=r"no sub-categories for category 4 \(getsubcategory: HTTP Error 503"):
        _Portal(fail={("sub", 4)}).fetch_latest_full()


def test_the_gateway_down_is_reported_with_its_error():
    """The 2-3 Dec 2026 outage: the very first call answered 503, and the admin page said
    "no full trading day in the last week". The error itself must reach the caller."""
    import pytest
    from app.amfi_perf_client import IncompleteFeed
    with pytest.raises(IncompleteFeed, match=r"no report date \(fundperformancefilters: HTTP Error 503: "
                                             "Service Unavailable\\)"):
        _Portal(fail={("filters",)}).fetch_latest_full()


def test_the_real_post_records_the_error_and_clears_it_once_a_call_answers(monkeypatch):
    import io
    from app import amfi_perf_client as m

    class _Resp(io.BytesIO):
        status = 200

    answers = []

    def urlopen(req, context=None, timeout=None):
        if not answers:
            raise RuntimeError("HTTP Error 503: Service Unavailable")
        return _Resp(answers.pop())

    monkeypatch.setattr(m.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(m, "RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(m, "read_body", lambda resp, deadline, what: (resp.read(), True))

    client = m.AmfiPerfClient()
    assert client.report_date() is None
    assert client.last_error == "fundperformancefilters: HTTP Error 503: Service Unavailable"

    answers.append(b'{"data": {"reportDate": "25-Sep-2026"}}')
    assert client.report_date() == "25-Sep-2026"
    assert client.last_error is None and client._cause() == ""


def test_an_incomplete_day_raises_from_fetch_all():
    import pytest
    from app.amfi_perf_client import IncompleteFeed
    with pytest.raises(IncompleteFeed, match="sub-category"):
        list(_Portal(fail={("funds", 11)}).fetch_all("25-Sep-2026"))
