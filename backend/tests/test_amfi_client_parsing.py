"""Tests for AmfiClient.parse_amfi_nav_lines' header/column handling.

Focused on the two-ISIN-column layout AMFI actually publishes, which the parser
mishandled until 2026-09-12. The feed carries both "ISIN Div Payout/ISIN Growth"
and "ISIN Div Reinvestment", and a given row populates exactly one of them
depending on its option type. The parser recorded only the first ISIN column it
saw, so every IDCW-Reinvestment scheme in every file silently lost its ISIN --
silently because the row still parsed, still produced a NAV, and still upserted
fine, just with isin = NULL.
"""

import datetime

import pytest

from app.amfi_client import AmfiClient


# The real NAVAll.txt column order: the two ISIN columns sit between the scheme
# code and the scheme name. Row 1 is a Growth plan (first ISIN populated, second
# "-"); row 2 is an IDCW Reinvestment plan (first "-", second populated); row 3
# has neither.
TWO_ISIN_COLUMNS = """Open Ended Schemes ( Equity Scheme - Large Cap Fund )

Test Mutual Fund

Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Repurchase Price;Sale Price;Date
111111;INF000001;-;Test Fund - Direct Plan - Growth;125.4321;0;0;01-Feb-2025
222222;-;INF000002;Test Fund - Direct Plan - IDCW Reinvestment;120.1234;0;0;01-Feb-2025
333333;-;-;Test Fund - Regular Plan - Growth;118.0000;0;0;01-Feb-2025
"""


def _parse(text, **kwargs):
    return list(AmfiClient().parse_amfi_nav_lines(text, **kwargs))


def _isin_by_code(text):
    return {meta["scheme_code"]: meta["isin"] for meta, _ in _parse(text)}


def test_isin_is_read_from_the_first_column_when_populated():
    assert _isin_by_code(TWO_ISIN_COLUMNS)[111111] == "INF000001"


def test_isin_is_read_from_the_second_column_for_reinvestment_rows():
    """The actual bug: this row's ISIN lives in the *second* ISIN column, and the
    parser only ever looked at the first."""
    assert _isin_by_code(TWO_ISIN_COLUMNS)[222222] == "INF000002"


def test_isin_is_none_when_no_column_has_one():
    assert _isin_by_code(TWO_ISIN_COLUMNS)[333333] is None


@pytest.mark.parametrize("placeholder", ["-", "", "None", "null"])
def test_isin_placeholders_are_normalized_to_none(placeholder):
    text = TWO_ISIN_COLUMNS.replace("111111;INF000001;-;", f"111111;{placeholder};{placeholder};")
    assert _isin_by_code(text)[111111] is None


def test_placeholder_in_the_first_column_does_not_mask_a_real_second_isin():
    """Guards the specific ordering mistake of taking the first column's value
    unconditionally: a "-" there must not win over a real ISIN beside it."""
    text = TWO_ISIN_COLUMNS.replace("222222;-;INF000002;", "222222;None;INF000002;")
    assert _isin_by_code(text)[222222] == "INF000002"


def test_the_rest_of_the_row_still_parses_correctly():
    """The ISIN change moves column indices around, so pin the neighbouring fields
    against an off-by-one."""
    records = _parse(TWO_ISIN_COLUMNS)
    assert len(records) == 3
    meta, nav = records[0]
    assert meta["scheme_code"] == 111111
    assert meta["scheme_name"] == "Test Fund - Direct Plan - Growth"
    assert meta["fund_house"] == "Test Mutual Fund"
    assert meta["category"] == "Equity Scheme - Large Cap Fund"
    assert meta["plan_type"] == "Direct"
    assert nav["nav"] == pytest.approx(125.4321)
    assert nav["nav_date"] == datetime.date(2025, 2, 1)


#: A real shape from NAVAll.txt: AMFI supplies Plan and Option columns but leaves them
#: empty, and the scheme name carries no hint either. About 40% of the file looks like this.
NO_PLAN_EVIDENCE = """Open Ended Schemes ( Income/Debt Oriented Schemes - Liquid Fund )

Test Mutual Fund

Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date
145834;INF247L01734;-;Test Liquid Fund;;;14.9763;22-Sep-2026
"""


def test_a_blank_plan_column_is_recorded_as_unknown_not_guessed_as_regular():
    """This used to answer "Regular" for every unlabelled row. The TER matcher picks the
    Direct or Regular expense ratio *from this field*, so a guess here silently gave every
    Direct plan in that 40% the Regular plan's costs."""
    meta, _ = _parse(NO_PLAN_EVIDENCE)[0]
    assert meta["plan_type"] is None
    assert meta["option_type"] is None


def test_an_explicit_plan_column_is_still_honoured():
    text = NO_PLAN_EVIDENCE.replace("Test Liquid Fund;;;", "Test Liquid Fund;Direct;Growth;")
    meta, _ = _parse(text)[0]
    assert (meta["plan_type"], meta["option_type"]) == ("Direct", "Growth")


def test_a_plan_named_only_in_the_scheme_name_is_still_read():
    text = NO_PLAN_EVIDENCE.replace("Test Liquid Fund;;;", "Test Liquid Fund - Regular Plan - IDCW;;;")
    meta, _ = _parse(text)[0]
    assert (meta["plan_type"], meta["option_type"]) == ("Regular", "IDCW")


#: The two Motilal Oswal Digital India Fund rows exactly as AMFI publishes them. Both are
#: stated "Direct Plan / Growth"; only the reinvestment ISIN distinguishes them, which is
#: why the app showed two funds with one identical label.
DIGITAL_INDIA_PAIR = """Open Ended Schemes ( Equity Scheme - Sectoral/ Thematic )

Motilal Oswal Mutual Fund

Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date
152964;INF247L01DN2;-;Motilal Oswal Digital India Fund;Direct Plan;Growth;11.4086;24-Sep-2026
152965;INF247L01DO0;INF247L01DP7;Motilal Oswal Digital India Fund;Direct Plan;Growth;11.4082;24-Sep-2026
"""


def test_a_reinvestment_isin_identifies_an_idcw_scheme_amfi_labelled_growth():
    """A registrar issues a reinvestment ISIN only to a scheme that has a dividend option,
    so that column outranks the hand-typed Option field. Without this the two rows below --
    genuinely different funds with different ISINs and different NAVs -- both rendered as
    "Motilal Oswal Digital India Fund (Direct - Growth)" and could only be told apart by
    their AMFI code."""
    rows = {meta["scheme_code"]: meta for meta, _ in _parse(DIGITAL_INDIA_PAIR)}

    assert rows[152964]["option_type"] == "Growth", "no reinvestment ISIN, so the Option column stands"
    assert rows[152965]["option_type"] == "IDCW", "carries INF247L01DP7 despite being published as Growth"
    assert rows[152964]["plan_type"] == rows[152965]["plan_type"] == "Direct"
    # The labels must now differ, which is the whole point.
    assert rows[152964]["option_type"] != rows[152965]["option_type"]


def test_the_reinvestment_isin_is_kept_as_the_evidence_for_the_option():
    """Storing it is what makes the classification auditable: otherwise a scheme reads as
    IDCW with nothing in the database explaining why, while AMFI's own file says Growth."""
    rows = {meta["scheme_code"]: meta for meta, _ in _parse(DIGITAL_INDIA_PAIR)}

    assert rows[152965]["isin_reinvestment"] == "INF247L01DP7"
    assert rows[152965]["isin"] == "INF247L01DO0", "the payout/growth ISIN is unchanged"
    assert rows[152964]["isin_reinvestment"] is None, "a placeholder is not an ISIN"


def test_a_reinvestment_isin_settles_a_blank_option_column():
    """410 rows carry a reinvestment ISIN with no Option stated at all -- previously these
    fell through to None and landed in the "Unspecified" bucket."""
    text = NO_PLAN_EVIDENCE.replace("INF247L01734;-;", "INF247L01734;INF247L01742;")
    meta, _ = _parse(text)[0]
    assert meta["option_type"] == "IDCW"


def test_a_growth_row_without_a_reinvestment_isin_is_untouched():
    """The rule must not reclassify the ordinary case: placeholders are not ISINs."""
    for placeholder in ("-", "", "None", "null"):
        text = NO_PLAN_EVIDENCE.replace("Test Liquid Fund;;;", "Test Liquid Fund;Direct;Growth;")
        text = text.replace("INF247L01734;-;", f"INF247L01734;{placeholder};")
        meta, _ = _parse(text)[0]
        assert meta["option_type"] == "Growth", f"placeholder {placeholder!r} must not mean IDCW"


def test_an_amc_line_without_the_word_fund_leaves_fund_house_blank():
    """Documents where the blank fund_house the merge has to defend against
    actually comes from: AMC lines are recognized by containing "fund", so an AMC
    styled "... Asset Management Company Ltd" is not recognized and every scheme
    under it parses with fund_house "". amfi_sync.SCHEME_UPDATE must therefore
    never let that blank overwrite a stored value -- see
    test_amfi_sync_merge.test_merge_does_not_erase_fund_house_or_category_with_a_blank."""
    text = TWO_ISIN_COLUMNS.replace("Test Mutual Fund", "Test Asset Management Company Ltd")
    metas = {meta["scheme_code"]: meta for meta, _ in _parse(text)}
    assert metas[111111]["fund_house"] == ""


def test_default_amc_fills_in_when_the_feed_names_no_amc():
    """The single-AMC 90-day report has no AMC banner at all, so the caller passes
    the name it already knows."""
    text = TWO_ISIN_COLUMNS.replace("Test Mutual Fund", "Test Asset Management Company Ltd")
    metas = {meta["scheme_code"]: meta
             for meta, _ in _parse(text, default_amc="Known AMC")}
    assert metas[111111]["fund_house"] == "Known AMC"


def _by_code(text):
    return {meta["scheme_code"]: meta for meta, _ in _parse(text)}


# --- reinvestment column: "reported blank" vs "not in this file" -----------------------


def test_a_present_reinvestment_column_is_reported_whether_or_not_it_holds_an_isin():
    """Both rows below carry the column, so both are AMFI's statement about it -- the
    placeholder one says "no reinvestment ISIN", which is what lets the merge clear a stale
    stored value."""
    rows = _by_code(DIGITAL_INDIA_PAIR)
    assert rows[152965]["isin_reinvestment_reported"] is True
    assert rows[152964]["isin_reinvestment_reported"] is True
    assert rows[152964]["isin_reinvestment"] is None


def test_a_file_without_the_reinvestment_column_does_not_report_it():
    """Absent from the header means unknown, never "reported blank" -- otherwise a download
    that simply lacks the column would wipe every stored reinvestment ISIN."""
    text = """Open Ended Schemes ( Equity Scheme - Large Cap Fund )

Test Mutual Fund

Scheme Code;Scheme Name;ISIN;Plan;Option;Net Asset Value;Date
111111;Test Fund;INF000009;Direct;Growth;125.4321;01-Feb-2025
"""
    meta = _by_code(text)[111111]
    assert meta["isin_reinvestment_reported"] is False
    assert meta["isin_reinvestment"] is None


def test_a_header_without_the_column_does_not_inherit_its_fallback_index():
    """The fallback map puts the reinvestment ISIN at index 5. In this layout index 5 is the
    NAV, and reading it as an ISIN would both flip the option to IDCW and store "125.4321"
    as a reinvestment ISIN. A header decides which columns exist."""
    text = """Test Mutual Fund

Scheme Code;Scheme Name;ISIN;Plan;Option;Net Asset Value;Date
111111;Test Fund;INF000009;Direct;Growth;125.4321;01-Feb-2025
"""
    meta = _by_code(text)[111111]
    assert meta["isin_reinvestment"] is None
    assert meta["option_type"] == "Growth" and meta["option_source"] == "amfi"


def test_rows_before_any_header_never_count_as_reported():
    """Headerless rows are read through guessed indices, which say where a column usually
    is, not that this file has it."""
    text = "Test Mutual Fund\n111111;INF000001;-;Test Fund - Direct Plan - Growth;125.4321;0;0;01-Feb-2025\n"
    meta = _by_code(text)[111111]
    assert meta["isin_reinvestment_reported"] is False


# --- provenance ----------------------------------------------------------------------


def test_values_stated_in_amfis_columns_are_sourced_amfi():
    meta = _by_code(NO_PLAN_EVIDENCE.replace("Test Liquid Fund;;;", "Test Liquid Fund;Direct Plan;Growth;"))[145834]
    assert (meta["plan_type"], meta["plan_source"]) == ("Direct", "amfi")
    assert (meta["option_type"], meta["option_source"]) == ("Growth", "amfi")


def test_values_read_off_the_scheme_name_are_sourced_name():
    meta = _by_code(NO_PLAN_EVIDENCE.replace("Test Liquid Fund;;;", "Test Liquid Fund - Regular Plan - IDCW;;;"))[145834]
    assert (meta["plan_type"], meta["plan_source"]) == ("Regular", "name")
    assert (meta["option_type"], meta["option_source"]) == ("IDCW", "name")


def test_an_option_derived_from_the_reinvestment_isin_is_sourced_isin():
    rows = _by_code(DIGITAL_INDIA_PAIR)
    assert (rows[152965]["option_type"], rows[152965]["option_source"]) == ("IDCW", "isin")
    assert (rows[152964]["option_type"], rows[152964]["option_source"]) == ("Growth", "amfi")


def test_no_value_means_no_source():
    meta = _by_code(NO_PLAN_EVIDENCE)[145834]
    assert (meta["plan_type"], meta["plan_source"]) == (None, None)
    assert (meta["option_type"], meta["option_source"]) == (None, None)


def test_provenance_does_not_change_which_signal_wins():
    """Recording a source must not re-decide the value. The original precedence tests the
    name for "direct" before the column for "regular", so a row whose column says Regular
    but whose name says Direct stays Direct -- now honestly labelled as coming from the name.
    Same for the option: the reinvestment ISIN still outranks a stated "Growth"."""
    text = NO_PLAN_EVIDENCE.replace("Test Liquid Fund;;;", "Test Liquid Fund - Direct Plan;Regular;Growth;")
    meta = _by_code(text)[145834]
    assert (meta["plan_type"], meta["plan_source"]) == ("Direct", "name")

    text = NO_PLAN_EVIDENCE.replace("INF247L01734;-;Test Liquid Fund;;;", "INF247L01734;INF247L01742;Test Liquid Fund;Direct;Growth;")
    meta = _by_code(text)[145834]
    assert (meta["option_type"], meta["option_source"]) == ("IDCW", "isin")


# --- bulk history download ------------------------------------------------------------


class _FakeResponse:
    """`headers` empty means a close-delimited body, as AMFI would send without
    Content-Length. Read in small pieces, as read_body reads a real socket."""

    def __init__(self, body, status=200, headers=None, piece=7):
        self.body, self.status = body, status
        self.headers = headers or {}
        self._raw, self._pos, self._piece = body.encode(), 0, piece

    def read(self):
        return self.body.encode()

    def read1(self, n=-1):
        size = min(self._piece, n) if n > 0 else self._piece
        out = self._raw[self._pos:self._pos + size]
        self._pos += len(out)
        return out

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


_REPORT_HEAD = "Scheme Code;NAV Name;Plan;Option;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Date\n"


_ROW_A = "111111;Fund A;Direct;Growth;INF1;-;10.5;24-Sep-2026\n"


def _serve_one(monkeypatch, response):
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, context=None, timeout=None: response)


def test_a_body_shorter_than_its_content_length_is_refused(monkeypatch):
    """read1() returns b"" when the connection closes early instead of raising, as read()
    did, so the length has to be checked by hand. Accepted, a cut-off chunk merges a prefix
    and is checkpointed done with the rest of its range missing for good."""
    body = _REPORT_HEAD + _ROW_A
    _serve_one(monkeypatch, _FakeResponse(body, headers={"Content-Length": str(len(body.encode()) + 500)}))
    assert AmfiClient().download_daily_report() is None


def test_a_close_delimited_body_cut_mid_row_is_refused(monkeypatch):
    """Without Content-Length the body ends when the connection does; a cut lands mid-row."""
    _serve_one(monkeypatch, _FakeResponse(_REPORT_HEAD + _ROW_A + "222222;Fund B;Reg"))
    assert AmfiClient().download_daily_report() is None


def test_a_complete_body_passes_with_or_without_content_length(monkeypatch):
    body = _REPORT_HEAD + _ROW_A + "333333;Fund C;Direct Plan;Growth Option;INF3;;11.3022;\n"
    _serve_one(monkeypatch, _FakeResponse(body))
    assert AmfiClient().download_daily_report() == body
    _serve_one(monkeypatch, _FakeResponse(body, headers={"Content-Length": str(len(body.encode()))}))
    assert AmfiClient().download_daily_report() == body


def test_a_body_that_trickles_in_hits_the_deadline(monkeypatch):
    """The socket timeout bounds each read, not the download: a body arriving a few bytes
    inside every timeout never ended, and the job waiting on it held every other sync off."""
    from app import amfi_client

    clock = iter(range(0, 10_000, 30))
    monkeypatch.setattr(amfi_client.time, "monotonic", lambda: next(clock))

    class Trickle:
        headers: dict = {}

        def read1(self, n=-1):
            return b"x"

    import pytest

    with pytest.raises(TimeoutError, match="still downloading after 180s"):
        amfi_client.read_body(Trickle(), amfi_client.DAILY_DOWNLOAD_DEADLINE_SECONDS, "NAVAll.txt")


def test_a_single_isin_column_layout_still_works():
    """Some historical reports publish only one ISIN column; the list-of-indices
    handling must not require two."""
    text = """Open Ended Schemes ( Equity Scheme - Large Cap Fund )

Test Mutual Fund

Scheme Code;Scheme Name;ISIN;Net Asset Value;Date
111111;Test Fund - Direct Plan - Growth;INF000009;125.4321;01-Feb-2025
"""
    assert _isin_by_code(text)[111111] == "INF000009"


# AMFI's current eight-column layout, with the rows that matter for the not-yet-launched
# rule: a PGIM plan listed before launch (no ISIN, NAV 0), a segregated portfolio of
# written-off paper (no ISIN, NAV 0 -- its true value), a segregated portfolio with an
# ISIN, and an ordinary scheme.
PLACEHOLDER_ROWS = """Open Ended Schemes ( Debt Scheme - Money Market Fund )

Test Mutual Fund

Scheme Code;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date
152114;-;-;PGIM India Money Market Fund;Direct Plan;Direct Growth;0;17-Nov-2026
148432;-;-;UTI - Credit Risk Fund (Segregated - 07072020);;;0;14-Jul-2020
170001;INF000009;-;Test Fund (Segregated Portfolio 1);Direct Plan;Growth;0;17-Nov-2026
170002;INF000010;-;Test Money Market Fund;Direct Plan;Growth;1043.2100;17-Nov-2026
"""


def test_a_zero_nav_with_no_isin_is_skipped_as_not_yet_launched():
    codes = {meta["scheme_code"] for meta, _ in _parse(PLACEHOLDER_ROWS)}
    assert 152114 not in codes


def test_a_segregated_portfolio_keeps_its_zero_nav():
    navs = {nav["scheme_code"]: nav["nav"] for _, nav in _parse(PLACEHOLDER_ROWS)}
    assert navs[148432] == 0.0  # no ISIN, but named as segregated
    assert navs[170001] == 0.0  # has an ISIN


def test_an_ordinary_scheme_is_unaffected_by_the_placeholder_rule():
    navs = {nav["scheme_code"]: nav["nav"] for _, nav in _parse(PLACEHOLDER_ROWS)}
    assert navs[170002] == 1043.21


def test_a_days_history_is_one_request_for_every_scheme_type(monkeypatch):
    """No `tp`: every scheme type in one report, checked on 2026-11-23 to equal the three
    types' reports together. The same day at both ends: the smallest report AMFI serves."""
    import urllib.request

    urls = []

    def urlopen(req, context=None, timeout=None):
        urls.append(req.full_url)
        return _FakeResponse(_REPORT_HEAD + "Open Ended Schemes ( Equity Scheme - Large Cap Fund )\nA Mutual Fund\n" + _ROW_A
                             + "Close Ended Schemes ( Income )\nB Mutual Fund\n"
                             + "222222;Fund B;Regular;IDCW;INF2;-;11.5;24-Sep-2026\n")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    text = AmfiClient().download_history_day(datetime.date(2026, 9, 24))
    assert urls == ["https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx?frmdt=24-Sep-2026&todt=24-Sep-2026"]
    assert set(_by_code(text)) == {111111, 222222}


def test_a_failed_request_is_none_for_the_caller_to_retry(monkeypatch):
    """The client tries once; the NAV-history run (app/sync/nav_history.fetch_day) decides
    on retries, with its pause and budget."""
    import urllib.request

    def urlopen(req, context=None, timeout=None):
        raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert AmfiClient().download_history_day(datetime.date(2026, 9, 24)) is None


def test_amfis_no_data_page_is_an_empty_report_not_a_refusal(monkeypatch):
    """A day with nothing to report (a market holiday) gets a small page saying so,
    unlike the bare form AMFI serves when it refuses a report (seen 2026-11-22)."""
    from app import amfi_client

    no_data = "<html><body><form>View/Download NAV History</form> No data found on the basis of selected parameters for this report</body></html>"
    _serve_one(monkeypatch, _FakeResponse(no_data))
    body = AmfiClient().download_history_day(datetime.date(2006, 4, 1))
    assert body == amfi_client.EMPTY_HISTORY_REPORT
    assert _by_code(body) == {}

    _serve_one(monkeypatch, _FakeResponse("<html><body><form>View/Download NAV History</form></body></html>"))
    assert AmfiClient().download_history_day(datetime.date(2018, 1, 1)) is None


def test_amfis_answer_is_classified_report_first_then_no_data_then_refusal():
    """Each check applies to what it is for: the cut-off check to reports only. Until
    2026-11-23 it ran on every body, so an unframed "No data found" page without a closing
    newline read as a cut-off report and was dismissed before it was recognised."""
    from app import amfi_client
    from app.amfi_client import classify_history_body

    report = _REPORT_HEAD + _ROW_A
    assert classify_history_body(report, framed=False, what="t") == report
    assert classify_history_body(report + "222222;Fund B;Reg", framed=False, what="t") is None  # cut mid-row
    assert classify_history_body(report + "222222;Fund B;Reg", framed=True, what="t") is not None  # framing vouches
    no_data = "<html>View/Download NAV History No data found on the basis of selected parameters for this report</html>"
    assert classify_history_body(no_data, framed=False, what="t") == amfi_client.EMPTY_HISTORY_REPORT
    assert classify_history_body("<html><form>View/Download NAV History</form></html>", framed=True, what="t") is None
