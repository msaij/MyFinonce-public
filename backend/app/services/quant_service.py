"""Quantitative MF Analysis page's composition layer -- ported from
fetcher/pages/4_Quantitative_MF_Analysis.py's page code. Composes
prepare_fund_timeseries + compute_risk_adjusted_metrics +
get_synthetic_category_benchmark + compute_benchmark_relative_metrics +
compute_rolling_metrics into one response, and builds the actual Plotly
figures server-side with plotly.graph_objects -- per the migration plan's
charting philosophy ("reuse the Python, don't reimplement in JS"). The
frontend just renders each figure's JSON as-is via PlotlyChart.

The page's verdict is the fund's standing among its peer group, read from the
same ranked market the Overview shows (peer_standing), so the two pages cannot
disagree about a fund. It replaced a separate quadrant measured against a
category average, with a hardcoded 15% volatility when that was missing.
"""

import datetime
from typing import Any, Dict, Optional

import pandas as pd
import plotly.graph_objects as go

from app import quant_analytics
from app.classification import classify, is_equity_oriented, is_idcw
from app.db import queries as db
from app.services import market
from app.services.leaders import classify_quadrant


def _num(v: Any) -> Optional[float]:
    return None if v is None or pd.isna(v) else float(v)


def peer_standing(scheme_code: int, start_date: datetime.date, end_date: datetime.date) -> Optional[Dict[str, Any]]:
    """The fund's row in the Overview's ranked market for this window: its return against its
    peer group's median, its volatility against theirs, and the quadrant those two give.
    None when the fund is not ranked at all (no NAVs across the window). Inside the row,
    the peer figures are None for a group under five funds and for an IDCW plan, which is
    never ranked: its NAV falls by every payout."""
    try:
        ranked = market.ranked_market(start_date, end_date)
    except Exception:  # noqa: BLE001 -- the rest of the analysis does not depend on the ranking
        return None
    if ranked.empty or "scheme_code" not in ranked.columns:
        return None
    hit = ranked[ranked["scheme_code"] == scheme_code]
    if hit.empty:
        return None
    row = hit.iloc[0]
    alpha, vol_gap = _num(row.get("cat_alpha_pct")), _num(row.get("vol_vs_peers_pct"))
    peers = _num(row.get("peer_count"))
    quartile = _num(row.get("quartile"))
    return {
        "peer_group": row.get("peer_group") if isinstance(row.get("peer_group"), str) else None,
        "peer_count": int(peers) if peers is not None else None,
        "period_return_pct": _num(row.get("period_return_pct")),
        "peer_median_return_pct": _num(row.get("cat_median_return")),
        "return_vs_peers_pp": alpha,
        "vol_vs_peers_pct": vol_gap,
        "quartile": int(quartile) if quartile is not None else None,
        "peer_percentile": _num(row.get("peer_percentile")),
        "quadrant": classify_quadrant(alpha, vol_gap) if alpha is not None and vol_gap is not None else None,
    }


def plan_facts(profile: Dict[str, Any]) -> Dict[str, Any]:
    """What the page needs to know about the plan being analysed before it trusts the numbers.

    is_idcw: every NAV-based figure counts a payout as a loss, so the page warns and points
    at growth_twin_code, the same fund and plan with the Growth option.
    factors_apply: the factor model is built from Indian equity indices and categories, so
    on a debt, liquid or gold fund it explains nothing and is not shown."""
    name, option, plan = profile.get("scheme_name"), profile.get("option_type"), profile.get("plan_type")
    category, broad = profile.get("category"), profile.get("broad_category")
    idcw = is_idcw(option, name)
    twin: Optional[int] = None
    if idcw and name:
        for s in db.get_schemes_for_dropdown(search_term=name, limit=50):
            if (s.get("scheme_code") != profile.get("scheme_code")
                    and str(s.get("scheme_name") or "").strip().lower() == str(name).strip().lower()
                    and s.get("plan_type") == plan and s.get("option_type") == "Growth"
                    and not is_idcw(s.get("option_type"), s.get("scheme_name"))):
                twin = int(s["scheme_code"])
                break
    return {
        "is_idcw": idcw,
        "growth_twin_code": twin,
        "asset_class": classify(category, broad, name),
        "factors_apply": is_equity_oriented(category, broad, name),
    }


def _fig(fig: go.Figure) -> dict:
    # to_plotly_json() (not to_dict()) guarantees a JSON-safe {data, layout} dict --
    # it recursively converts numpy arrays/scalars to plain lists/Python types, which
    # to_dict() does not reliably do. This is the exact method the migration plan names
    # for this reuse-Python-figures-as-is pattern.
    return fig.to_plotly_json()


def _dates(series: pd.Series) -> list:
    """Converts a pandas datetime Series to plain "YYYY-MM-DD" strings for use as a
    Plotly trace's x values. Necessary, not cosmetic: passing the Series (or its
    .values) directly leaves a raw numpy datetime64 ndarray inside the trace, and
    fig.to_plotly_json() does NOT convert that to something json.dumps()-safe (it
    reliably converts plain numeric arrays, but not datetime64 ones) -- confirmed by
    a real TypeError: Object of type ndarray is not JSON serializable at the API
    boundary before this helper was introduced. Plotly.js accepts ISO date strings
    for a date-type axis identically to native Date objects, so this costs nothing
    on the frontend."""
    return pd.to_datetime(series).dt.strftime("%Y-%m-%d").tolist()


def _cumulative_return_figure(df_fund: pd.DataFrame, fund_name: str, df_bench: pd.DataFrame, bench_label: str) -> dict:
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=_dates(df_fund["nav_date"]), y=df_fund["cum_return"] * 100.0, mode="lines", name=fund_name,
        line=dict(color="#2563EB", width=2.5), hovertemplate="%{fullData.name}: <b>%{y:.2f}%</b><extra></extra>",
    ))
    if not df_bench.empty:
        b = df_bench.copy()
        b["cum_return_pct"] = (b["nav"] / b["nav"].iloc[0] - 1.0) * 100.0
        fig.add_trace(go.Scatter(
            x=_dates(b["nav_date"]), y=b["cum_return_pct"], mode="lines", name=bench_label,
            line=dict(color="#059669", width=2, dash="dash"), hovertemplate="%{fullData.name}: <b>%{y:.2f}%</b><extra></extra>",
        ))
    fig.add_hline(y=0.0, line_dash="dot", line_color="#475569")
    fig.update_layout(
        template="plotly_white", font=dict(color="#0F172A"),
        xaxis_title="Date", yaxis_title="Cumulative Return (%)", yaxis=dict(ticksuffix="%"),
        hovermode="x unified", hoversort="value descending", xaxis=dict(hoverformat="%d-%b-%Y"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        margin=dict(l=10, r=10, t=20, b=10), height=340,
    )
    return _fig(fig)


def _drawdown_figure(df_fund: pd.DataFrame) -> dict:
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=_dates(df_fund["nav_date"]), y=df_fund["drawdown_pct"], mode="lines", name="Drawdown (%)", fill="tozeroy",
        line=dict(color="#EF4444", width=1.5), fillcolor="rgba(239, 68, 68, 0.25)",
        hovertemplate="<b>%{y:.4f}%</b><extra></extra>",
    ))
    fig.update_layout(
        template="plotly_white", font=dict(color="#0F172A"),
        xaxis_title="Date", yaxis_title="Drawdown (%)", yaxis=dict(ticksuffix="%", zeroline=True, zerolinecolor="black"),
        hovermode="x unified", hoversort="value descending", xaxis=dict(hoverformat="%d-%b-%Y"), margin=dict(l=10, r=10, t=20, b=10), height=380,
    )
    return _fig(fig)


def _capture_figure(up_cap: float, dn_cap: float, capture_ratio) -> dict:
    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=["Up-Market Capture"], y=[up_cap], marker_color="#059669",
        text=[f"{up_cap:.2f}%"], textposition="outside", textfont=dict(color="#0F172A", size=11),
        name="Up-Market Capture"
    ))
    fig.add_trace(go.Bar(
        x=["Down-Market Capture"], y=[dn_cap], marker_color="#DC2626",
        text=[f"{dn_cap:.2f}%"], textposition="outside", textfont=dict(color="#0F172A", size=11),
        name="Down-Market Capture"
    ))
    fig.add_hline(y=100.0, line_dash="dash", line_color="#475569", annotation_text="Benchmark Parity (100%)", annotation_font=dict(color="#0F172A", size=11))
    fig.update_layout(template="plotly_white", font=dict(color="#0F172A"), showlegend=False, height=330, margin=dict(l=10, r=10, t=20, b=10), yaxis_title="Capture %")
    return _fig(fig)


def _rolling_figure(df_roll: pd.DataFrame, column: str, title_y: str, color: str, hover_fmt: str, zero_line: bool = False) -> dict:
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=_dates(df_roll["nav_date"]), y=df_roll[column], mode="lines", line=dict(color=color, width=2), hovertemplate=hover_fmt))
    if zero_line:
        fig.add_hline(y=0, line_dash="dash", line_color="#475569")
    fig.update_layout(template="plotly_white", font=dict(color="#0F172A"), yaxis_title=title_y, hovermode="x unified", hoversort="value descending", xaxis=dict(hoverformat="%d-%b-%Y"), height=360, margin=dict(l=10, r=10, t=20, b=10))
    return _fig(fig)


def get_quant_analysis(
    scheme_code: int,
    start_date: datetime.date,
    end_date: datetime.date,
    bench_mode: str = "Category Benchmark (Synthesized Peer Average)",
    custom_peer_code: Optional[int] = None,
    risk_free_rate_pct: float = 6.50,
) -> Dict[str, Any]:
    profile, df_hist_raw = db.get_scheme_profile(scheme_code)
    if not profile or df_hist_raw.empty:
        return {"error": "Selected scheme has no recorded NAV history. Please select another scheme or run backfill."}

    rf_annual = risk_free_rate_pct / 100.0
    df_fund, cov_fund = quant_analytics.prepare_fund_timeseries(df_hist_raw, start_date, end_date, risk_free_rate_ann=rf_annual)
    if df_fund.empty or not cov_fund.get("has_data", False):
        return {"error": "No NAV records found for this scheme within the selected date window. Please expand your date range."}

    q_metrics = quant_analytics.compute_risk_adjusted_metrics(df_fund, risk_free_rate_ann=rf_annual)
    if not q_metrics:
        # compute_risk_adjusted_metrics returns {} for fewer than 3 valid daily-return rows --
        # a real possibility (has_data above only guarantees >=1 NAV row, not >=3) that would
        # otherwise reach the frontend as a "metrics" object missing every expected key.
        return {"error": "Not enough trading days in the selected window to compute risk metrics (minimum 3 required). Please expand your date range."}

    # --- Benchmark selection (mirrors the original page's 3 modes exactly) ---
    df_bench = pd.DataFrame()
    bench_label = "Benchmark"
    bench_unavailable_reason = None

    if bench_mode == "Category Benchmark (Synthesized Peer Average)":
        cat_name = profile.get("category", "")
        bench_label = f"Category Avg ({cat_name})"
        df_bench = quant_analytics.get_synthetic_category_benchmark(
            cat_name, start_date=start_date, end_date=end_date, exclude_scheme_code=scheme_code
        )
        if df_bench.empty:
            bench_unavailable_reason = f"No category-peer NAV data was available to build a synthesized benchmark for {cat_name or 'this category'} in the selected window."

    elif bench_mode == "Nifty 50 Index Fund Proxy":
        bench_label = "Nifty 50 Index Fund"
        nifty_candidates = db.get_schemes_for_dropdown(search_term="nifty 50 index", limit=50)
        nifty_direct_growth = [
            s for s in nifty_candidates
            if s["plan_type"] == "Direct" and s["option_type"] == "Growth" and "nifty 50" in s["scheme_name"].lower()
        ]
        nifty_code = nifty_direct_growth[0]["scheme_code"] if nifty_direct_growth else (nifty_candidates[0]["scheme_code"] if nifty_candidates else None)
        if nifty_code is None:
            bench_unavailable_reason = "No Nifty 50 index fund was found in the local database to use as a proxy."
        else:
            _, df_b_raw = db.get_scheme_profile(nifty_code)
            if not df_b_raw.empty:
                df_bench, _ = quant_analytics.prepare_fund_timeseries(df_b_raw, start_date, end_date, risk_free_rate_ann=rf_annual)
            if df_bench.empty:
                bench_unavailable_reason = "The Nifty 50 index fund found has no NAV data in the selected window."

    elif bench_mode == "Custom Peer Mutual Fund" and custom_peer_code:
        peer_profile, df_b_raw = db.get_scheme_profile(custom_peer_code)
        bench_label = (peer_profile.get("display_name") or peer_profile["scheme_name"]) if peer_profile else "Custom Peer"
        if not df_b_raw.empty:
            df_bench, _ = quant_analytics.prepare_fund_timeseries(df_b_raw, start_date, end_date, risk_free_rate_ann=rf_annual)
        if df_bench.empty:
            bench_unavailable_reason = "The selected peer fund has no NAV data in the selected window."

    b_metrics = quant_analytics.compute_benchmark_relative_metrics(df_fund, df_bench, risk_free_rate_ann=rf_annual)
    if not b_metrics and not bench_unavailable_reason:
        bench_unavailable_reason = "Fewer than 5 trading days overlap between this fund and the benchmark in the selected window."

    # Gross alpha: Net alpha + dated official TER, only when TER is officially sourced.
    ter_raw = profile.get("expense_ratio")
    ter_pct = float(ter_raw) if ter_raw is not None and not pd.isna(ter_raw) else None
    ter_is_official = profile.get("ter_status") == "official"
    alpha_val = b_metrics.get("alpha_annualized_pct") if b_metrics else None
    gross_alpha_pct = (alpha_val + ter_pct) if (alpha_val is not None and ter_is_official and ter_pct is not None) else None

    # --- Rolling metrics (30-day, falling back to 10-day if too little history) ---
    df_roll = df_fund.dropna(subset=["rolling_vol_ann"]).copy() if "rolling_vol_ann" in df_fund.columns else pd.DataFrame()
    roll_window = 30
    if df_roll.empty:
        roll_window = 10
        df_roll = quant_analytics.compute_rolling_metrics(df_fund, window=roll_window, risk_free_rate_ann=rf_annual)

    figures = {
        # The app-wide label, so a chart legend names the exact plan/option being plotted
        # rather than the base name every variant of the fund shares.
        "cumulative_return": _cumulative_return_figure(
            df_fund, profile.get("display_name") or profile["scheme_name"], df_bench, bench_label),
        "drawdown": _drawdown_figure(df_fund),
        "capture": _capture_figure(b_metrics.get("up_market_capture_pct", 100.0), b_metrics.get("down_market_capture_pct", 100.0), b_metrics.get("capture_ratio", "-")) if b_metrics else None,
        "rolling_volatility": _rolling_figure(df_roll, "rolling_vol_ann", "Annualized Volatility (%)", "#2563EB", "<b>%{y:.4f}%</b><extra></extra>") if not df_roll.empty and len(df_roll) >= 2 else None,
    }

    return {
        "profile": profile,
        "coverage": {
            "n_trading_days": cov_fund["n_trading_days"],
            "actual_start": cov_fund["actual_start"],
            "actual_end": cov_fund["actual_end"],
            "is_partial": cov_fund.get("is_partial", False),
            "requested_days": cov_fund.get("requested_days"),
        },
        "metrics": q_metrics,
        "benchmark": {
            "label": bench_label,
            "available": bool(b_metrics),
            "unavailable_reason": bench_unavailable_reason,
            "metrics": b_metrics or None,
        },
        "gross_alpha_pct": gross_alpha_pct,
        "rolling_window": roll_window,
        "peer_standing": peer_standing(scheme_code, start_date, end_date),
        "plan": plan_facts(profile),
        "figures": figures,
    }
