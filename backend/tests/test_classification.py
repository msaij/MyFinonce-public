"""app.classification.classify: which asset class a scheme's money is in."""

import pytest

from app.classification import classify

ETF = ("Other Scheme - Other ETFs", "Other / Index / ETF")
INDEX = ("Other Scheme - Index Funds", "Other / Index / ETF")


@pytest.mark.parametrize("category, broad, name, expected", [
    # "PSU" alone is an equity index: 27 such funds read as Debt while bare "psu" meant debt.
    (*ETF, "Kotak Nifty PSU Bank ETF", "Equity"),
    (*ETF, "Nippon India ETF Nifty PSU Bank BeES", "Equity"),
    (*INDEX, "Groww Nifty India Railways PSU Index Fund", "Equity"),
    (*INDEX, "kotak BSE PSU Index Fund", "Equity"),
    # PSU debt says so.
    (*ETF, "Nippon India ETF Nifty PSU Bond Plus SDL", "Debt"),
    (*INDEX, "Axis Nifty Banking & PSU Debt Index Fund", "Debt"),
    (*INDEX, "Edelweiss Banking and PSU Debt Index Fund", "Debt"),
    (*ETF, "Bharat Bond ETF - April 2030", "Debt"),
    (*ETF, "Nippon India ETF Nifty 50 BeES", "Equity"),
])
def test_an_index_fund_or_etf_goes_by_what_it_tracks(category, broad, name, expected):
    assert classify(category, broad, name) == expected
