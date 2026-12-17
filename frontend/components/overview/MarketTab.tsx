"use client";

/** Overview > Market: what happened across asset classes, over the window and trailing. */

import { useMemo } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { Banner } from "@/components/shared/Banner";
import { DataTable, type ColumnConfig } from "@/components/shared/DataTable";
import { PlotlyChart } from "@/components/shared/PlotlyChart";
import { QueryStatus } from "@/components/shared/QueryStatus";
import { type AssetDistRow, type OverviewStats, getMacroTrend } from "@/lib/api/overview";
import { CHART_MUTED_COLOR, formatDate, formatSignedPct } from "@/lib/format";
import { ASSET_CLASS_COLORS, formatCrore } from "@/lib/overview";

import { Card, PillRadio, STATS_NOT_AVAILABLE, signed2 } from "./ui";

const HORIZON_OPTIONS: Record<string, "1d" | "7d" | "30d" | "90d" | "1y"> = {
  "1 Day": "1d",
  "1 Week (7D)": "7d",
  "1 Month (30D)": "30d",
  "3 Months (90D)": "90d",
  "1 Year (12M)": "1y",
};
export const HORIZON_LABELS = Object.keys(HORIZON_OPTIONS);
export const DEFAULT_HORIZON = "1 Month (30D)";

const ASSET_TABLE_COLUMNS: ColumnConfig[] = [
  { key: "asset_class", label: "Asset class", tooltip: "Where the money actually is, from each scheme's SEBI category and name. Index funds and ETFs go by what they track, gold and silver funds are Gold & Commodities, overseas funds are International Equity, and arbitrage funds are Cash & Liquid (they are hedged)." },
  { key: "count", label: "Funds", format: "number", decimals: 0, tooltip: "Growth-type plans in the class, whose returns are the medians shown. IDCW plans are left out: every payout drops their NAV, which would read as a loss." },
  { key: "aum_cr", label: "AUM", render: (_r, v) => formatCrore(v as number | null), tooltip: "Assets under management as AMFI reports them, summed per fund (all plans together)." },
  { key: "aum_share_pct", label: "Share of AUM", format: "pct", decimals: 1, tooltip: "This class's share of the whole industry's assets." },
  { key: "med_1d", label: "1D", render: (_r, v) => signed2(v), tooltip: "Median fund's trailing return over each window, as of the latest NAV date." },
  { key: "med_7d", label: "7D", render: (_r, v) => signed2(v) },
  { key: "med_30d", label: "30D", render: (_r, v) => signed2(v) },
  { key: "med_90d", label: "90D", render: (_r, v) => signed2(v) },
  { key: "med_1y", label: "1Y", render: (_r, v) => signed2(v), tooltip: "Median over funds at least a year old (see the hover for how many)." },
];

export function MarketTab({ stats, statsError, start, end, planType, optionType, windowText, horizonChoice, onHorizonChange }: {
  stats: OverviewStats | undefined;
  statsError: boolean;
  start: string;
  end: string;
  planType: string;
  optionType: string;
  windowText: string;
  horizonChoice: string;
  onHorizonChange: (v: string) => void;
}) {
  const trendQ = useQuery({
    queryKey: ["macro-trend", start, end, planType, optionType],
    queryFn: ({ signal }) => getMacroTrend(start, end, planType, optionType, signal),
    enabled: !!start && !!end,
    placeholderData: keepPreviousData,
  });
  const trend = trendQ.data;

  // The trend chart needs two NAV dates to draw a line; counting rows let one date across six
  // classes through and drew empty axes.
  const trendDates = useMemo(() => new Set((trend ?? []).map((r) => r.nav_date)).size, [trend]);

  // A class whose first fund came after the window opens starts at 100 on its first day: over
  // "All Available", from April 2006, Gold & Commodities starts in 2007. Said beside the chart,
  // so a line starting late does not read as missing data.
  const lateStarts = useMemo(() => {
    const first = new Map<string, string>();
    for (const r of trend ?? []) {
      const seen = first.get(r["Asset Class"]);
      if (!seen || r.nav_date < seen) first.set(r["Asset Class"], r.nav_date);
    }
    // Against the earliest line, not the window's start: every line can begin a few weeks after
    // it (a fund counts from its first month-start, and AMFI's history begins on 1 Apr 2006),
    // which is not a class arriving late. Over a month later is.
    const firsts = [...first.values()].sort();
    if (!firsts.length) return [];
    const cutoff = new Date(new Date(firsts[0] + "T00:00:00Z").getTime() + 31 * 86400000).toISOString().slice(0, 10);
    return [...first.entries()].filter(([, d]) => d > cutoff).sort((a, b) => a[1].localeCompare(b[1]));
  }, [trend]);

  const horizonKey = HORIZON_OPTIONS[horizonChoice] ?? "30d";
  const assetBarFigure = useMemo(() => {
    const rows = (stats?.asset_dist ?? []).filter((r) => r.asset_class !== "Other");
    const med = rows.map((r) => (r[`med_${horizonKey}`] as number | null) ?? null);
    return {
      data: [
        {
          type: "bar",
          x: rows.map((r) => r.asset_class),
          y: med,
          marker: { color: rows.map((r) => ASSET_CLASS_COLORS[r.asset_class] ?? CHART_MUTED_COLOR) },
          text: med.map((v) => (v === null ? "" : formatSignedPct(v, 2))),
          textposition: "outside",
          cliponaxis: false,
          customdata: rows.map((r) => [r[`avg_${horizonKey}`] ?? null, r[`n_${horizonKey}`] ?? 0]),
          hovertemplate: "<b>%{x}</b><br>Median fund: %{y:+.2f}%<br>Mean: %{customdata[0]:+.2f}%<br>Funds: %{customdata[1]:,}<extra></extra>",
        },
      ],
      layout: {
        title: { text: `Median fund return by asset class (${horizonChoice})` },
        showlegend: false,
        yaxis: { ticksuffix: "%", showgrid: true, zeroline: true },
        xaxis: { showgrid: false },
        height: 360,
        margin: { t: 50 },
      },
    };
  }, [stats, horizonKey, horizonChoice]);

  const trendFigure = useMemo(() => {
    const byClass = new Map<string, { x: string[]; y: number[]; n: number[] }>();
    for (const r of trend ?? []) {
      const cls = r["Asset Class"];
      if (!byClass.has(cls)) byClass.set(cls, { x: [], y: [], n: [] });
      const s = byClass.get(cls)!;
      s.x.push(r.nav_date);
      s.y.push(r["Indexed Performance"]);
      s.n.push(r.Funds);
    }
    return {
      data: Array.from(byClass.entries()).map(([name, { x, y, n }]) => ({
        type: "scatter",
        mode: "lines",
        name,
        x,
        y,
        customdata: n,
        line: { color: ASSET_CLASS_COLORS[name] ?? CHART_MUTED_COLOR, width: 2 },
        hovertemplate: `${name}: <b>%{y:.2f}</b> (%{customdata:,} funds)<extra></extra>`,
      })),
      layout: {
        height: 360,
        hovermode: "x unified",
        hoversort: "value descending",
        xaxis: { showgrid: true },
        yaxis: { showgrid: true },
        shapes: [{ type: "line", x0: 0, x1: 1, xref: "paper", y0: 100, y1: 100, line: { dash: "dot", color: CHART_MUTED_COLOR, width: 1 } }],
        legend: { orientation: "h", yanchor: "bottom", y: 1.02, xanchor: "right", x: 1 },
      },
    };
  }, [trend]);

  return (
    <div className="mt-6 space-y-8">
      <Card
        title="How each asset class moved (base = 100)"
        basis="window"
        about="The average fund in each class, indexed to 100 at the start of the date window. Every fund counts once (its Direct plan when all plans are shown), from the first month it was priced at the month's start, funds that have since closed included. Each month every fund is weighted equally, by its NAV relative to its NAV when the month began, so a Rs 3,000 NAV counts the same as a Rs 10 one; months chain on, so a launch joins without a jump and a closure leaves at its last NAV. NAVs are split-adjusted, and a fund-month moving over 10x either way (a figure AMFI got wrong) is left out. Days on which under 60% of a class priced (weekends for most classes; the day overseas funds have not yet reported) are not drawn."
        caption={windowText ? `Growth-type plans, ${windowText}.` : "Growth-type plans over the selected window."}
      >
        <QueryStatus query={trendQ} what="the asset-class trend" />
        {trend ? (
          trendDates >= 2 ? (
            <>
              <PlotlyChart figure={trendFigure} />
              {lateStarts.length > 0 && (
                <Banner level="info">
                  {lateStarts.map(([cls, d]) => `${cls} starts on ${formatDate(d)}`).join("; ")}: {lateStarts.length > 1 ? "their" : "its"} first funds came after
                  this window opens, so {lateStarts.length > 1 ? "those lines begin" : "that line begins"} at 100 on {lateStarts.length > 1 ? "their" : "its"} first day.
                </Banner>
              )}
            </>
          ) : (
            <Banner level="info">Too few NAV dates in this range to draw the lines.</Banner>
          )
        ) : trendQ.isPending ? (
          <Banner level="info">Loading…</Banner>
        ) : null}
      </Card>

      <Card
        title="Asset classes"
        basis="trailing"
        about="Funds grouped by where their money is: Equity, International Equity, Hybrid, Debt, Cash & Liquid (liquid, overnight, money-market and arbitrage funds), Gold & Commodities. Returns are the median fund's, over Growth-type plans; the mean is in the hover."
        caption={
          <>
            Trailing returns as of the latest NAV date{stats?.max_date ? ` (${formatDate(stats.max_date)})` : ""}; they do not move with the date picker. Over {(stats?.returns_pool ?? 0).toLocaleString()} Growth-type plans:{" "}
            {(stats?.idcw_excluded ?? 0).toLocaleString()} IDCW plans are left out, since each payout drops their NAV and would read as a loss.
          </>
        }
        right={<PillRadio options={HORIZON_LABELS} value={horizonChoice} onChange={onHorizonChange} />}
      >
        {stats ? (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-5">
            <div className="lg:col-span-2">
              <PlotlyChart figure={assetBarFigure} />
            </div>
            <div className="lg:col-span-3">
              <DataTable keyField="asset_class" columns={ASSET_TABLE_COLUMNS} rows={stats.asset_dist as AssetDistRow[]} />
            </div>
          </div>
        ) : (
          <Banner level="info">{statsError ? STATS_NOT_AVAILABLE : "Loading…"}</Banner>
        )}
      </Card>
    </div>
  );
}
