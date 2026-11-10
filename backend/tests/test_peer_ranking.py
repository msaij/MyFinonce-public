"""Peer groups (classification.peer_group, tracked_index) and the shared ranking
(peer_ranking). Pure: no database rows are read."""

import numpy as np
import pandas as pd
import pytest

from app.classification import peer_group, tracked_index
from app.peer_ranking import MIN_PEERS, peer_alpha, percent_rank_among_peers, rank_against_peers


@pytest.mark.parametrize("name,expected", [
    ("Motilal Oswal Nifty Midcap 150 Index Fund - Direct Plan - Growth", "Nifty Midcap 150"),
    ("Nippon India ETF Nifty 50 BeES", "Nifty 50"),
    ("HDFC NIFTY 50 Index Fund - Direct Plan", "Nifty 50"),
    ("UTI Nifty50 Equal Weight Index Fund - Direct Plan - Growth", "Nifty 50 Equal Weight"),
    ("UTI Nifty 50 Equal Weight Index Fund", "Nifty 50 Equal Weight"),
    ("SBI S&P BSE Sensex ETF", "BSE Sensex"),
    ("ICICI Prudential BSE Sensex Index Fund", "BSE Sensex"),
    ("Nippon India ETF Nifty Next 50 Junior BeES", "Nifty Next 50"),
    ("ICICI Prudential Nifty Smallcap250 Index Fund", "Nifty Smallcap 250"),
    ("Motilal Oswal Nifty Smallcap 250 Index Fund", "Nifty Smallcap 250"),
    ("Edelweiss Nifty Large Midcap 250 Index Fund", "Nifty LargeMidcap 250"),
    ("Nippon India ETF Gold BeES", "Gold"),
    ("Kotak Gold Fund - Direct Plan - Growth", "Gold"),
    ("Quantum Gold Savings Fund", "Gold"),
    ("Aditya Birla Sun Life Silver ETF Fund of Fund", "Silver"),
    ("Mirae Asset NYSE FANG+ ETF", "NYSE FANG+"),
    ("Motilal Oswal S&P 500 Index Fund", "S&P 500"),
    # One index, however the feeder spells it.
    ("Motilal Oswal Nasdaq 100 Fund of Fund", "Nasdaq 100"),
    ("Axis NASDAQ 100 US Specific Equity Passive FOF", "Nasdaq 100"),
    ("Navi NASDAQ100 US Specific Equity Passive FOF", "Nasdaq 100"),
    ("Invesco India - Invesco EQQQ NASDAQ-100 ETF Fund of Fund", "Nasdaq 100"),
    # A gold-mining fund owns miners, not gold.
    ("DSP World Gold Mining Overseas Equity Omni FoF", None),
    # "Markets" is not the month of March.
    ("Nippon India Nifty Capital Markets Index Fund", "Nifty Capital Markets"),
    # "Growth" inside an index name is not AMFI's option suffix.
    ("Some AMC Nifty Growth Sectors 15 Index Fund", "Nifty Growth Sectors 15"),
    # A target-maturity debt index keeps its maturity: 2030 and 2031 are not peers.
    ("Bharat Bond ETF - April 2030", "Bharat Bond 2030"),
    ("Edelweiss Bharat Bond FoF - April 2031", "Bharat Bond 2031"),
    ("Kotak Nifty SDL Apr 2027 Top 12 Equal Weight Index Fund", "Nifty SDL Apr 2027 Top 12 Equal Weight"),
    ("Axis CRISIL IBX Gilt June 2027 Index Fund", "CRISIL IBX Gilt Jun 2027"),
    ("Bandhan CRISIL-IBX Gilt June 2027 Index Fund", "CRISIL IBX Gilt Jun 2027"),
    ("Axis Large Cap Fund - Direct Plan - Growth", None),
    (None, None),
])
def test_tracked_index_reads_one_name_for_every_spelling_of_an_index(name, expected):
    assert tracked_index(name) == expected


@pytest.mark.parametrize("category,name,expected", [
    # Diversified categories keep their SEBI category.
    ("Equity Scheme - Large Cap Fund", "Axis Large Cap Fund", "Large Cap Fund"),
    ("Debt Scheme - Short Duration Fund", "Aditya Birla Sun Life Short Term Fund", "Short Term Fund"),
    (None, "Anything", None),
    # Sectoral/ Thematic by theme.
    ("Equity Scheme - Sectoral/ Thematic", "SBI Healthcare Opportunities Fund - Direct Plan", "Thematic: Healthcare & Pharma"),
    ("Equity Scheme - Sectoral/ Thematic", "HSBC Financial Services fund", "Thematic: Banking & Financial Services"),
    ("Equity Scheme - Sectoral/ Thematic", "Axis Services Opportunities Fund", "Thematic: Services & Exports"),
    ("Equity Scheme - Sectoral/ Thematic", "ICICI Prudential Housing Opportunities Fund", "Thematic: Housing"),
    ("Equity Scheme - Sectoral/ Thematic", "DSP India T.I.G.E.R. Fund", "Thematic: Infrastructure"),
    ("Equity Scheme - Sectoral/ Thematic", "Axis Quant Fund", "Thematic: Quant & Factor"),
    ("Equity Scheme - Sectoral/ Thematic", "Kotak Active Momentum Fund", "Thematic: Momentum"),
    # The AMC brand is never read as a theme: "Bank of India" is not banking, "quant" the
    # fund house is not the quant style.
    ("Equity Scheme - Sectoral/ Thematic", "Bank of India Consumption Fund", "Thematic: Consumption"),
    ("Equity Scheme - Sectoral/ Thematic", "quant Healthcare Fund", "Thematic: Healthcare & Pharma"),
    ("Equity Scheme - Sectoral/ Thematic", "Nippon India Japan Equity Fund", "International: Japan"),
    # Nothing recognisable: the SEBI category, never an invented group.
    ("Equity Scheme - Sectoral/ Thematic", "Edelweiss Recently Listed IPO Fund", "Sectoral/ Thematic"),
    # Trackers by index, whatever wrapper they come in.
    ("Other Scheme - Index Funds", "HDFC Nifty 50 Index Fund", "Tracks Nifty 50"),
    ("Other Scheme - Other ETFs", "SBI Nifty 50 ETF", "Tracks Nifty 50"),
    ("Other Scheme - Index Funds", "Motilal Oswal Nifty Smallcap 250 Index Fund", "Tracks Nifty Smallcap 250"),
    # Fund of funds by index, region or kind.
    ("Other Scheme - FoF Overseas", "Motilal Oswal Nasdaq 100 Fund of Fund", "Tracks Nasdaq 100"),
    ("Other Scheme - FoF Overseas", "Franklin U. S. Opportunities Equity Active Fund of Funds", "International: US"),
    # What it holds before where: a US Treasury FoF is no peer of US equity funds.
    ("Other Scheme - FoF Overseas", "Aditya Birla Sun Life US Treasury 1-3 Year Bond ETFs Passive FOF", "International: Debt"),
    ("Other Scheme - FoF Overseas", "Kotak International REIT Overseas Equity Active FOF", "International: Real Estate & REITs"),
    ("Other Scheme - FoF Overseas", "DSP World Mining Overseas Equity Omni FoF", "International: Mining, Metals & Energy"),
    ("Other Scheme - FoF Overseas", "DSP World Gold Mining Overseas Equity Omni FoF", "International: Mining, Metals & Energy"),
    ("Other Scheme - FoF Overseas", "Edelweiss US Technology Equity Fund of Fund", "International: Technology & Innovation"),
    # "Ex Japan" and "Ex US" name the market left out.
    ("Other Scheme - FoF Overseas", "HSBC Asia Pacific (Ex Japan) Dividend Yield Fund", "International: Asia"),
    ("Other Scheme - FoF Overseas", "Motilal Oswal Developed Market Ex US ETFs Overseas Equity Passive FOF", "International: Global"),
    ("Other Scheme - FoF Domestic", "Axis Income Plus Arbitrage Omni FOF", "FoF: Income Plus Arbitrage"),
    ("Other Scheme - FoF Domestic", "Bandhan Multi-Asset Passive FOF", "FoF: Multi Asset"),
    ("Other Scheme - FoF Domestic", "Some AMC All Seasons Bond Fund", "FoF Domestic"),
])
def test_peer_group_refines_only_the_catch_all_categories(category, name, expected):
    assert peer_group(category, name) == expected


def _funds(index_name, returns, vols=None, plan="Direct"):
    return [{"scheme_name": f"AMC{i} {index_name} Index Fund", "category": "Other Scheme - Index Funds",
             "asset_class": "Equity", "plan_key": plan, "period_return_pct": r,
             "annualized_vol_pct": (vols or [10.0] * len(returns))[i]} for i, r in enumerate(returns)]


def test_trackers_of_different_indices_are_never_ranked_against_each_other():
    """A small-cap index fund used to "beat its peers" whenever small caps beat large caps:
    its peers were Nifty 50 funds. Each index is its own group now."""
    df = pd.DataFrame(_funds("Nifty 50", [10.0, 10.1, 10.2, 10.3, 10.4])
                      + _funds("Nifty Smallcap 250", [20.0, 21.0, 22.0, 23.0, 24.0]))
    out = rank_against_peers(df)
    large, small = out.iloc[:5], out.iloc[5:]
    assert set(large["peer_group"]) == {"Tracks Nifty 50"} and set(small["peer_group"]) == {"Tracks Nifty Smallcap 250"}
    assert (out["peer_count"] == 5).all()
    assert large["cat_median_return"].tolist() == pytest.approx([10.2] * 5)
    assert small["cat_median_return"].tolist() == pytest.approx([22.0] * 5)
    # The best small-cap tracker is 2 pp ahead of small-cap trackers, not ~14 pp ahead of
    # Nifty 50 funds.
    assert small.iloc[4]["cat_alpha_pct"] == pytest.approx(2.0)
    assert small.iloc[4]["peer_rank"] == 1 and small.iloc[4]["quartile"] == 1
    assert large.iloc[0]["peer_rank"] == 5 and large.iloc[0]["peer_percentile"] == pytest.approx(0.0)


def test_a_group_below_the_minimum_is_not_ranked():
    df = pd.DataFrame(_funds("Nifty India Defence", [5.0, 6.0, 7.0]))
    out = rank_against_peers(df)
    assert MIN_PEERS == 5
    assert (out["peer_count"] == 3).all()
    assert out["cat_alpha_pct"].isna().all() and out["quartile"].isna().all() and out["cat_median_return"].isna().all()
    assert out["peer_median_vol"].isna().all()


def test_direct_and_regular_are_separate_peer_groups():
    df = pd.DataFrame(_funds("Nifty 50", [10.0] * 5) + _funds("Nifty 50", [9.0] * 5, plan="Regular"))
    out = rank_against_peers(df)
    assert out.groupby("plan_key")["cat_median_return"].first().to_dict() == pytest.approx({"Direct": 10.0, "Regular": 9.0})


def test_volatility_is_judged_against_the_same_peers():
    df = pd.DataFrame(_funds("Nifty 50", [10.0] * 5, vols=[8.0, 9.0, 10.0, 11.0, 12.0]))
    out = rank_against_peers(df)
    assert out["peer_median_vol"].tolist() == pytest.approx([10.0] * 5)
    assert out.iloc[0]["vol_vs_peers_pct"] == pytest.approx(-20.0)


def test_peer_alpha_uses_the_same_groups():
    pool = pd.DataFrame(_funds("Nifty 50", [10.0, 11.0, 12.0, 13.0, 14.0]) + _funds("Nifty Bank", [1.0, 2.0, 3.0]))
    pool = pool.rename(columns={"period_return_pct": "return_1y_pct"})
    alpha = peer_alpha(pool, "return_1y_pct", pd.Series(["Direct"] * len(pool)))
    assert alpha.iloc[:5].tolist() == pytest.approx([-2.0, -1.0, 0.0, 1.0, 2.0])
    assert alpha.iloc[5:].isna().all(), "three Nifty Bank trackers are too few to rank"


def test_percent_rank_matches_postgres_and_uses_the_same_groups():
    """What Holdings' bottom-quarter alert and the scheme dossier rank on. percent_rank():
    (rank - 1) / (n - 1), ties at the lower place, 0 for a group of one."""
    pool = pd.DataFrame(_funds("Nifty 50", [1.0, 2.0, 2.0, 4.0, 5.0]) + _funds("Nifty Bank", [9.0]))
    out = percent_rank_among_peers(pool, "period_return_pct", pd.Series(["Direct"] * len(pool)))
    assert out["percent_rank"].tolist() == pytest.approx([0.0, 0.25, 0.25, 0.75, 1.0, 0.0])
    assert out["peers"].tolist() == [5, 5, 5, 5, 5, 1]


def test_a_caller_supplied_peer_group_is_kept():
    df = pd.DataFrame(_funds("Nifty 50", [1.0, 2.0, 3.0, 4.0, 5.0]))
    df["peer_group"] = "Given"
    assert set(rank_against_peers(df)["peer_group"]) == {"Given"}
    assert np.isfinite(rank_against_peers(df)["cat_alpha_pct"]).all()
