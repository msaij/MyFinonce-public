"""The TER portal's whole-month export (excel=true), and the checks that decide whether it can
be used at all.

The fixtures are AMFI's own files, not hand-made ones: the Nov 2026 export cut down to its
first 250 disclosures and the notes under them (every other part of the file byte for byte),
and page 1 of the JSON API from the same morning, its row count set to 250 to match. Each
negative test changes one thing about the real file and expects the export to be refused --
a refused export means the month is fetched page by page, never that bad rows are stored.
"""

import datetime
import io
import json
import pathlib
import re
import zipfile
from unittest.mock import patch

import pytest

from app.amfi_ter_client import AmfiTerClient, ExportRejected, canonical_row

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "ter"
EXPORT = (FIXTURES / "ter_export_11-2026_first250.xlsx").read_bytes()
PAGE1 = json.loads((FIXTURES / "ter_page1_11-2026.json").read_text())
MONTH = "11-2026"
TODAY = datetime.date(2026, 11, 22)


def _rezip(body, sheet=None, workbook=None, extra=None):
    """The export with its sheet or workbook XML rewritten by the given functions."""
    src = zipfile.ZipFile(io.BytesIO(body))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as w:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml" and sheet:
                data = sheet(data.decode("utf-8")).encode("utf-8")
            if info.filename == "xl/workbook.xml" and workbook:
                data = workbook(data.decode("utf-8")).encode("utf-8")
            w.writestr(info.filename, data)
        for name, data in (extra or {}).items():
            w.writestr(name, data)
    return out.getvalue()


def _parse(body=EXPORT):
    return AmfiTerClient._parse_export(body, MONTH, today=TODAY)


def _cell(sheet, ref):
    return re.search(rf'<c r="{ref}"[^>]*>.*?</c>', sheet, flags=re.S).group(0)


class TestReadingTheRealExport:
    def test_every_disclosure_is_read_and_the_notes_are_not(self):
        rows = _parse()
        assert len(rows) == 250
        assert all(r["Month"] == MONTH for r in rows)

    def test_rows_come_out_exactly_as_the_json_api_gives_them(self):
        """Same fields, same values: what lets everything after the download stay unchanged."""
        rows = _parse()
        exported = {canonical_row(r) for r in rows}
        for api_row in PAGE1["data"]:
            assert canonical_row(api_row) in exported
            assert set(api_row) - {"TER_Year", "MF_ID"} <= set(rows[0]), "every field parse_row reads"

    def test_parse_row_reads_an_exported_row_and_its_api_twin_identically(self):
        rows = {canonical_row(r): r for r in _parse()}
        for api_row in PAGE1["data"]:
            assert AmfiTerClient.parse_row(rows[canonical_row(api_row)]) == AmfiTerClient.parse_row(api_row)

    def test_day_numbers_become_the_right_calendar_dates(self):
        """46327 is 1 Nov 2026 in Excel's 1900 date system; the API says the same."""
        first = _parse()[0]
        assert first["TER_Date"].startswith("2026-11-01")
        assert PAGE1["data"][0]["TER_Date"].startswith("2026-11-01")


class TestRefusingAFileThatIsNotRight:
    def test_a_cut_off_download(self):
        with pytest.raises(ExportRejected, match="not a readable spreadsheet"):
            _parse(EXPORT[: len(EXPORT) // 2])

    def test_a_renamed_column(self):
        body = _rezip(EXPORT, sheet=lambda s: s.replace("Regular Plan - Total TER (%)", "Regular Plan - TER (%)", 1))
        with pytest.raises(ExportRejected, match="columns are not the expected ones"):
            _parse(body)

    def test_an_extra_column(self):
        body = _rezip(EXPORT, sheet=lambda s: s.replace(
            "</row>", '<c r="P1" t="str"><v>New column</v></c></row>', 1))
        with pytest.raises(ExportRejected, match="beyond column"):
            _parse(body)

    def test_the_1904_date_system(self):
        body = _rezip(EXPORT, workbook=lambda w: w.replace("<workbookPr ", '<workbookPr date1904="1" ', 1))
        with pytest.raises(ExportRejected, match="1904"):
            _parse(body)

    def test_a_second_sheet(self):
        body = _rezip(EXPORT, extra={"xl/worksheets/sheet2.xml": "<worksheet/>"})
        with pytest.raises(ExportRejected, match="sheets"):
            _parse(body)

    def test_a_date_outside_the_month(self):
        body = _rezip(EXPORT, sheet=lambda s: s.replace(_cell(s, "E2"),
                                                        _cell(s, "E2").replace("<v>46327</v>", "<v>46326</v>"), 1))
        with pytest.raises(ExportRejected, match="outside 11-2026"):
            _parse(body)

    def test_a_date_after_today(self):
        with pytest.raises(ExportRejected, match="after today"):
            AmfiTerClient._parse_export(EXPORT, MONTH, today=datetime.date(2026, 11, 3))

    def test_a_number_that_is_not_one(self):
        body = _rezip(EXPORT, sheet=lambda s: s.replace(_cell(s, "F2"), '<c r="F2" t="str"><v>n/a</v></c>', 1))
        with pytest.raises(ExportRejected, match="non-number"):
            _parse(body)

    def test_an_error_cell(self):
        body = _rezip(EXPORT, sheet=lambda s: s.replace(_cell(s, "F2"), '<c r="F2" t="e"><v>#REF!</v></c>', 1))
        with pytest.raises(ExportRejected, match="type 'e'"):
            _parse(body)

    def test_a_disclosure_below_the_notes(self):
        def move_row_2_to_the_end(s):
            row2 = re.search(r'<row r="2".*?</row>', s, flags=re.S).group(0)
            moved = re.sub(r'r="([A-Z]+)2"', r'r="\g<1>999"', row2.replace('<row r="2"', '<row r="999"'))
            return s.replace(row2, "", 1).replace("</sheetData>", moved + "</sheetData>")
        with pytest.raises(ExportRejected, match="below its notes"):
            _parse(_rezip(EXPORT, sheet=move_row_2_to_the_end))

    def test_a_note_row_carrying_values(self):
        def dirty_note(s):
            return s.replace("</sheetData>", '<row r="998"><c r="A998" t="str"><v>Note</v></c>'
                                             '<c r="F998"><v>1.5</v></c></row></sheetData>')
        with pytest.raises(ExportRejected, match="neither a disclosure nor a note"):
            _parse(_rezip(EXPORT, sheet=dirty_note))


def test_an_empty_cell_is_placed_by_its_reference_not_its_position():
    """A spreadsheet leaves empty cells out. Counted by position, every value after the gap
    would slide one column left: the brokerage cost read as the transaction cost, and so on."""
    body = _rezip(EXPORT, sheet=lambda s: s.replace(_cell(s, "G2"), "", 1))
    row = _parse(body)[0]
    original = _parse()[0]
    assert row["R_BrokerageCost"] is None
    for field in ("R_BER", "R_TransactionCost", "R_StatutoryLevies", "R_TER", "D_TER"):
        assert row[field] == original[field]


class TestRepeatedSchemeDays:
    """AMFI's own data repeats a few scheme-days (HDFC Arbitrage Fund twice on 1 May 2026).
    Refusing the export for it sent the month page by page, where the same repeats arrive."""

    def test_an_exact_repeat_is_kept_once(self):
        rows = _parse()
        settled, note = AmfiTerClient._settle_repeats(rows + [dict(rows[0])])
        assert len(settled) == 250 and "1 repeated row(s) kept once" in note

    def test_a_scheme_day_with_two_different_figures_is_left_out(self):
        rows = _parse()
        other = {**rows[0], "R_TER": "9.99"}
        settled, note = AmfiTerClient._settle_repeats(rows + [other])
        assert len(settled) == 249
        assert canonical_row(rows[0]) not in {canonical_row(r) for r in settled}
        assert "1 scheme-day(s) with conflicting figures left out" in note

    def test_widespread_conflicts_are_a_broken_file(self):
        rows = _parse()
        others = [{**r, "R_TER": "9.99"} for r in rows[:30]]
        with pytest.raises(ExportRejected, match="conflicting figures for 30"):
            AmfiTerClient._settle_repeats(rows + others)

    def test_a_clean_export_needs_no_note(self):
        settled, note = AmfiTerClient._settle_repeats(_parse())
        assert len(settled) == 250 and note is None

    def test_the_row_count_is_checked_with_the_repeats_as_amfi_sent_them(self):
        """The API counts the repeated rows too, so they are settled only after the check."""
        client = AmfiTerClient(retry_cooldown_seconds=0)
        def twice(s):
            row2 = re.search(r'<row r="2".*?</row>', s, flags=re.S).group(0)
            return s.replace(row2, row2 + row2, 1)
        repeated = _rezip(EXPORT, sheet=twice)
        page1 = {**PAGE1, "meta": {**PAGE1["meta"], "total": 251}}
        with patch.object(client, "_fetch_page", return_value=page1), \
             patch.object(client, "_download_export", return_value=repeated):
            rows = list(client.fetch_month(MONTH))
        assert client.month_source[MONTH] == "export", client.export_rejections.get(MONTH)
        assert len(rows) == 250 and "1 repeated row(s) kept once" in client.export_notes[MONTH]


class TestCheckingTheExportAgainstTheApi:
    def test_the_real_pair_passes(self):
        AmfiTerClient._verify_export(_parse(), PAGE1)

    def test_a_short_export_is_refused(self):
        with pytest.raises(ExportRejected, match="249 rows, the API says 250"):
            AmfiTerClient._verify_export(_parse()[:-1], PAGE1)

    def test_a_misread_column_is_refused_even_with_the_right_count(self):
        """The case a row count cannot catch: every row present, one figure in the wrong place."""
        rows = _parse()
        for r in rows:
            r["R_TER"], r["R_BER"] = r["R_BER"], r["R_TER"]
        with pytest.raises(ExportRejected, match="not in the export as the API gives them"):
            AmfiTerClient._verify_export(rows, PAGE1)

    def test_dates_a_day_out_are_refused(self):
        rows = _parse()
        for r in rows:
            day = datetime.date.fromisoformat(r["TER_Date"][:10]) + datetime.timedelta(days=1)
            r["TER_Date"] = f"{day.isoformat()}T00:00:00.000Z"
        with pytest.raises(ExportRejected, match="not in the export"):
            AmfiTerClient._verify_export(rows, PAGE1)

    def test_no_row_count_to_check_against_is_a_refusal(self):
        page = {**PAGE1, "meta": {"pageCount": 3}}
        with pytest.raises(ExportRejected, match="no row count"):
            AmfiTerClient._verify_export(_parse(), page)


class TestFetchMonthUsesTheExportOnlyWhenItIsVerified:
    def _client(self):
        return AmfiTerClient(retry_cooldown_seconds=0)

    def test_a_verified_export_is_the_whole_month_and_no_page_beyond_1_is_fetched(self):
        client = self._client()
        with patch.object(client, "_fetch_page", return_value=PAGE1) as pages, \
             patch.object(client, "_download_export", return_value=EXPORT):
            rows = list(client.fetch_month(MONTH))
        assert len(rows) == 250
        assert pages.call_count == 1, "page 1 only, to check the export against"
        assert client.month_source[MONTH] == "export"
        assert client.month_is_clean(MONTH)

    def test_a_refused_export_falls_back_to_the_pages(self):
        client = self._client()
        short = _rezip(EXPORT, sheet=lambda s: re.sub(r'<row r="250".*?</row>', "", s, flags=re.S))

        def page(month, n, **_):
            return PAGE1 if n == 1 else {"data": [{"id": n}], "meta": PAGE1["meta"]}

        with patch.object(client, "_fetch_page", side_effect=page), \
             patch.object(client, "_download_export", return_value=short):
            rows = list(client.fetch_month(MONTH))
        assert client.month_source[MONTH] == "pages"
        assert "249 rows, the API says 250" in client.export_rejections[MONTH]
        assert len(rows) == 100 + 2, "page 1's rows, then pages 2 and 3, and nothing from the export"

    def test_a_failed_download_falls_back_to_the_pages(self):
        client = self._client()

        def page(month, n, **_):
            return PAGE1 if n == 1 else {"data": [{"id": n}], "meta": PAGE1["meta"]}

        with patch.object(client, "_fetch_page", side_effect=page), \
             patch("app.amfi_ter_client.EXPORT_RETRY_PAUSE_SECONDS", 0), \
             patch.object(client, "_download_export", side_effect=TimeoutError("still downloading")) as download:
            rows = list(client.fetch_month(MONTH))
        assert download.call_count == 2, "tried once more before paging"
        assert client.month_source[MONTH] == "pages" and len(rows) == 102
        assert "could not be downloaded" in client.export_rejections[MONTH]

    def test_a_download_cut_off_once_is_tried_again_before_paging(self):
        """A PC going to sleep cut 08-2019's export off mid-transfer (2026-11-22), and the
        month went to ~500 pages."""
        client = self._client()
        with patch.object(client, "_fetch_page", return_value=PAGE1) as pages, \
             patch("app.amfi_ter_client.EXPORT_RETRY_PAUSE_SECONDS", 0), \
             patch.object(client, "_download_export", side_effect=[OSError("IncompleteRead(0 bytes read)"), EXPORT]):
            rows = list(client.fetch_month(MONTH))
        assert client.month_source[MONTH] == "export" and len(rows) == 250
        assert pages.call_count == 1

    def test_the_export_can_be_switched_off(self):
        client = AmfiTerClient(retry_cooldown_seconds=0, use_export=False)

        def page(month, n, **_):
            return PAGE1 if n == 1 else {"data": [{"id": n}], "meta": PAGE1["meta"]}

        with patch.object(client, "_fetch_page", side_effect=page), \
             patch.object(client, "_download_export") as download:
            list(client.fetch_month(MONTH))
        download.assert_not_called()


class TestTheRegulation52_6ALayout:
    """Months before April 2026 come in the older layout: same columns in the same order, named
    after Regulation 52(6A), with the API naming them R_BaseTER, R_6A_B, R_6A_C, R_GST."""

    OLD_KEYS = {"R_BER": "R_BaseTER", "R_BrokerageCost": "R_6A_B", "R_TransactionCost": "R_6A_C",
                "R_StatutoryLevies": "R_GST", "D_BER": "D_BaseTER", "D_BrokerageCost": "D_6A_B",
                "D_TransactionCost": "D_6A_C", "D_StatutoryLevies": "D_GST"}

    def _old_export(self):
        from app.amfi_ter_client import EXPORT_COLUMNS, EXPORT_COLUMNS_52_6A

        def rename(s):
            for (new, _), (old, _) in zip(EXPORT_COLUMNS[5:], EXPORT_COLUMNS_52_6A[5:]):
                s = s.replace(f"<v>{new}</v>", f"<v>{old}</v>", 1)
            return s
        return _rezip(EXPORT, sheet=rename)

    def _old_api_row(self, row):
        return {self.OLD_KEYS.get(k, k): v for k, v in row.items()}

    def test_an_old_layout_export_is_read_under_its_own_names(self):
        rows = _parse(self._old_export())
        assert len(rows) == 250
        assert "R_BaseTER" in rows[0] and "R_BER" not in rows[0]

    def test_it_is_checked_against_old_style_api_rows_field_by_field(self):
        rows = _parse(self._old_export())
        page = {**PAGE1, "data": [self._old_api_row(r) for r in PAGE1["data"]]}
        AmfiTerClient._verify_export(rows, page)

    def test_parse_row_reads_both_layouts_to_the_same_figures(self):
        new_rows = {canonical_row(r): r for r in _parse()}
        for old in _parse(self._old_export())[:20]:
            twin = new_rows[canonical_row(old)]
            assert AmfiTerClient.parse_row(old) == AmfiTerClient.parse_row(twin)

    def test_a_header_mixing_the_two_layouts_is_refused(self):
        from app.amfi_ter_client import EXPORT_COLUMNS, EXPORT_COLUMNS_52_6A
        body = _rezip(EXPORT, sheet=lambda s: s.replace(f"<v>{EXPORT_COLUMNS[5][0]}</v>",
                                                         f"<v>{EXPORT_COLUMNS_52_6A[5][0]}</v>", 1))
        with pytest.raises(ExportRejected, match="columns are not the expected ones"):
            _parse(body)
