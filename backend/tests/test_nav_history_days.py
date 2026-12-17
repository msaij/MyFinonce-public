"""NAV history one day at a time (app/sync/nav_history.py): plain Python, run in the API
image as well as Dagster's."""

import datetime
import re

import pytest

from app.amfi_client import EMPTY_HISTORY_REPORT, AmfiClient
from app.sync import nav_history as nh

D = datetime.date
FRIDAY, SATURDAY = D(2026, 11, 20), D(2026, 11, 21)


def test_the_history_starts_where_amfis_does():
    assert nh.NAV_HISTORY_START == D(2006, 4, 1)


class FakeAmfi:
    """Answers download_history_day from a list, one answer per request."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def download_history_day(self, day):
        self.asked.append(day)
        return self.answers.pop(0)


def _fetch(client, day=FRIDAY, **kw):
    sleeps = []
    return nh.fetch_day(client, day, sleep=sleeps.append, pause_seconds=10, **kw), sleeps


def test_a_day_is_one_request_for_every_kind_of_scheme():
    client = FakeAmfi("report")
    fetched, sleeps = _fetch(client)
    assert client.asked == [FRIDAY], "asked for more than the day"
    assert (fetched.text, fetched.requests, fetched.no_data, sleeps) == ("report", 1, False, [])


def test_a_refusal_is_asked_again_after_a_growing_pause():
    fetched, sleeps = _fetch(FakeAmfi(None, None, "report"))
    assert (fetched.text, fetched.requests, sleeps) == ("report", 3, [10, 20])


def test_no_data_is_believed_only_when_said_twice_in_a_row():
    fetched, _ = _fetch(FakeAmfi(EMPTY_HISTORY_REPORT, EMPTY_HISTORY_REPORT), day=SATURDAY)
    assert (fetched.no_data, fetched.requests, fetched.weekday) == (True, 2, False)

    fetched, _ = _fetch(FakeAmfi(EMPTY_HISTORY_REPORT, "report"))
    assert (fetched.text, fetched.no_data) == ("report", False), "a glitch was believed over the real report"

    # Interrupted by a refusal, it has to be said twice again.
    fetched, _ = _fetch(FakeAmfi(EMPTY_HISTORY_REPORT, None, EMPTY_HISTORY_REPORT, EMPTY_HISTORY_REPORT))
    assert (fetched.no_data, fetched.requests) == (True, 4)


def test_a_day_that_never_arrives_fails_after_its_requests():
    client = FakeAmfi(None, None, None, None, "never asked")
    with pytest.raises(nh.DayFetchFailed, match="no usable report from AMFI in 4 requests"):
        _fetch(client)
    assert len(client.asked) == 4


def test_a_day_past_its_time_budget_fails_and_frees_its_slot():
    now = [0.0]

    class Slow(FakeAmfi):
        def download_history_day(self, day):
            now[0] += 400
            return super().download_history_day(day)

    client = Slow(None, None, None, None)
    with pytest.raises(nh.DayFetchFailed, match="over 10 minutes"):
        nh.fetch_day(client, FRIDAY, sleep=lambda s: None, clock=lambda: now[0], max_seconds=600)
    assert len(client.asked) == 2, "a request was started after the budget was spent"


def test_the_settled_day_is_three_days_back():
    assert nh.settled_through(D(2026, 11, 23)) == D(2026, 11, 20)


def test_the_client_leaves_the_type_out_to_ask_for_every_kind(monkeypatch):
    """AMFI serves all types for a request without `tp`; any value it does not know (0, 4)
    gets "No data found", which would read as an empty day."""
    import urllib.request

    urls = []

    class Resp:
        status = 200
        headers = {"Content-Length": "0"}

        def read1(self, n=-1):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, context=None, timeout=None: (urls.append(req.full_url), Resp())[1])
    AmfiClient().download_history_day(FRIDAY)
    assert re.search(r"\?frmdt=20-Nov-2026&todt=20-Nov-2026$", urls[0]), urls[0]
    assert "tp=" not in urls[0]
