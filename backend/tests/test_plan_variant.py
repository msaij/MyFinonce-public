"""Unclaimed, bonus and legacy plans (app/plan_variant.py): read from every column AMFI fills,
kept when the daily file's short name says nothing, and left out of every comparison.

The case behind it: AMFI lists Invesco India Liquid Fund's "Unclaimed Dividend Plan - Above 3
Years" (code 139390) in its daily file as just "Invesco India Liquid Fund", Direct Plan,
Growth, at a fixed NAV of 1000 -- a Direct Growth liquid fund returning 0% to every median.
"""

import datetime

import pytest

from app import amfi_client, amfi_sync, plan_variant
from app.db import connection
from app.db import queries as db


@pytest.mark.parametrize("texts, expected", [
    (("Invesco India Liquid Fund - Unclaimed Dividend Plan - Above 3 Years", "Direct Plan", "Growth"), "unclaimed"),
    (("quant Liquid Fund", "Direct Plan", "Unclaimed Redemption Investor Education Plan"), "unclaimed"),
    (("X Liquid Fund - Investor EducationPlan",), "unclaimed"),
    (("Nippon India Liquid Fund", "Regular Plan", "Bonus Option - Principal Units"), "bonus"),
    (("Aditya Birla Sun Life Liquid Fund-Retail Plan - Growth",), "legacy"),
    (("Canara Robeco Dynamic Term Fund - Institutional Plan",), "legacy"),
    # An unclaimed plan of a Retail plan is unclaimed money first.
    (("Y Fund - Retail Plan - Unclaimed IDCW Less than 3 years",), "unclaimed"),
    (("Axis Liquid Fund", "Direct Plan", "Growth"), None),
    # Words that merely contain the patterns are not them.
    (("Bonusworthy Fund", "Direct Plan", "Growth"), None),
    ((None, "", None), None),
])
def test_detect(texts, expected):
    assert plan_variant.detect(*texts) == expected


SAMPLES = [
    "Invesco India Liquid Fund - Unclaimed Dividend Plan - Above 3 Years",
    "quant Liquid Fund-Unclaimed Redemption Investor Education Plan",
    "X Fund - Investor EducationPlan",
    "Nippon India Fund - Bonus Option",
    "Bonusworthy Fund",
    "ABSL Liquid Fund-Retail Plan",
    "Retailer Fund",
    "Z Fund - INSTITUTIONAL Plan",
    "Axis Liquid Fund",
]


def test_the_sql_rules_match_the_python_ones(pg_db):
    """The migration labels stored names with SQL_RULES; they must agree with detect()."""
    con = connection.get_connection()
    try:
        for name in SAMPLES:
            sql_variant = next((v for v, rx in plan_variant.SQL_RULES
                                if con.execute("SELECT %s ~* %s", (name, rx)).fetchone()[0]), None)
            assert sql_variant == plan_variant.detect(name), name
    finally:
        con.close()


def test_the_parser_reads_the_variant_from_the_option_column():
    text = ("Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\n"
            "Open Ended Schemes(Debt Scheme - Liquid Fund)\n"
            "quant Mutual Fund\n"
            "148511;-;-;quant Liquid Fund;Direct Plan;Unclaimed Redemption Investor Education Plan;10;15-Dec-2025\n"
            "120837;INF966L01820;-;quant Liquid Fund;Direct Plan;Growth Option;43.4989;15-Dec-2025\n")
    metas = {m["scheme_code"]: m for m, _ in amfi_client.AmfiClient().parse_amfi_nav_lines(text)}
    assert metas[148511]["plan_variant"] == "unclaimed"
    assert metas[120837]["plan_variant"] is None


@pytest.fixture()
def db_con(pg_db):
    db.init_db()
    yield


def _meta(code, name, variant, plan="Direct", option="Growth"):
    return {"scheme_code": code, "scheme_name": name, "fund_house": "Invesco Mutual Fund",
            "category": "Debt Scheme - Liquid Fund", "plan_type": plan, "option_type": option,
            "isin": None, "isin_reinvestment": None, "plan_variant": variant}


def _variant(code):
    con = connection.get_connection()
    try:
        return con.execute("SELECT plan_variant FROM schemes WHERE scheme_code = %s", (code,)).fetchone()[0]
    finally:
        con.close()


def test_history_labels_and_the_daily_file_does_not_unlabel(db_con):
    day = datetime.date(2026, 11, 20)
    amfi_sync._merge_amfi_payload(
        {139390: _meta(139390, "Invesco India Liquid Fund - Unclaimed Dividend Plan - Above 3 Years", "unclaimed")},
        [(139390, day, 1000.0)], label="history", historical=True, reinvestment_clears=False)
    assert _variant(139390) == "unclaimed"
    # Today's file: the fund's base name, Direct Plan, Growth -- silence about the variant.
    amfi_sync._merge_amfi_payload(
        {139390: _meta(139390, "Invesco India Liquid Fund", None)},
        [(139390, day + datetime.timedelta(days=3), 1000.0)], label="daily")
    assert _variant(139390) == "unclaimed"


def test_variants_are_labelled_and_left_out_of_comparisons(db_con):
    start = datetime.date(2026, 10, 1)
    days = [start + datetime.timedelta(days=i) for i in range(53)]
    funds = {
        120537: (_meta(120537, "Invesco India Liquid Fund", None), lambda i: 3900.0 * (1 + 0.00018) ** i),
        139390: (_meta(139390, "Invesco India Liquid Fund", "unclaimed"), lambda i: 1000.0),
    }
    amfi_sync._merge_amfi_payload({c: m for c, (m, _) in funds.items()},
                                  [(c, d, f(i)) for c, (_, f) in funds.items() for i, d in enumerate(days)],
                                  label="test")
    db.refresh_summary_table()
    con = connection.get_connection()
    try:
        rows = dict(con.execute("SELECT scheme_code, scheme_name FROM summary_table").fetchall())
    finally:
        con.close()
    assert rows[120537] == "Invesco India Liquid Fund"
    assert rows[139390] == "Invesco India Liquid Fund - Unclaimed plan"

    screened = db.get_screener_dataframe(limit=100)
    assert set(screened["scheme_code"]) == {120537}
    # The full fund list still finds it, under its label.
    from app.db import fund_list
    listed = {f["scheme_code"]: f["scheme_name"] for f in fund_list.all_funds.__wrapped__()}
    assert listed[139390] == "Invesco India Liquid Fund - Unclaimed plan"


def test_the_audit_flags_a_frozen_nav_the_labels_missed(db_con):
    from app import data_audit
    start = datetime.date(2026, 10, 1)
    days = [start + datetime.timedelta(days=i) for i in range(40)]
    amfi_sync._merge_amfi_payload(
        {1: _meta(1, "Missed Unclaimed Fund", None), 2: _meta(2, "Labelled Unclaimed Fund", "unclaimed"),
         3: _meta(3, "Moving Fund", None)},
        [(c, d, 1000.0 if c != 3 else 1000.0 + i) for c in (1, 2, 3) for i, d in enumerate(days)], label="test")
    db.refresh_summary_table()
    con = connection.get_connection()
    try:
        result = data_audit._check_frozen_nav(con, data_audit._Ctx(con))
    finally:
        con.close()
    assert result["count"] == 1
    assert [s["scheme_code"] for s in result["samples"]] == [1]
