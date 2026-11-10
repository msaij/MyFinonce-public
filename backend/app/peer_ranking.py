"""Ranking a fund against its peers: the one implementation behind Leaders, the risk-reward
quadrant, the headline tiles and the fund-house scorecard.

Lifted out of db/queries.py, which held two copies of it (get_advanced_leaders_dataframe and
_peer_alpha) and is under a refactor freeze. Pure pandas on a frame the caller has already
loaded, so it is tested without a database.

Peers are the same ASSET CLASS, the same PEER GROUP (classification.peer_group: the SEBI
category, made finer for index funds, ETFs, fund of funds and sectoral/thematic funds) and
the same PLAN. Direct is compared with Direct: a Regular plan trails its own Direct twin by
the distributor commission, which is a cost, not skill.
"""

from __future__ import annotations

from typing import List

import numpy as np
import pandas as pd

from app.classification import peer_group

#: Fewer peers than this and "the category median" is one or two other funds: an alpha or a
#: quartile against them is noise, so neither is reported.
MIN_PEERS = 5

#: The columns a peer is matched on, besides the plan.
PEER_KEY = ["asset_class", "peer_group"]


def with_peer_group(df: pd.DataFrame) -> pd.DataFrame:
    """`df` with its `peer_group` column, derived from `category` and `scheme_name` unless the
    caller already set it. A scheme with no category keeps no group (NaN), as before."""
    if "peer_group" not in df.columns:
        df["peer_group"] = [peer_group(c, n) for c, n in zip(df["category"], df["scheme_name"])]
    return df


def rank_against_peers(df: pd.DataFrame) -> pd.DataFrame:
    """Adds, in place, each fund's standing among its peers over the window:

    peer_count, cat_median_return, peer_rank (1 = best), cat_alpha_pct (return minus the peer
    median, in pp), quartile (1 = top quarter), peer_percentile (100 = best), peer_median_vol,
    vol_vs_peers_pct and return_to_risk.

    Needs asset_class, category, scheme_name, plan_key, period_return_pct and
    annualized_vol_pct. Below MIN_PEERS no median, alpha, quartile or percentile is given."""
    df = with_peer_group(df)
    keys: List[str] = [*PEER_KEY, "plan_key"]
    group = df.groupby(keys, dropna=False)["period_return_pct"]
    df["peer_count"] = group.transform("count").astype(int)
    df["cat_median_return"] = group.transform("median").round(4)
    df["peer_rank"] = group.rank(ascending=False, method="min").astype(int)
    thin = df["peer_count"] < MIN_PEERS
    df["cat_alpha_pct"] = (df["period_return_pct"] - df["cat_median_return"]).round(4).where(~thin)
    df.loc[thin, "cat_median_return"] = np.nan
    # 1 = top quarter. From the rank, so ties share a quartile instead of being split by row order.
    df["quartile"] = np.ceil(df["peer_rank"] * 4.0 / df["peer_count"]).clip(1, 4).where(~thin)
    # Share of peers this fund beat: 100 = best of its group.
    df["peer_percentile"] = (100.0 * (df["peer_count"] - df["peer_rank"]) / (df["peer_count"] - 1).clip(lower=1)).round(1).where(~thin)
    # Risk judged the same way as return: against the fund's own peers. A liquid fund at 0.5%
    # volatility is not "calm" next to a small-cap fund at 18% -- it is calm or not next to
    # other liquid funds. Compared across the whole market, volatility just sorted funds by
    # asset class (241 of 242 liquid funds came out "low risk").
    vol_group = df.groupby(keys, dropna=False)["annualized_vol_pct"]
    df["peer_median_vol"] = vol_group.transform("median").where(~thin).round(4)
    df["vol_vs_peers_pct"] = ((df["annualized_vol_pct"] / df["peer_median_vol"].where(df["peer_median_vol"] > 0) - 1.0)
                              * 100.0).round(2)
    df["return_to_risk"] = np.where(df["annualized_vol_pct"] > 0.01,
                                    (df["period_return_pct"] / df["annualized_vol_pct"]).round(4), np.nan)
    return df


def percent_rank_among_peers(df: pd.DataFrame, column: str, plan: pd.Series) -> pd.DataFrame:
    """Each row's place among its peers on `column`, as Postgres percent_rank() gives it: 0 =
    the worst, 1 = the best, ties sharing the lower place, 0 for a group of one. Returns
    `percent_rank` and `peers` (the group's size), aligned with `df`. Rows whose `column` is
    missing must be dropped by the caller: they are neither ranked nor counted."""
    df = with_peer_group(df)
    grp = df.groupby([df["asset_class"], df["peer_group"], plan], dropna=False)[column]
    n = grp.transform("count")
    rank = grp.rank(method="min", ascending=True)
    pr = ((rank - 1) / (n - 1).where(n > 1)).where(n > 1, 0.0)
    return pd.DataFrame({"percent_rank": pr, "peers": n.astype(int)}, index=df.index)


def peer_alpha(pool: pd.DataFrame, column: str, plan: pd.Series) -> pd.Series:
    """Each scheme's `column` minus the median of its peers (same asset class, peer group and
    `plan`). NaN where the peer group has fewer than MIN_PEERS values to take a median of, and
    where the scheme has no peer group."""
    pool = with_peer_group(pool)
    grp = pool.groupby([pool["asset_class"], pool["peer_group"], plan])[column]
    med = grp.transform("median")
    n = grp.transform("count")
    return (pool[column] - med).where(n >= MIN_PEERS)
