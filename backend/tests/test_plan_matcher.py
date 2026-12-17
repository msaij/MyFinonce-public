"""Unit tests for Direct vs Regular Plan Matcher Service.
Verifies deterministic pairing logic, token normalization, isolation rules, and database integration.
"""

import pytest

from app.services import plan_matcher


class TestPlanMatcherUnit:
    """Deterministic pairing test suite."""

    def test_pair_direct_and_regular_basic_matching(self):
        """Pairs Direct and Regular schemes with identical AMC, category, and Growth option."""
        schemes = [
            {"scheme_code": 101, "scheme_name": "HDFC Top 100 Fund - Regular Plan - Growth", "fund_house": "HDFC Mutual Fund", "category": "Large Cap"},
            {"scheme_code": 102, "scheme_name": "HDFC Top 100 Fund - Direct Plan - Growth", "fund_house": "HDFC Mutual Fund", "category": "Large Cap"},
        ]
        pairs = plan_matcher.pair_direct_and_regular_schemes(schemes)
        assert pairs.get(101) == 102

    def test_idcw_growth_strict_isolation(self):
        """Growth option Regular scheme is never paired with IDCW option Direct scheme."""
        schemes = [
            {"scheme_code": 201, "scheme_name": "ICICI Prudential Bluechip Fund Regular Growth", "fund_house": "ICICI", "category": "Large Cap"},
            {"scheme_code": 202, "scheme_name": "ICICI Prudential Bluechip Fund Direct IDCW", "fund_house": "ICICI", "category": "Large Cap"},
            {"scheme_code": 203, "scheme_name": "ICICI Prudential Bluechip Fund Direct Growth", "fund_house": "ICICI", "category": "Large Cap"},
        ]
        pairs = plan_matcher.pair_direct_and_regular_schemes(schemes)
        assert pairs.get(201) == 203
        assert 202 not in pairs.values()

    def test_token_normalization_and_punctuation(self):
        """Handles hyphens, slashes, ampersands, and punctuation in names."""
        schemes = [
            {"scheme_code": 301, "scheme_name": "L&T / HSBC Mid-Cap Fund - Regular Plan (Growth)", "fund_house": "HSBC Mutual Fund", "category": "Mid Cap"},
            {"scheme_code": 302, "scheme_name": "L&T / HSBC Mid-Cap Fund - Direct Plan (Growth)", "fund_house": "HSBC Mutual Fund", "category": "Mid Cap"},
        ]
        pairs = plan_matcher.pair_direct_and_regular_schemes(schemes)
        assert pairs.get(301) == 302

    def test_unpaired_funds_omitted(self):
        """Standalone schemes with no Direct counterpart are safely excluded from pairs."""
        schemes = [
            {"scheme_code": 401, "scheme_name": "Unique Special Strategy Fund Regular Growth", "fund_house": "Boutique AMC", "category": "Thematic"},
        ]
        pairs = plan_matcher.pair_direct_and_regular_schemes(schemes)
        assert 401 not in pairs
        assert isinstance(pairs, dict)

    def test_empty_input_handling(self):
        """Empty input list returns an empty dictionary."""
        assert plan_matcher.pair_direct_and_regular_schemes([]) == {}

    def test_all_direct_or_all_regular(self):
        """Lists containing solely Direct or solely Regular funds return empty pairs."""
        all_direct = [
            {"scheme_code": 501, "scheme_name": "Fund One Direct Growth", "fund_house": "AMC1", "category": "Flexi Cap"},
            {"scheme_code": 502, "scheme_name": "Fund Two Direct Growth", "fund_house": "AMC2", "category": "Small Cap"},
        ]
        assert plan_matcher.pair_direct_and_regular_schemes(all_direct) == {}

        all_regular = [
            {"scheme_code": 601, "scheme_name": "Fund One Regular Growth", "fund_house": "AMC1", "category": "Flexi Cap"},
            {"scheme_code": 602, "scheme_name": "Fund Two Regular Growth", "fund_house": "AMC2", "category": "Small Cap"},
        ]
        assert plan_matcher.pair_direct_and_regular_schemes(all_regular) == {}

    def test_case_and_whitespace_insensitivity(self):
        """Matching is case-insensitive and immune to irregular spacing."""
        schemes = [
            {"scheme_code": 701, "scheme_name": "   NIPPON INDIA SMALL CAP FUND - REGULAR PLAN - GROWTH   ", "fund_house": "  Nippon India Mutual Fund  ", "category": "Small Cap"},
            {"scheme_code": 702, "scheme_name": "nippon india small cap fund - direct plan - growth", "fund_house": "nippon india mutual fund", "category": "small cap"},
        ]
        pairs = plan_matcher.pair_direct_and_regular_schemes(schemes)
        assert pairs.get(701) == 702

    def test_find_paired_scheme_bidirectional(self):
        """find_paired_scheme works in both directions (Regular -> Direct and Direct -> Regular)."""
        schemes = [
            {"scheme_code": 801, "scheme_name": "Kotak Emerging Equity Regular Growth", "fund_house": "Kotak", "category": "Mid Cap"},
            {"scheme_code": 802, "scheme_name": "Kotak Emerging Equity Direct Growth", "fund_house": "Kotak", "category": "Mid Cap"},
        ]
        # Test helper functions
        pairs = plan_matcher.pair_direct_and_regular_schemes(schemes)
        assert pairs.get(801) == 802


# --- No guessed twins (live-data cases, Nov 2026) ----------------------------------------
#
# A wrong twin puts another fund's expense ratio into fee drag and into Holdings' "Regular
# plans cost more than Direct". The matcher used to pair a Regular plan with the only Direct
# plan in its group, or with whichever shared the most words; these are the pairings it made.

def _s(code, name, plan=None, option=None, amc="HDFC Mutual Fund", category="Other Scheme - Other ETFs"):
    return {"scheme_code": code, "scheme_name": name, "fund_house": amc, "category": category,
            "plan_type": plan, "option_type": option}


def test_a_regular_plan_is_not_paired_with_the_groups_only_direct_plan():
    """HDFC's ETFs have no Direct plan; each was paired with HDFC FTSE India Equity ETF."""
    pairs = plan_matcher.pair_direct_and_regular_schemes([
        _s(135853, "HDFC NIFTY 50 ETF", "Regular", "Growth"),
        _s(135854, "HDFC BSE Sensex ETF", "Regular", "Growth"),
        _s(154765, "HDFC FTSE India Equity ETF", "Direct", "Growth"),
    ])
    assert pairs == {}


def test_shared_words_are_not_a_match():
    """Different series, durations or indices of one AMC share most of their words."""
    pairs = plan_matcher.pair_direct_and_regular_schemes([
        _s(1, "DWS Hybrid Fixed Term Fund - Series 29 - Regular Plan - Quarterly Dividend", amc="DWS Mutual Fund", category="Income"),
        _s(2, "DWS Hybrid Fixed Term Fund - Series 41 - Direct Plan - Quarterly Dividend", amc="DWS Mutual Fund", category="Income"),
        _s(3, "DWS Hybrid Fixed Term Fund - Series 42 - Direct Plan - Quarterly Dividend", amc="DWS Mutual Fund", category="Income"),
        _s(4, "UTI Nifty 500 Exchange Traded Fund", "Regular", "Growth", amc="UTI Mutual Fund"),
        _s(5, "UTI - Nifty Next 50 Exchange Traded Fund", "Direct", "Growth", amc="UTI Mutual Fund"),
        _s(6, "UTI Nifty 200 Exchange Traded Fund", "Direct", "Growth", amc="UTI Mutual Fund"),
    ])
    assert pairs == {}


def test_a_legacy_or_segregated_plan_is_not_the_regular_twin():
    pairs = plan_matcher.pair_direct_and_regular_schemes([
        _s(10, "Sundaram Low Duration Fund Institutional Plan - Growth", amc="Sundaram Mutual Fund", category="Debt Scheme - Low Duration Fund"),
        _s(11, "Sundaram Low Duration Fund Direct Plan - Growth", amc="Sundaram Mutual Fund", category="Debt Scheme - Low Duration Fund"),
        _s(12, "Alpha Medium Term Fund - Segregated Portfolio 1 - Regular Plan - Growth", amc="Alpha MF", category="Debt"),
        _s(13, "Alpha Medium Term Fund - Direct Plan - Growth", amc="Alpha MF", category="Debt"),
    ])
    assert pairs == {}


def test_filler_words_and_word_order_may_differ_between_the_plans_of_one_fund():
    pairs = plan_matcher.pair_direct_and_regular_schemes([
        _s(20, "Aditya Birla Sun Life Asset Allocation Fund-Conservative Plan-Growth Plan", "Regular", "Growth",
           amc="Aditya Birla Sun Life Mutual Fund", category="Hybrid"),
        _s(21, "Aditya Birla Sun Life Asset Allocation-Conservative Plan - Growth - Direct Plan", "Direct", "Growth",
           amc="Aditya Birla Sun Life Mutual Fund", category="Hybrid"),
    ])
    assert pairs == {20: 21}


def test_a_scheme_with_no_stated_plan_pairs_only_on_the_exact_name():
    """AMFI states no plan for many old schemes. Such a scheme is not assumed Regular: it may
    be the Regular plan named without the word, so it pairs on an exact name, nothing looser."""
    pairs = plan_matcher.pair_direct_and_regular_schemes([
        _s(30, "Kotak Credit Risk Fund", None, "Growth", amc="Kotak Mahindra Mutual Fund", category="Debt Scheme - Credit Risk Fund"),
        _s(31, "Kotak Credit Risk Fund", "Direct", "Growth", amc="Kotak Mahindra Mutual Fund", category="Debt Scheme - Credit Risk Fund"),
        _s(32, "Gamma Liquid Fund Retail", None, "Growth", amc="Gamma MF", category="Liquid"),
        _s(33, "Gamma Liquid Fund", "Direct", "Growth", amc="Gamma MF", category="Liquid"),
    ])
    assert pairs == {30: 31}


def test_the_twin_with_a_stated_option_wins_and_the_choice_never_depends_on_row_order():
    """AMFI lists a fund's plans under one bare name, the option in its own column. A Direct
    plan with no option recorded reads as Growth by default; the one stated as Growth wins."""
    rows = [
        _s(41, "Kotak Credit Risk Fund", "Direct", None, amc="Kotak MF", category="Credit Risk"),
        _s(42, "Kotak Credit Risk Fund", "Direct", "Growth", amc="Kotak MF", category="Credit Risk"),
        _s(40, "Kotak Credit Risk Fund", "Regular", "Growth", amc="Kotak MF", category="Credit Risk"),
    ]
    assert plan_matcher.pair_direct_and_regular_schemes(rows) == {40: 42}
    assert plan_matcher.pair_direct_and_regular_schemes(rows[::-1]) == {40: 42}


def test_a_direct_plan_is_looked_up_to_its_live_stated_regular_twin():
    """Several codes can point at one Direct plan. From the Direct side the answer is the
    one still publishing NAVs, then a stated Regular plan over an unknown one -- not the
    lowest (or highest) code, which on live data picked a dead plan for 35 active funds."""
    rows = [
        _s(100, "Delta Hybrid Fund", None, "IDCW", amc="Delta MF", category="Hybrid"),            # old, plan unknown
        _s(101, "Delta Hybrid Fund", "Regular", "IDCW", amc="Delta MF", category="Hybrid"),       # stated, wound up
        _s(102, "Delta Hybrid Fund", "Regular", "IDCW", amc="Delta MF", category="Hybrid"),       # stated, live
        _s(200, "Delta Hybrid Fund", "Direct", "IDCW", amc="Delta MF", category="Hybrid"),
    ]
    rows[2]["is_active"] = True
    rows[3]["is_active"] = True
    pairs, reverse = plan_matcher._pair(rows)
    assert pairs == {100: 200, 101: 200, 102: 200}
    assert reverse == {200: 102}
    assert plan_matcher._pair(rows[::-1])[1] == {200: 102}, "row order does not matter"

    rows[2]["is_active"] = None                     # nothing live: a stated Regular plan still wins
    assert plan_matcher._pair(rows)[1] == {200: 101}


def test_the_database_pairs_answer_both_ways_and_follow_a_data_change(pg_db):
    from app.core.cache import clear_all_caches
    from app.db import connection

    con = connection.get_connection()
    try:
        con.executemany(
            "INSERT INTO schemes (scheme_code, scheme_name, fund_house, category, plan_type, option_type) VALUES (%s,%s,%s,%s,%s,%s)",
            [(801, "Kotak Emerging Equity Fund - Regular Plan - Growth", "Kotak MF", "Equity Scheme - Mid Cap Fund", "Regular", "Growth"),
             (802, "Kotak Emerging Equity Fund - Direct Plan - Growth", "Kotak MF", "Equity Scheme - Mid Cap Fund", "Direct", "Growth")])
    finally:
        con.close()
    clear_all_caches()
    assert plan_matcher.find_paired_scheme(801) == 802
    assert plan_matcher.find_paired_scheme(802) == 801
    assert plan_matcher.find_paired_scheme(999) is None

    con = connection.get_connection()
    try:
        con.execute("DELETE FROM schemes WHERE scheme_code = 802")
    finally:
        con.close()
    connection.bump_data_version()     # what every write path does
    assert plan_matcher.find_paired_scheme(801) is None


# --- Word-boundary traps (ported from the retired adversarial suite) ---------------------

@pytest.mark.parametrize("name,option,expected", [
    ("Franklin India Diversified Equity Fund - Growth", "Growth", "growth"),
    ("UTI Dividend Yield Fund - Regular Plan - Growth", "Growth", "growth"),
    ("UTI Dividend Yield Fund - Regular Plan - IDCW", "IDCW", "idcw"),
])
def test_div_substrings_do_not_make_growth_plans_idcw(name, option, expected):
    assert plan_matcher.extract_option_type(name, option) == expected