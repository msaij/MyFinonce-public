"""
Unit and numerical precision tests for Macroeconomic Crisis Replay & Stress Testing
(backend/app/stress_testing.py).

Verifies:
  - Parametric factor shock simulations and rupee wealth impact calculations
  - Historical crisis replay against COVID March 2020, Rate Hike 2022, and Volatility 2024
  - Drawdown duration, peak/trough detection, and recovery tracking
  - Downside beta calculation on negative benchmark return days
  - Inactive fund graceful degradation
  - Plotly figure generation
"""

import math
import numpy as np
import pandas as pd
import pytest

from app.stress_testing import (
    evaluate_historical_stress_scenarios,
    simulate_factor_shocks,
    generate_stress_figure,
    HISTORICAL_SCENARIOS,
)

# A replay with no benchmark passed reads the Nifty 50 index fund from the database. Without
# a fresh test database these tests read whatever tables the previous test left -- and failed
# with UndefinedTable when run on their own.
pytestmark = pytest.mark.usefixtures("pg_db")


class TestParametricFactorShockSimulation:
    """Verifies linear factor shock model: Delta P = sum(beta_k * Delta F_k)."""

    def test_factor_shocks_decimal_inputs_exact_precision(self):
        betas = {"market": 1.20, "size": 0.40, "value": -0.25, "momentum": 0.10}
        shocks = {"market": -0.15, "size": -0.05, "value": 0.02, "momentum": -0.08}
        initial_capital = 100000.0

        # Expected:
        # market: 1.20 * -15% = -18.0%
        # size: 0.40 * -5% = -2.0%
        # value: -0.25 * +2% = -0.5%
        # momentum: 0.10 * -8% = -0.8%
        # Total: -21.3%
        # Rupee impact: -21,300.0, Projected: 78,700.0
        res = simulate_factor_shocks(betas, shocks, initial_capital=initial_capital)

        assert math.isclose(res["total_return_impact_pct"], -21.30, abs_tol=1e-3)
        assert math.isclose(res["factor_impacts_pct"]["market"], -18.00, abs_tol=1e-3)
        assert math.isclose(res["factor_impacts_pct"]["size"], -2.00, abs_tol=1e-3)
        assert math.isclose(res["factor_impacts_pct"]["value"], -0.50, abs_tol=1e-3)
        assert math.isclose(res["factor_impacts_pct"]["momentum"], -0.80, abs_tol=1e-3)

        assert math.isclose(res["rupee_impact"], -21300.0, abs_tol=1e-2)
        assert math.isclose(res["projected_capital"], 78700.0, abs_tol=1e-2)

    def test_factor_shocks_percentage_inputs_match_decimal(self):
        betas = {"market": 1.0, "size": 0.5}
        shocks_pct = {"market": -10.0, "size": -4.0}
        shocks_dec = {"market": -0.10, "size": -0.04}

        res_pct = simulate_factor_shocks(betas, shocks_pct)
        res_dec = simulate_factor_shocks(betas, shocks_dec)

        assert math.isclose(res_pct["total_return_impact_pct"], res_dec["total_return_impact_pct"], abs_tol=1e-4)
        assert math.isclose(res_pct["rupee_impact"], res_dec["rupee_impact"], abs_tol=1e-2)

    def test_factor_shocks_unaffected_when_no_matching_factors(self):
        betas = {"market": 1.0}
        shocks = {"unknown_factor": 0.5}
        res = simulate_factor_shocks(betas, shocks)

        assert res["total_return_impact_pct"] == 0.0
        assert res["rupee_impact"] == 0.0
        assert res["projected_capital"] == 100000.0


class TestHistoricalCrisisReplayScenarios:
    """Verifies historical scenario window slicing, peak/trough, and recovery metrics."""

    def test_scenario_definitions_complete(self):
        scenario_ids = [sc["id"] for sc in HISTORICAL_SCENARIOS]
        assert "covid_march_2020" in scenario_ids
        assert "rate_hike_2022" in scenario_ids
        assert "volatility_spike_2024" in scenario_ids

    def test_historical_replay_recovered_fund(self):
        """Constructs a fund that experiences a known 35% drawdown in COVID crash and recovers."""
        dates = pd.date_range("2020-01-01", "2021-03-31", freq="D")
        # Peak at 100 on 2020-02-19
        # Trough at 65 on 2020-03-23
        # Recovery at 100 on 2020-11-10
        nav_dict = {}
        for d in dates:
            d_str = d.strftime("%Y-%m-%d")
            if d_str < "2020-02-19":
                nav_dict[d] = 95.0 + 5.0 * (d - dates[0]).days / 49.0  # reaches 100
            elif d_str == "2020-02-19":
                nav_dict[d] = 100.0
            elif d_str < "2020-03-23":
                drop_days = (d - pd.to_datetime("2020-02-19")).days
                nav_dict[d] = 100.0 - (35.0 * drop_days / 33.0)
            elif d_str == "2020-03-23":
                nav_dict[d] = 65.0
            elif d_str < "2020-11-10":
                rec_days = (d - pd.to_datetime("2020-03-23")).days
                nav_dict[d] = 65.0 + (35.0 * rec_days / 232.0)
            else:
                nav_dict[d] = 102.0

        df_fund = pd.DataFrame({"nav_date": list(nav_dict.keys()), "nav": list(nav_dict.values())})
        res = evaluate_historical_stress_scenarios(999999, df_hist=df_fund)

        covid = res.get("covid_march_2020")
        assert covid is not None
        assert covid["available"] is True
        assert math.isclose(covid["max_drawdown_pct"], -35.0, abs_tol=0.2)
        assert covid["trough_date"] == "2020-03-23"
        assert covid["recovered"] is True
        assert covid["recovery_date"] == "2020-11-10"
        assert covid["recovery_duration_days"] == 232
        assert covid["drawdown_duration_days"] == 33

    def test_historical_replay_unrecovered_fund(self):
        """Constructs a fund that drops during the 2022 rate hike and remains below peak."""
        dates = pd.date_range("2021-12-01", "2023-12-31", freq="D")
        navs = []
        for d in dates:
            d_str = d.strftime("%Y-%m-%d")
            if d_str <= "2022-01-17":
                navs.append(100.0)
            else:
                navs.append(85.0)  # permanently depressed at -15%

        df_fund = pd.DataFrame({"nav_date": dates, "nav": navs})
        res = evaluate_historical_stress_scenarios(999999, df_hist=df_fund)

        rate_hike = res.get("rate_hike_2022")
        assert rate_hike is not None
        assert rate_hike["available"] is True
        assert math.isclose(rate_hike["max_drawdown_pct"], -15.0, abs_tol=0.1)
        assert rate_hike["recovered"] is False
        assert rate_hike["recovery_date"] is None
        assert rate_hike["recovery_duration_days"] is None

    def test_inactive_fund_scenario_reporting(self):
        """Fund launched in 2023 has no data for 2020 COVID crash; must report unavailable gracefully."""
        dates = pd.date_range("2023-01-01", "2024-06-01", freq="D")
        df_fund = pd.DataFrame({"nav_date": dates, "nav": np.linspace(10, 15, len(dates))})

        res = evaluate_historical_stress_scenarios(888888, df_hist=df_fund)
        covid = res.get("covid_march_2020")

        assert covid is not None
        assert covid["available"] is False
        assert "not active" in covid.get("reason", "").lower()

    def test_generate_stress_figure_structure(self):
        scenarios = [
            {"name": "COVID", "max_drawdown_pct": -34.5, "benchmark_drawdown_pct": -38.2},
            {"name": "Rate Hike", "max_drawdown_pct": -15.2, "benchmark_drawdown_pct": -17.4},
        ]
        fig = generate_stress_figure(scenarios, "Mirae Asset Large Cap")
        assert "data" in fig
        assert len(fig["data"]) == 2  # Fund and Benchmark traces
        assert "layout" in fig


def _steady(start="2019-06-01", end="2021-06-01", daily=0.0002):
    dates = pd.date_range(start, end, freq="D")
    return pd.DataFrame({"nav_date": dates, "nav": 100.0 * (1 + daily) ** np.arange(len(dates))})


def test_a_benchmark_that_did_not_fall_is_not_replaced_by_the_nifty():
    """A liquid-fund peer blend never dipped in March 2020. Its 0.00% used to be swapped for
    the scenario's hard-coded Nifty 50 figure, so Holdings showed the benchmark falling 38%."""
    covid = evaluate_historical_stress_scenarios(1, df_hist=_steady(), benchmark_series=_steady())["covid_march_2020"]
    assert covid["available"] and covid["benchmark_drawdown_pct"] == 0.0
    assert covid["excess_drawdown_pct"] == 0.0


def test_the_nifty_stands_in_only_when_no_benchmark_is_passed():
    """No benchmark passed: the Nifty 50 index fund's own NAVs, or failing those the
    scenario's recorded Nifty fall -- either way a Nifty-sized fall, never missing."""
    covid = evaluate_historical_stress_scenarios(1, df_hist=_steady())["covid_march_2020"]
    assert covid["benchmark_drawdown_pct"] is not None and covid["benchmark_drawdown_pct"] < -30


def test_a_passed_benchmark_without_data_for_the_window_is_unknown_not_the_nifty():
    covid = evaluate_historical_stress_scenarios(1, df_hist=_steady(),
                                                 benchmark_series=_steady("2021-01-01", "2021-06-01"))["covid_march_2020"]
    assert covid["benchmark_drawdown_pct"] is None and covid["excess_drawdown_pct"] is None


def test_a_window_the_fund_missed_reports_nothing_and_still_charts():
    """Not a green 0.00% "Zero DD": the fund has no drawdown for a crisis it never saw."""
    res = evaluate_historical_stress_scenarios(1, df_hist=_steady("2023-01-01", "2024-12-31"))
    covid = res["covid_march_2020"]
    assert covid["available"] is False
    assert covid["max_drawdown_pct"] is None and covid["benchmark_drawdown_pct"] is None
    assert "data" in generate_stress_figure(res["scenarios"], "Young Fund")


# --- Messy NAV input (ported from the retired adversarial suite) ------------------------

def _crisis_frame(dates, drop_pct, from_date):
    return pd.DataFrame({"nav_date": dates, "nav": [100.0 - (drop_pct if d >= pd.Timestamp(from_date) else 0.0) for d in dates]})


def test_duplicate_nav_dates_do_not_break_replay():
    dates = pd.date_range("2020-01-01", "2021-01-01", freq="D").tolist() + [pd.Timestamp("2020-03-23")] * 2
    covid = evaluate_historical_stress_scenarios(1, df_hist=_crisis_frame(dates, 15.0, "2020-03-01"))["covid_march_2020"]
    assert covid["available"] and math.isclose(covid["max_drawdown_pct"], -15.0, abs_tol=1e-2)


def test_unsorted_nav_dates_are_sorted_before_replay():
    dates = pd.date_range("2020-01-01", "2021-01-01", freq="D").tolist()
    np.random.default_rng(12).shuffle(dates)
    covid = evaluate_historical_stress_scenarios(1, df_hist=_crisis_frame(dates, 25.0, "2020-03-20"))["covid_march_2020"]
    assert covid["available"] and covid["trough_date"] == "2020-03-20"
    assert math.isclose(covid["max_drawdown_pct"], -25.0, abs_tol=1e-2)


def test_all_nan_crisis_window_is_reported_unavailable():
    dates = pd.date_range("2020-01-01", "2021-01-01", freq="D")
    df = pd.DataFrame({"nav_date": dates, "nav": 100.0})
    df.loc[(df["nav_date"] >= "2020-02-15") & (df["nav_date"] <= "2020-04-15"), "nav"] = None
    assert evaluate_historical_stress_scenarios(1, df_hist=df)["covid_march_2020"]["available"] is False

def test_a_fund_that_rises_through_the_crisis_still_shows_its_dip():
    """Liquid, debt and arbitrage funds rise through a crisis with a dip inside it. The trough
    was the window's LOWEST NAV -- its first day, for such a fund -- so peak and trough were
    the same day and the dip read 0.00% (arbitrage fund 130773: -0.04% for a 0.64% fall)."""
    import pandas as pd
    from app import stress_testing as st

    dates = pd.date_range("2020-01-01", "2020-06-30", freq="D")
    nav = [100 + 0.02 * i for i in range(len(dates))]
    dip_at = list(dates).index(pd.Timestamp("2020-03-20"))
    for j in range(5):                     # a 0.6% dip around 20 March, then the climb resumes
        nav[dip_at + j] = nav[dip_at - 1] * (1 - 0.006 * (1 - abs(j - 2) / 3))
    res = st.evaluate_historical_stress_scenarios(pd.DataFrame({"nav_date": dates, "nav": nav}))
    covid = next(s for s in res["scenarios"] if s["id"] == "covid_march_2020")
    assert covid["max_drawdown_pct"] == pytest.approx(-0.6, abs=0.01)
    assert covid["trough_date"] == "2020-03-22"


def test_a_crash_is_measured_from_its_high_before_the_window():
    import pandas as pd
    from app import stress_testing as st

    dates = pd.date_range("2020-01-01", "2020-06-30", freq="D")
    # Peaks on 10 Feb (before the window opens on the 15th), falls 30% to 23 March, recovers.
    peak, trough = pd.Timestamp("2020-02-10"), pd.Timestamp("2020-03-23")
    nav = [100 + 10 * min(1, (d - dates[0]).days / 40) if d <= peak else
           (110 - 33 * (d - peak).days / (trough - peak).days if d <= trough else 77 + 0.3 * (d - trough).days)
           for d in dates]
    covid = next(s for s in st.evaluate_historical_stress_scenarios(pd.DataFrame({"nav_date": dates, "nav": nav}))["scenarios"]
                 if s["id"] == "covid_march_2020")
    assert covid["max_drawdown_pct"] == pytest.approx(-30.0, abs=0.01)
    assert covid["peak_date"] == "2020-02-10" and covid["trough_date"] == "2020-03-23"
