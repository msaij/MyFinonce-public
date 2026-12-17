"use client";

/** Overview > Funds vs their peers: who is ahead of the funds they compete with over the
 *  window (leaders, laggards, the risk-reward quadrant, raw movers), and the fund houses
 *  scored the same way over a trailing year. */

import { useCallback, useMemo, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { Banner } from "@/components/shared/Banner";
import { DataTable, type ColumnConfig } from "@/components/shared/DataTable";
import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { PlotlyChart } from "@/components/shared/PlotlyChart";
import { QueryStatus } from "@/components/shared/QueryStatus";
import { SearchCombobox } from "@/components/shared/SearchCombobox";
import { StatCard } from "@/components/shared/StatCard";
import { getLeaders, type LeaderRow } from "@/lib/api/leaders";
import type { AmcScoreRow, OverviewStats } from "@/lib/api/overview";
import { CHART_MUTED_COLOR, formatDate, formatSignedPct } from "@/lib/format";
import { formatTer } from "@/lib/holdings";
import { useDebouncedValue } from "@/lib/hooks";
import {
  FUNDS_SUB_TABS,
  type FundsSubTab,
  LAGGARD_LABELS,
  QUADRANT_LABELS,
  VOL_LOOKBACKS,
  type VolLookback,
  ambiguousCategories,
  formatCrore,
  formatPp,
  onePerFund,
  peerGroupLabel,
  pickOption,
  robustRange,
} from "@/lib/overview";

import { BasisBadge, Card, PillRadio, QuadrantTile, STATS_NOT_AVAILABLE, Select, signed2, toned } from "./ui";

/** The sub-tabs (lib/overview FUNDS_SUB_TABS), in the order shown. The quadrant was its own
 *  top-level tab before. */
const SUB_TAB_LABELS: Record<FundsSubTab, string> = {
  alpha: "Beat their peers",
  laggard: "Laggard diagnostics",
  quadrant: "Risk-reward quadrant",
  abs: "Biggest movers",
  houses: "Fund houses",
};

/** Peer-relative quadrants (see services/leaders.classify_quadrant). Keys are the labels the
 *  backend puts on rows, from lib/overview.ts, where both sides' spellings are pinned. */
const QUADRANTS: { key: string; color: string; about: string }[] = [
  { key: QUADRANT_LABELS.aheadCalmer, color: "#059669", about: "Returned more than its peers' median with less volatility than they had: the better return did not come from taking more risk." },
  { key: QUADRANT_LABELS.aheadBumpier, color: "#2563EB", about: "Returned more than its peers, but with a bumpier ride than theirs. Some of the lead may be the extra risk." },
  { key: QUADRANT_LABELS.behindCalmer, color: CHART_MUTED_COLOR, about: "Returned less than its peers, with a smoother ride. A defensive fund can land here in a rising market by design." },
  { key: QUADRANT_LABELS.behindBumpier, color: "#DC2626", about: "Returned less than its peers and swung more than they did: more risk for less reward over this window." },
];

const DIAGNOSES: { label: string; about: string }[] = [
  { label: LAGGARD_LABELS.bottomDecile, about: "Beaten by at least 90% of the funds it competes with (same asset class, peer group and plan) over this window." },
  { label: LAGGARD_LABELS.bottomQuarter, about: "In the worst 25% of its peer group, but not the worst 10%." },
  { label: LAGGARD_LABELS.withCategory, about: "Behind its peers, but not in their bottom quarter, in a category whose median fund lost money. The category, more than the fund, is most of the story." },
  { label: LAGGARD_LABELS.slightlyBehind, about: "Below its peers' median, but not in their bottom quarter, while the category itself rose." },
];

const SCORECARD_COLUMNS: ColumnConfig[] = [
  { key: "fund_house", label: "Fund house" },
  { key: "aum_cr", label: "AUM", render: (_r, v) => formatCrore(v as number | null), tooltip: "The house's total assets as AMFI reports them." },
  { key: "ranked_schemes", label: "Ranked schemes", format: "number", decimals: 0, tooltip: "Growth-type schemes at least a year old with 5 or more peers (same asset class, peer group and plan). A house needs 5 of them to be scored." },
  { key: "median_alpha_1y", label: "Median vs peers (1Y)", render: (_r, v) => toned(v as number, formatPp(v as number)), tooltip: "For each scheme, its 1-year return minus its peers' median; this is the house's median of those gaps. It measures skill rather than mix: an equity-heavy house no longer outranks a debt house just because equity rose." },
  { key: "beat_peers_pct", label: "Beat their peers", format: "pct", decimals: 0, tooltip: "Share of the house's ranked schemes that beat their peer median over 1 year." },
  { key: "median_alpha_90d", label: "Median vs peers (90D)", render: (_r, v) => toned(v as number | null, formatPp(v as number | null)), tooltip: "The same gap over the last 90 days: is the house's record holding up recently?" },
];

/** A horizontal bar chart of leaders: one bar per fund, green ahead and red behind. */
function hbarFigure(
  rowsForChart: LeaderRow[],
  valueKey: "cat_alpha_pct" | "period_return_pct",
  title: string,
  unit: "pp" | "%",
  peerLabel: (r: Record<string, unknown>) => string
) {
  const sorted = [...rowsForChart].reverse();
  const vals = sorted.map((r) => (r[valueKey] as number) ?? 0);
  return {
    data: [
      {
        type: "bar",
        orientation: "h",
        x: vals,
        y: sorted.map((r) => r.display_name),
        marker: { color: vals.map((v) => (v >= 0 ? "#10B981" : "#EF4444")) },
        text: vals.map((v) => (unit === "pp" ? formatPp(v) : formatSignedPct(v, 2))),
        textposition: "inside",
        customdata: sorted.map((r) => [peerLabel(r), r.peer_rank, r.peer_count, r.period_return_pct]),
        hovertemplate:
          unit === "pp"
            ? "<b>%{y}</b><br>%{x:+.2f} pp vs %{customdata[0]} peers<br>Return %{customdata[3]:+.2f}% · rank %{customdata[1]} of %{customdata[2]}<extra></extra>"
            : "<b>%{y}</b><br>%{x:+.2f}%<br>%{customdata[0]}<extra></extra>",
      },
    ],
    layout: { title: { text: title }, xaxis: { ticksuffix: unit === "pp" ? " pp" : "%", showgrid: true }, yaxis: { automargin: true }, height: Math.max(320, 180 + sorted.length * 24) },
  };
}

export function FundsTab({
  stats, statsError, start, end, planType, optionType, span, windowText,
  broadCat, onBroadCatChange, subCat, onSubCatChange, subTab, onSubTabChange, volLookback, onVolLookbackChange,
}: {
  stats: OverviewStats | undefined;
  statsError: boolean;
  start: string;
  end: string;
  planType: string;
  optionType: string;
  /** The window's length in days, as the tiles show it. */
  span: number;
  windowText: string;
  broadCat: string;
  onBroadCatChange: (v: string) => void;
  subCat: string;
  onSubCatChange: (v: string) => void;
  subTab: FundsSubTab;
  onSubTabChange: (v: FundsSubTab) => void;
  volLookback: VolLookback;
  onVolLookbackChange: (v: VolLookback) => void;
}) {
  const [topN, setTopN] = useState(10);
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebouncedValue(search, 400);
  const [alphaTable, setAlphaTable] = useState("Leaders");
  const [absDirection, setAbsDirection] = useState<"gainers" | "losers">("gainers");
  const [oneRowPerFund, setOneRowPerFund] = useState(true);
  const [quadPick, setQuadPick] = useState(QUADRANTS[0].key);
  const [scoreView, setScoreView] = useState("Best 10");

  const ranksFunds = subTab !== "houses";
  const leadersQ = useQuery({
    queryKey: ["leaders", broadCat, subCat, planType, optionType, debouncedSearch, start, end, volLookback],
    queryFn: ({ signal }) =>
      getLeaders({
        broad_cat: broadCat !== "All Categories" ? broadCat : undefined,
        sub_cat: subCat !== "All Sub-Categories" ? subCat : undefined,
        plan_type: planType !== "All Plans" ? planType : undefined,
        option_type: optionType !== "All Options" ? optionType : undefined,
        search: debouncedSearch || undefined,
        start: start || undefined,
        end: end || undefined,
        vol_lookback: volLookback,
      }, signal),
    // Only with a window: without one a first visit flashed "No funds match". Not for the
    // fund houses, which are scored over a trailing year from the market stats.
    enabled: ranksFunds && !!start && !!end,
    placeholderData: keepPreviousData,
  });
  const leadersData = leadersQ.data;

  // --- Leaders ---------------------------------------------------------------------
  const rawLeaderRows = useMemo(() => leadersData?.rows ?? [], [leadersData]);
  const dedupe = oneRowPerFund && planType === "All Plans";
  const leaderRows = useMemo(() => (dedupe ? onePerFund(rawLeaderRows) : rawLeaderRows), [rawLeaderRows, dedupe]);
  const ambiguous = useMemo(() => ambiguousCategories(rawLeaderRows), [rawLeaderRows]);
  const peerLabel = useCallback(
    (r: Record<string, unknown>) => peerGroupLabel(r.peer_category as string, r.asset_class as string, ambiguous, r.peer_group as string | null),
    [ambiguous],
  );
  const withAlpha = useMemo(() => leaderRows.filter((r) => r.cat_alpha_pct !== null && r.cat_alpha_pct !== undefined), [leaderRows]);

  const alphaGainers = useMemo(() => [...withAlpha].sort((a, b) => (b.cat_alpha_pct as number) - (a.cat_alpha_pct as number)).slice(0, topN), [withAlpha, topN]);
  const alphaLosers = useMemo(() => [...withAlpha].sort((a, b) => (a.cat_alpha_pct as number) - (b.cat_alpha_pct as number)).slice(0, topN), [withAlpha, topN]);
  const absGainers = useMemo(() => [...leaderRows].sort((a, b) => b.period_return_pct - a.period_return_pct).slice(0, topN), [leaderRows, topN]);
  const absLosers = useMemo(() => [...leaderRows].sort((a, b) => a.period_return_pct - b.period_return_pct).slice(0, topN), [leaderRows, topN]);

  const laggardRows = useMemo(
    () =>
      leaderRows
        .filter((r) => (r.cat_alpha_pct ?? 0) < 0)
        .sort((a, b) => (a.peer_percentile ?? 50) - (b.peer_percentile ?? 50) || (a.cat_alpha_pct as number) - (b.cat_alpha_pct as number))
        .slice(0, 100),
    [leaderRows]
  );
  const laggardCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const r of leaderRows) if ((r.cat_alpha_pct ?? 0) < 0) counts[r.diagnostic_classification] = (counts[r.diagnostic_classification] ?? 0) + 1;
    return counts;
  }, [leaderRows]);

  // --- Risk-reward quadrant (against each fund's own peers) ---------------------------
  const quadRows = useMemo(() => leaderRows.filter((r) => r.quadrant && r.cat_alpha_pct != null && r.vol_vs_peers_pct != null), [leaderRows]);
  // Volatility needs a week of NAVs inside the window; on a shorter one no fund has a figure,
  // which is the window's doing, not the peers'.
  const anyVolatility = useMemo(() => leaderRows.some((r) => r.annualized_vol_pct != null), [leaderRows]);
  const quadCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const r of quadRows) counts[r.quadrant as string] = (counts[r.quadrant as string] ?? 0) + 1;
    return counts;
  }, [quadRows]);
  const quadByClass = useMemo(() => {
    const m = new Map<string, Record<string, number>>();
    for (const r of quadRows) {
      if (!m.has(r.asset_class)) m.set(r.asset_class, {});
      const c = m.get(r.asset_class)!;
      c[r.quadrant as string] = (c[r.quadrant as string] ?? 0) + 1;
    }
    return Array.from(m.entries()).map(([asset_class, c]) => {
      const total = Object.values(c).reduce((a, b) => a + b, 0);
      return { asset_class, total, ...Object.fromEntries(QUADRANTS.map((q) => [q.key, total ? ((c[q.key] ?? 0) / total) * 100 : 0])) };
    }).sort((a, b) => b.total - a.total);
  }, [quadRows]);
  const quadPicked = useMemo(() => {
    const ahead = quadPick.startsWith("Ahead");
    return quadRows
      .filter((r) => r.quadrant === quadPick)
      .sort((a, b) => (ahead ? (b.cat_alpha_pct as number) - (a.cat_alpha_pct as number) : (a.cat_alpha_pct as number) - (b.cat_alpha_pct as number)))
      .slice(0, 100);
  }, [quadRows, quadPick]);

  const common: Record<string, ColumnConfig> = {
    fund: { key: "display_name", label: "Fund", render: (_r, v) => <span className="font-semibold">{String(v)}</span> },
    peers: { key: "peer_category", label: "Peer group", sortValue: (r) => peerLabel(r), render: (r) => peerLabel(r), tooltip: "Funds it is ranked against: the same asset class, SEBI category and plan (Direct against Direct), priced across the whole window. Index funds and ETFs are ranked against funds tracking the same index, sectoral and thematic funds against the same theme, and fund of funds against the same index, region or kind." },
    rank: { key: "peer_rank", label: "Rank in peers", sortValue: (r) => r.peer_percentile, render: (r) => (r.cat_alpha_pct == null ? <span title="Fewer than 5 peers to rank against">—</span> : `${r.peer_rank} of ${r.peer_count}`), tooltip: "1 = the best return in its peer group over the window." },
    ret: { key: "period_return_pct", label: "Return", render: (_r, v) => toned(v as number, signed2(v)), tooltip: "NAV change from the window's first to last NAV date." },
    peerMed: { key: "cat_median_return", label: "Peer median", render: (_r, v) => signed2(v), tooltip: "The median return of its peer group over the same window." },
    alpha: { key: "cat_alpha_pct", label: "vs peers", render: (_r, v) => toned(v as number | null, formatPp(v as number | null)), tooltip: "Return minus the peer median, in percentage points. Blank when there are fewer than 5 peers." },
    quart: { key: "quartile_rank", label: "Quartile", tooltip: "Which quarter of its peer group it finished in. Q1 = top 25%." },
    vol: { key: "annualized_vol_pct", label: "Volatility", render: (r, v) => (v == null ? "-" : <span title={`Annualised at ${r.obs_per_year ?? "?"} NAVs a year`}>{(v as number).toFixed(2)}%</span>), tooltip: "Annualised standard deviation of daily NAV moves over the volatility lookback, scaled by how often the fund actually prices (about 250 NAVs a year for equity, 365 for liquid funds)." },
    dd: { key: "max_drawdown_pct", label: "Max drawdown", render: (_r, v) => signed2(v), tooltip: "The worst fall from a peak to a later low inside the window." },
    high: { key: "dist_from_52w_high_pct", label: "From 52W high", render: (_r, v) => signed2(v), tooltip: "How far today's NAV is below its 52-week high. A trailing figure, independent of the window." },
    ter: { key: "expense_ratio", label: "TER %", render: (_r, v) => formatTer(v as number | null), tooltip: "Total expense ratio, as AMFI publishes it." },
    bench: {
      key: "excess_1y_pp", label: "1Y vs benchmark",
      render: (r, v) => (v == null ? "-" : <span title={`${r.benchmark}: fund ${formatSignedPct(r.official_1y_pct as number, 2)} vs benchmark ${formatSignedPct(r.benchmark_1y_pct as number, 2)} (AMFI)`}>{toned(v as number, formatPp(v as number))}</span>),
      tooltip: "AMFI's own 1-year return for this plan minus its official SEBI benchmark's, as published in AMFI's fund-performance data. A fixed trailing year, not the window. Hover for the benchmark's name.",
    },
    diag: { key: "diagnostic_classification", label: "Diagnosis", tooltip: "Why it is behind, from where it ranks among its peers. See the tiles above for each label." },
  };
  const ALPHA_COLUMNS = [common.rank, common.fund, common.peers, common.ret, common.peerMed, common.alpha, common.quart, common.vol, common.dd, common.ter, common.bench];
  const ABS_COLUMNS = [common.fund, common.peers, common.ret, common.alpha, common.dd, common.high, common.vol, common.ter];
  const LAGGARD_COLUMNS = [common.diag, common.rank, common.fund, common.peers, common.ret, common.peerMed, common.alpha, common.dd, common.high, common.bench];

  // Built once per list, not on every render: a figure rebuilt per keystroke in the search box
  // made Plotly redraw both bar charts each time.
  const alphaGainersFig = useMemo(
    () => hbarFigure(alphaGainers, "cat_alpha_pct", `Top ${topN}: furthest ahead of their peers`, "pp", peerLabel),
    [alphaGainers, topN, peerLabel]
  );
  const alphaLosersFig = useMemo(
    () => hbarFigure(alphaLosers, "cat_alpha_pct", `Bottom ${topN}: furthest behind their peers`, "pp", peerLabel),
    [alphaLosers, topN, peerLabel]
  );
  const absFig = useMemo(
    () =>
      hbarFigure(absDirection === "gainers" ? absGainers : absLosers, "period_return_pct",
        `${absDirection === "gainers" ? "Top" : "Weakest"} ${topN} returns over the window`, "%", peerLabel),
    [absDirection, absGainers, absLosers, topN, peerLabel]
  );

  const quadX = useMemo(() => robustRange(quadRows.map((r) => r.vol_vs_peers_pct as number)), [quadRows]);
  const quadY = useMemo(() => robustRange(quadRows.map((r) => r.cat_alpha_pct as number)), [quadRows]);
  const quadOutside = useMemo(() => {
    if (!quadX || !quadY) return 0;
    return quadRows.filter((r) => {
      const x = r.vol_vs_peers_pct as number;
      const y = r.cat_alpha_pct as number;
      return x < quadX.range[0] || x > quadX.range[1] || y < quadY.range[0] || y > quadY.range[1];
    }).length;
  }, [quadRows, quadX, quadY]);
  const quadScatterFigure = useMemo(() => {
    return {
      data: QUADRANTS.map((q) => {
        const items = quadRows.filter((r) => r.quadrant === q.key);
        return {
          // SVG scatter, which is what this app's cartesian Plotly bundle can draw: it has no
          // scattergl (WebGL) trace. Every placed fund is drawn.
          type: "scatter",
          mode: "markers",
          name: `${q.key} (${items.length})`,
          x: items.map((r) => r.vol_vs_peers_pct),
          y: items.map((r) => r.cat_alpha_pct),
          text: items.map((r) => r.display_name),
          customdata: items.map((r) => [peerLabel(r), r.period_return_pct, r.cat_median_return, r.annualized_vol_pct, r.peer_median_vol]),
          marker: { color: q.color, size: 6, opacity: 0.7 },
          hovertemplate:
            "<b>%{text}</b><br>Peers: %{customdata[0]}<br>Return %{customdata[1]:+.2f}% vs peer median %{customdata[2]:+.2f}% (%{y:+.2f} pp)" +
            "<br>Volatility %{customdata[3]:.2f}% vs peers' %{customdata[4]:.2f}% (%{x:+.0f}%)<extra></extra>",
        };
      }),
      layout: {
        height: 540,
        xaxis: { title: { text: "Volatility vs its peers (%): left = calmer" }, ticksuffix: "%", showgrid: true, zeroline: true, zerolinewidth: 2, range: quadX?.range },
        yaxis: { title: { text: "Return vs its peers (pp): up = ahead" }, ticksuffix: " pp", showgrid: true, zeroline: true, zerolinewidth: 2, range: quadY?.range },
        legend: { orientation: "h", yanchor: "top", y: -0.15, xanchor: "left", x: 0 },
        margin: { t: 20 },
      },
    };
  }, [quadRows, quadX, quadY, peerLabel]);

  // --- Fund houses (trailing year, from the market stats) -----------------------------
  const amcAumFigure = useMemo(() => {
    const top = (stats?.amc_aum ?? []).slice(0, 12).reverse();
    return {
      data: [
        {
          type: "bar",
          orientation: "h",
          // share_pct can arrive null (a NaN the serializer dropped); .toFixed on it threw.
          x: top.map((r) => r.share_pct ?? 0),
          y: top.map((r) => r.fund_house.replace(/ Mutual Fund$/, "")),
          marker: { color: "#2a78d6" },
          text: top.map((r) => `${r.share_pct != null ? `${r.share_pct.toFixed(1)}%` : "-"} · ${formatCrore(r.aum_cr)}`),
          textposition: "outside",
          cliponaxis: false,
          customdata: top.map((r) => r.funds),
          hovertemplate: "<b>%{y}</b><br>%{x:.2f}% of industry assets<br>%{customdata} funds<extra></extra>",
        },
      ],
      layout: { height: 420, showlegend: false, margin: { l: 10, r: 120, t: 10 }, yaxis: { automargin: true }, xaxis: { ticksuffix: "%", showgrid: true } },
    };
  }, [stats]);
  const scorecardRows = useMemo(() => {
    const all: AmcScoreRow[] = stats?.amc_scorecard ?? [];
    if (scoreView === "Best 10") return all.slice(0, 10);
    if (scoreView === "Worst 10") return all.slice(-10).reverse();
    return all;
  }, [stats, scoreView]);

  const assetClassOptions = leadersData?.asset_classes ?? [];
  const subCatOptions = useMemo(() => {
    const byClass = leadersData?.categories_by_class ?? {};
    return broadCat !== "All Categories" ? byClass[broadCat] ?? [] : Array.from(new Set(Object.values(byClass).flat())).sort();
  }, [leadersData, broadCat]);

  const listStatus = (
    <>
      <QueryStatus query={leadersQ} what="fund rankings" />
      {!leadersData && leadersQ.isPending ? <p className="text-sm" style={{ color: "var(--mf-muted)" }}>Ranking funds across {span} days...</p> : null}
    </>
  );

  return (
    <div className="mt-4 space-y-4">
      <div className="flex flex-wrap items-center gap-2 border-b pb-2" style={{ borderColor: "var(--mf-border)" }}>
        {FUNDS_SUB_TABS.map((id) => (
          <button
            key={id}
            type="button"
            onClick={() => onSubTabChange(id)}
            className="rounded-full px-3 py-1 text-xs font-semibold"
            style={{ background: subTab === id ? "var(--mf-accent-bg)" : "transparent", color: subTab === id ? "var(--mf-accent)" : "var(--mf-fg)" }}
          >
            {SUB_TAB_LABELS[id]}
          </button>
        ))}
        <span className="ml-auto">
          <BasisBadge basis={ranksFunds ? "window" : "trailing"} />
        </span>
      </div>

      {/* Fund filters: shared by every ranking view. */}
      {ranksFunds && (
        <div className="space-y-4">
          <div className="filter-box">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 md:grid-cols-4 lg:grid-cols-6">
              <Select
                label="Asset class"
                tip="Narrows the list. It never changes a fund's rank: peers are always the whole market's funds in its group."
                value={broadCat}
                onChange={onBroadCatChange}
                options={[{ value: "All Categories", label: "All asset classes" }, ...assetClassOptions]}
              />
              <Select
                label="Peer category"
                value={subCat}
                onChange={onSubCatChange}
                options={[{ value: "All Sub-Categories", label: "All categories" }, ...subCatOptions]}
              />
              {/* Plan and Option are the header's global filters (shown in the pills above); a
                  second, hardcoded copy here read "All Plans" while the header said "Unspecified". */}
              <Select label="Show top N" value={String(topN)} onChange={(v) => setTopN(Number(v))} options={["5", "10", "15", "20", "25", "50"]} />
              <Select
                label="Volatility lookback"
                tip="How much history the volatility figure uses, capped at the date window. 1Y (default) measures the current regime. Full window uses the whole selected range."
                value={volLookback}
                onChange={(v) => onVolLookbackChange(pickOption(v, VOL_LOOKBACKS, "1Y"))}
                options={[...VOL_LOOKBACKS]}
              />
              <div className="col-span-1 sm:col-span-2 md:col-span-2 lg:col-span-4">
                <div className="flex flex-col gap-1 text-xs font-medium" style={{ color: "var(--mf-muted)" }}>
                  <span>Search fund name (any word order)</span>
                  <SearchCombobox
                    placeholder="Search fund name or AMFI code..."
                    value={search}
                    onChangeQuery={setSearch}
                    onClear={() => setSearch("")}
                    extraParams={{
                      plan_type: planType !== "All Plans" ? planType : undefined,
                      option_type: optionType !== "All Options" ? optionType : undefined,
                    }}
                    onSelect={(scheme) => setSearch(scheme.scheme_name)}
                  />
                </div>
              </div>
              <label className="col-span-1 flex items-end gap-2 pb-1.5 text-xs font-medium sm:col-span-2" style={{ color: "var(--mf-muted)" }}>
                <input type="checkbox" checked={oneRowPerFund} disabled={planType !== "All Plans"} onChange={(e) => setOneRowPerFund(e.target.checked)} />
                One row per fund (Direct plan)
                <FormulaTooltip label="One row per fund" description="A fund's Direct and Regular plans hold the same portfolio. Listed separately, one fund takes two slots in every top-N. The Regular plan still ranks, against Regular peers. Pick Regular in the Plan filter to see it." />
              </label>
            </div>
          </div>

          {leadersData && (
            <p className="text-xs" style={{ color: "var(--mf-muted)" }}>
              Ranking {rawLeaderRows.length.toLocaleString()} schemes priced across the whole window
              {leadersData.window.first_nav_date ? ` (${formatDate(leadersData.window.first_nav_date)} → ${formatDate(leadersData.window.last_nav_date)})` : ""}. Left out:{" "}
              {leadersData.excluded_idcw.toLocaleString()} IDCW plans, {leadersData.excluded_partial_window.toLocaleString()} funds that launched, stopped pricing or went over a month without a NAV inside the window.
              {leadersData.excluded_thin_data
                ? ` ${leadersData.excluded_thin_data.toLocaleString()} ${leadersData.excluded_thin_data === 1 ? "fund has" : "funds have"} fewer than 6 NAVs in it: ranked on return, but with no volatility figure, so not on the quadrant.`
                : ""}
              <FormulaTooltip label="Who is ranked" description="A fund launched a week into a 30-day window would otherwise compete on 23 days, and an IDCW plan's payout would read as a loss. Peer groups are the same asset class, peer group (the SEBI category, or the index an index fund tracks, the theme of a sectoral fund) and plan, so Direct plans are ranked against Direct and Regular against Regular." />
            </p>
          )}
        </div>
      )}

      {(subTab === "alpha" || subTab === "abs" || subTab === "laggard") && (
        <div className="min-h-[600px] space-y-4">
          {listStatus}
          {!leadersData ? null : leaderRows.length === 0 ? (
            <Banner level="warning">No funds match these filters in this window.</Banner>
          ) : (
            <>
              {subTab === "alpha" && (
                <div className="space-y-6">
                  <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                    <div className="rounded-xl border p-4" style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)" }}>
                      <PlotlyChart figure={alphaGainersFig} />
                    </div>
                    <div className="rounded-xl border p-4" style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)" }}>
                      <PlotlyChart figure={alphaLosersFig} />
                    </div>
                  </div>
                  <div>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="flex items-center text-base font-bold">
                        {alphaTable === "Leaders" ? "Leaders" : "Laggards"} against their peers
                        <FormulaTooltip label="Against their peers" description="Ranked by the gap between the fund's return and its peer group's median. Funds with fewer than 5 peers are not ranked. The last column is AMFI's own 1-year figure against the fund's official SEBI benchmark: a second opinion from a different yardstick." />
                      </h3>
                      <PillRadio options={["Leaders", "Laggards"]} value={alphaTable} onChange={setAlphaTable} />
                    </div>
                    <div className="mt-2">
                      <DataTable columns={ALPHA_COLUMNS} rows={alphaTable === "Leaders" ? alphaGainers : alphaLosers} keyField="scheme_code" />
                    </div>
                  </div>
                </div>
              )}

              {subTab === "abs" && (
                <div className="space-y-6">
                  <div className="flex items-center gap-2">
                    <PillRadio options={["Top returns", "Weakest returns"]} value={absDirection === "gainers" ? "Top returns" : "Weakest returns"} onChange={(v) => setAbsDirection(v === "Top returns" ? "gainers" : "losers")} />
                    <FormulaTooltip label="Biggest movers" description="Raw returns over the window, whatever the category. These lists are mostly about which asset class moved: a gold fund tops them when gold rallies. For skill, see Beat their peers." />
                  </div>
                  <div className="rounded-xl border p-4" style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)" }}>
                    <PlotlyChart figure={absFig} />
                  </div>
                  <DataTable columns={ABS_COLUMNS} rows={absDirection === "gainers" ? absGainers : absLosers} keyField="scheme_code" />
                </div>
              )}

              {subTab === "laggard" && (
                <div className="space-y-6">
                  <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                    {DIAGNOSES.map((d) => (
                      <StatCard key={d.label} title={d.label} value={`${(laggardCounts[d.label] ?? 0).toLocaleString()} funds`} tooltip={<FormulaTooltip label={d.label} description={d.about} />} />
                    ))}
                  </div>
                  <p className="text-xs" style={{ color: "var(--mf-muted)" }}>
                    Funds behind their peers&apos; median over the window, worst-ranked first (up to 100). Diagnosed by rank rather than fixed thresholds. A 3-point gap is a disaster
                    for a liquid fund over a month and ordinary for a small-cap fund over three years.
                  </p>
                  <DataTable columns={LAGGARD_COLUMNS} rows={laggardRows} keyField="scheme_code" />
                </div>
              )}
            </>
          )}
        </div>
      )}

      {subTab === "quadrant" && (
        <div className="space-y-6">
          {listStatus}
          {!leadersData ? null : quadRows.length === 0 ? (
            <Banner level="info">
              {leaderRows.length > 0 && !anyVolatility
                ? "This window is too short to measure volatility (it needs at least a week of NAVs), so no fund can be placed. Pick a longer window."
                : "No fund in this selection has 5 or more peers with a measured volatility, so none can be placed."}
            </Banner>
          ) : (
            <>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                {QUADRANTS.map((q) => (
                  <QuadrantTile
                    key={q.key}
                    label={q.key}
                    count={quadCounts[q.key] ?? 0}
                    share={quadRows.length ? ((quadCounts[q.key] ?? 0) / quadRows.length) * 100 : null}
                    color={q.color}
                    about={q.about}
                    active={quadPick === q.key}
                    onClick={() => setQuadPick(q.key)}
                  />
                ))}
              </div>

              <Card
                title="Return and risk, each against its own peers"
                basis="window"
                about="Each dot is a fund. Up/down: its return over the window minus its peer group's median return (pp). Left/right: its volatility against its peers' median volatility (%). Peers are the same asset class, peer group and plan. Measuring against the whole market instead only sorted funds by asset class: liquid funds all looked calm and equity funds all looked risky. Here a liquid fund is judged against liquid funds."
                caption={
                  <>
                    {quadRows.length.toLocaleString()} funds placed ({windowText || `${span} days`}; volatility over the {volLookback} lookback). The cross at 0/0 is the peer median on both counts.
                    {quadOutside > 0 ? ` ${quadOutside} extreme funds sit outside this view; double-click the chart to zoom out.` : ""} Descriptive, not a recommendation.
                  </>
                }
              >
                <PlotlyChart figure={quadScatterFigure} />
              </Card>

              <div className="grid grid-cols-1 gap-6 xl:grid-cols-3">
                <div className="xl:col-span-2">
                  <h3 className="flex items-center text-base font-bold">
                    {quadPick}
                    <FormulaTooltip label={quadPick} description={`${QUADRANTS.find((q) => q.key === quadPick)?.about ?? ""} Pick another tile above to list its funds. Sorted by how far ${quadPick.startsWith("Ahead") ? "ahead of" : "behind"} their peers they are; up to 100 shown.`} />
                  </h3>
                  <div className="mt-2">
                    <DataTable
                      columns={[
                        common.fund,
                        common.peers,
                        common.ret,
                        common.alpha,
                        common.vol,
                        { key: "peer_median_vol", label: "Peers' volatility", render: (_r, v) => (v == null ? "-" : `${(v as number).toFixed(2)}%`), tooltip: "The median annualised volatility of its peer group over the same lookback." },
                        { key: "vol_vs_peers_pct", label: "Vol vs peers", render: (_r, v) => (v == null ? "-" : `${(v as number) > 0 ? "+" : ""}${(v as number).toFixed(0)}%`), tooltip: "Its volatility relative to its peers' median: -20% means 20% calmer than the typical peer." },
                        common.dd,
                        common.ter,
                      ]}
                      rows={quadPicked}
                      keyField="scheme_code"
                    />
                  </div>
                </div>
                <div>
                  <h3 className="flex items-center text-base font-bold">
                    By asset class
                    <FormulaTooltip label="By asset class" description="Share of each class's placed funds in each quadrant. Because every fund is measured against its own peers, each class spreads across all four quadrants. Under the old market-wide medians, 241 of 242 liquid funds landed in one box." />
                  </h3>
                  <div className="mt-2">
                    <DataTable
                      keyField="asset_class"
                      columns={[
                        { key: "asset_class", label: "Asset class" },
                        { key: "total", label: "Funds", format: "number", decimals: 0 },
                        ...QUADRANTS.map<ColumnConfig>((q) => ({ key: q.key, label: q.key.replace(" of peers", "").replace("peers, ", ""), format: "pct", decimals: 0, tooltip: q.about })),
                      ]}
                      rows={quadByClass}
                    />
                  </div>
                </div>
              </div>
            </>
          )}
        </div>
      )}

      {subTab === "houses" && (
        <Card
          title="Fund houses"
          basis="trailing"
          about="Left: the largest AMCs by the assets they manage, from AMFI's reported AUM. Right: the same houses scored on skill. Each scheme's 1-year return is compared with its own peers (same asset class, peer group and plan), and a house is scored by the median of those gaps. Mix does not help: running more equity funds in a rising market does not raise the score."
          caption={stats?.aum_as_of ? `AUM as AMFI reported it on ${formatDate(stats.aum_as_of)}. Scores over trailing 1-year returns as of ${formatDate(stats.max_date)}.` : undefined}
        >
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <div>
              <h3 className="flex items-center text-base font-bold">
                Largest by assets
                <FormulaTooltip label="Largest by assets" description="Share of the industry's open-ended AUM managed by each house: the true market share. The old chart counted schemes, where every Direct/Regular/Growth/IDCW variant counted separately and AUM was ignored." />
              </h3>
              {/* "No AUM yet" only once stats has loaded: it used to show while loading, and on a failure. */}
              {!stats ? (
                <Banner level="info">{statsError ? STATS_NOT_AVAILABLE : "Loading…"}</Banner>
              ) : stats.amc_aum.length > 0 ? (
                <PlotlyChart figure={amcAumFigure} />
              ) : (
                <Banner level="info">No AUM yet. It arrives with the nightly AMFI refresh.</Banner>
              )}
            </div>
            <div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="flex items-center text-base font-bold">
                  Scored against their peers
                  <FormulaTooltip label="Scored against their peers" description={`Houses with at least 5 schemes that can be ranked (a year old, 5+ peers). ${stats?.amc_scorecard.length ?? 0} houses qualify.`} />
                </h3>
                <PillRadio options={["Best 10", "Worst 10", "All"]} value={scoreView} onChange={setScoreView} />
              </div>
              <div className="mt-2">
                {stats ? (
                  <DataTable keyField="fund_house" columns={SCORECARD_COLUMNS} rows={scorecardRows} />
                ) : (
                  <Banner level="info">{statsError ? STATS_NOT_AVAILABLE : "Loading…"}</Banner>
                )}
              </div>
            </div>
          </div>
        </Card>
      )}
    </div>
  );
}
