"use client";

/** Overview > Categories: which categories are gaining or losing leadership over the window
 *  (rotation), and every category's trailing record (the category matrix). */

import { useCallback, useMemo, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { Banner } from "@/components/shared/Banner";
import { DataTable, type ColumnConfig } from "@/components/shared/DataTable";
import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { PlotlyChart } from "@/components/shared/PlotlyChart";
import { QueryStatus } from "@/components/shared/QueryStatus";
import { getRotation, type RotationCategory, type RotationQuadrant } from "@/lib/api/leaders";
import { type CategoryMatrixRow, type OverviewStats, getCategoryMatrix } from "@/lib/api/overview";
import { CHART_MUTED_COLOR, formatSignedPct } from "@/lib/format";
import { formatTer } from "@/lib/holdings";
import { useDebouncedValue } from "@/lib/hooks";
import { ASSET_CLASS_COLORS, ROTATION_LABELS, ambiguousCategories, formatCrore, formatPp, peerGroupLabel, periodLabel, robustRange } from "@/lib/overview";

import { Card, PillRadio, QuadrantTile, Select, signed2, toned } from "./ui";

const ROTATION: { key: RotationQuadrant; color: string; about: string }[] = [
  { key: ROTATION_LABELS.leading, color: "#059669", about: "Ahead of the market over the window, and still ahead over its closing stretch." },
  { key: ROTATION_LABELS.weakening, color: "#d97706", about: "Ahead of the market over the window, but behind it lately: leadership that may be fading." },
  { key: ROTATION_LABELS.lagging, color: "#DC2626", about: "Behind the market over the window, and still behind lately." },
  { key: ROTATION_LABELS.improving, color: "#2563EB", about: "Behind the market over the window, but ahead of it lately: a category that may be turning." },
];

const CAT_MATRIX_COLUMNS: ColumnConfig[] = [
  { key: "Asset Class", label: "Asset class" },
  { key: "Category", label: "Category", tooltip: "SEBI category. AMFI files one category under two families of labels ('Debt Scheme - Short Duration Fund', 'Income/Debt Oriented Schemes - Short Term Fund'); both are counted as one category, under the name AMFI's fund-performance data uses. Index Funds and ETFs are split by what they track." },
  { key: "Schemes", label: "Funds", format: "number", decimals: 0, tooltip: "Live Growth-type plans in the category." },
  { key: "AUM (Rs cr)", label: "AUM", render: (_r, v) => formatCrore(v as number | null), tooltip: "The category's assets as AMFI reports them." },
  { key: "Avg TER %", label: "Avg TER %", render: (_r, v) => formatTer(v as number | null), tooltip: "Mean total expense ratio across the category's plans, Direct and Regular together." },
  { key: "Median 1D %", label: "1D", render: (_r, v) => signed2(v), tooltip: "The median fund's trailing return over each window, as of the latest NAV date." },
  { key: "Median 7D %", label: "7D", render: (_r, v) => signed2(v) },
  { key: "Median 30D %", label: "30D", render: (_r, v) => signed2(v) },
  { key: "Median 90D %", label: "90D", render: (_r, v) => signed2(v) },
  { key: "Median 1Y %", label: "1Y", render: (r, v) => <span title={`${r["Funds with 1Y"]} funds are a year old`}>{signed2(v)}</span>, tooltip: "Only funds at least a year old have a 1-year return; hover a value for how many." },
  { key: "Median 52W High Gap %", label: "From 52W high", render: (_r, v) => signed2(v), tooltip: "How far the median fund's NAV sits below its highest point of the last 52 weeks." },
  {
    key: "Top Fund (30D) %", label: "Best fund (30D)", tooltip: "The category's best single fund over 30 days, named.",
    render: (r, v) => (v == null ? "-" : <span title={String(r["Top Fund (30D)"] ?? "")}>{toned(v as number, signed2(v))}<span className="block max-w-[14rem] truncate text-[0.7rem]" style={{ color: "var(--mf-muted)" }}>{String(r["Top Fund (30D)"] ?? "")}</span></span>),
  },
  {
    key: "Bottom Fund (30D) %", label: "Worst fund (30D)",
    render: (r, v) => (v == null ? "-" : <span title={String(r["Bottom Fund (30D)"] ?? "")}>{toned(v as number, signed2(v))}<span className="block max-w-[14rem] truncate text-[0.7rem]" style={{ color: "var(--mf-muted)" }}>{String(r["Bottom Fund (30D)"] ?? "")}</span></span>),
  },
];

export function CategoriesTab({ stats, start, end, planType, optionType, requestedSpan, broadCat, onBroadCatChange, catScope, onCatScopeChange }: {
  stats: OverviewStats | undefined;
  start: string;
  end: string;
  planType: string;
  optionType: string;
  /** The window as requested, in days: rotation's "recent" stretch is a share of it. */
  requestedSpan: number;
  broadCat: string;
  onBroadCatChange: (v: string) => void;
  catScope: string;
  onCatScopeChange: (v: string) => void;
}) {
  const [rotPick, setRotPick] = useState<RotationQuadrant | "All">("All");
  const [showSmallCats, setShowSmallCats] = useState(false);
  const [catSearch, setCatSearch] = useState("");
  const debouncedCatSearch = useDebouncedValue(catSearch, 200);

  // --- Category rotation ---------------------------------------------------------------
  const rotationQ = useQuery({
    queryKey: ["rotation", start, end, planType, optionType, broadCat],
    queryFn: ({ signal }) =>
      getRotation({
        start,
        end,
        broad_cat: broadCat !== "All Categories" ? broadCat : undefined,
        plan_type: planType !== "All Plans" ? planType : undefined,
        option_type: optionType !== "All Options" ? optionType : undefined,
      }, signal),
    enabled: !!start && !!end,
    placeholderData: keepPreviousData,
  });
  const rotation = rotationQ.data;
  const rotAmbiguous = useMemo(() => ambiguousCategories((rotation?.categories ?? []).map((c) => ({ peer_category: c.category, asset_class: c.asset_class }))), [rotation]);
  const rotLabel = useCallback((c: { category: string; asset_class: string }) => peerGroupLabel(c.category, c.asset_class, rotAmbiguous), [rotAmbiguous]);
  const rotationCats = useMemo(() => (rotation?.categories ?? []).filter((c) => showSmallCats || c.funds >= 5), [rotation, showSmallCats]);
  const rotationListed = useMemo(() => (rotPick === "All" ? rotationCats : rotationCats.filter((c) => c.quadrant === rotPick)), [rotationCats, rotPick]);
  // On a window this short the "recent" stretch is the whole window, so momentum equals
  // strength for every category: all sit on the diagonal, none Weakening or Improving.
  const rotationTooShort = rotation?.recent_days != null && !!start && !!end && rotation.recent_days >= requestedSpan;

  const rrgFigure = useMemo(() => {
    const cats = rotationCats.filter((c) => c.momentum_pp !== null);
    const byClass = new Map<string, RotationCategory[]>();
    for (const c of cats) {
      if (!byClass.has(c.asset_class)) byClass.set(c.asset_class, []);
      byClass.get(c.asset_class)!.push(c);
    }
    const maxAum = Math.max(1, ...cats.map((c) => c.aum_cr ?? 0));
    // Labels only on the categories holding the most money: sixty labels would be unreadable.
    const labelled = new Set([...cats].sort((a, b) => (b.aum_cr ?? 0) - (a.aum_cr ?? 0)).slice(0, 14).map((c) => `${c.asset_class}|${c.category}`));
    const xs = robustRange(cats.map((c) => c.strength_pp), 0.2);
    const ys = robustRange(cats.map((c) => c.momentum_pp as number), 0.2);
    const corner = (x: number, y: number, text: string, color: string, xanchor: string, yanchor: string) => ({
      xref: "paper", yref: "paper", x, y, text: `<b>${text}</b>`, showarrow: false, font: { color, size: 13 }, xanchor, yanchor, opacity: 0.8,
    });
    return {
      data: Array.from(byClass.entries()).map(([cls, items]) => ({
        type: "scatter",
        mode: "markers+text",
        name: cls,
        x: items.map((c) => c.strength_pp),
        y: items.map((c) => c.momentum_pp),
        text: items.map((c) => (labelled.has(`${c.asset_class}|${c.category}`) ? rotLabel(c) : "")),
        textposition: "top center",
        textfont: { size: 10 },
        customdata: items.map((c) => [rotLabel(c), c.median_return, c.recent_median_return, c.funds, formatCrore(c.aum_cr)]),
        marker: {
          color: ASSET_CLASS_COLORS[cls] ?? CHART_MUTED_COLOR,
          size: items.map((c) => 10 + 34 * Math.sqrt((c.aum_cr ?? 0) / maxAum)),
          opacity: 0.75,
          line: { width: 1, color: "#fff" },
        },
        hovertemplate:
          "<b>%{customdata[0]}</b><br>Window: %{customdata[1]:+.2f}% (%{x:+.2f} pp vs market)" +
          `<br>Last ${rotation?.recent_days ?? ""} days: %{customdata[2]:+.2f}% (%{y:+.2f} pp vs market)` +
          "<br>%{customdata[3]} funds · %{customdata[4]}<extra></extra>",
      })),
      layout: {
        height: 560,
        xaxis: { title: { text: "Strength over the window vs the market (pp)" }, ticksuffix: " pp", zeroline: true, zerolinewidth: 2, showgrid: true, range: xs?.range },
        yaxis: { title: { text: `Momentum: last ${rotation?.recent_days ?? ""} days vs the market (pp)` }, ticksuffix: " pp", zeroline: true, zerolinewidth: 2, showgrid: true, range: ys?.range },
        legend: { orientation: "h", yanchor: "top", y: -0.15, xanchor: "left", x: 0 },
        margin: { t: 20 },
        annotations: [
          corner(0.99, 0.99, "Leading", "#059669", "right", "top"),
          corner(0.99, 0.01, "Weakening", "#d97706", "right", "bottom"),
          corner(0.01, 0.01, "Lagging", "#DC2626", "left", "bottom"),
          corner(0.01, 0.99, "Improving", "#2563EB", "left", "top"),
        ],
      },
    };
  }, [rotationCats, rotation?.recent_days, rotLabel]);

  const heatFigure = useMemo(() => {
    const cats = [...rotationCats].sort((a, b) => b.median_return - a.median_return);
    const periods = rotation?.periods ?? [];
    // The last period, if the window ends inside it, is marked: it runs only to the window's end.
    const x = periods.map((p, i) => periodLabel(p, rotation?.unit) + (rotation?.partial_last && i === periods.length - 1 ? "*" : ""));
    const y = cats.map((c) => rotLabel(c));
    const z = cats.map((c) => c.heat);
    const all = z.flat().filter((v): v is number => v !== null && Number.isFinite(v));
    // Symmetric around zero so a colour means the same size of move up or down.
    const lim = all.length ? Math.max(...all.map(Math.abs).sort((a, b) => a - b).slice(0, Math.max(1, Math.floor(all.length * 0.98)))) : 1;
    return {
      data: [
        {
          type: "heatmap",
          x,
          y,
          z,
          zmin: -lim,
          zmax: lim,
          zmid: 0,
          colorscale: [[0, "#b91c1c"], [0.5, "#f8fafc"], [1, "#047857"]],
          // No unit in the cells: they are small, and the colour bar carries it.
          text: z.map((row) => row.map((v) => (v === null || v === undefined ? "" : formatSignedPct(v, 1).replace(/%$/, "")))),
          texttemplate: "%{text}",
          textfont: { size: 9 },
          hovertemplate: "<b>%{y}</b><br>%{x}: %{z:+.2f} pp against its asset class<extra></extra>",
          colorbar: { ticksuffix: " pp", thickness: 10 },
          xgap: 1,
          ygap: 1,
        },
      ],
      layout: {
        height: Math.max(320, 110 + y.length * 22),
        yaxis: { autorange: "reversed", automargin: true, dtick: 1 },
        xaxis: { side: "top" },
        margin: { t: 40 },
      },
    };
  }, [rotationCats, rotation, rotLabel]);

  // --- Category matrix (trailing) ------------------------------------------------------
  const catParam = catScope === "All Asset Classes" ? "All" : catScope;
  const catQ = useQuery({
    queryKey: ["category-matrix", catParam, planType, optionType],
    queryFn: ({ signal }) => getCategoryMatrix(catParam, planType, optionType, signal),
  });
  const catMatrix = catQ.data;
  const catMatrixFiltered = useMemo(() => {
    // A row per (asset class, category): "Index Funds" alone appears under four classes,
    // and as a React key the repeats could duplicate or drop rows after a sort.
    const rows = (catMatrix ?? []).map((row) => ({ ...row, row_key: `${row["Asset Class"]}|${row["Category"]}` }));
    if (!debouncedCatSearch.trim()) return rows;
    const tokens = debouncedCatSearch.toLowerCase().match(/[a-z0-9]+/g) ?? [];
    return rows.filter((row) => {
      const hay = `${row["Asset Class"]} ${row["Category"]}`.toLowerCase();
      return tokens.every((t) => hay.includes(t));
    });
  }, [catMatrix, debouncedCatSearch]);

  return (
    <div className="mt-6 space-y-6">
      <div className="filter-box flex flex-wrap items-end gap-4">
        <Select
          label="Asset class"
          tip="Narrows which categories are shown. The market they are measured against is always the whole market."
          value={broadCat}
          onChange={onBroadCatChange}
          options={[{ value: "All Categories", label: "All asset classes" }, ...(stats?.asset_classes ?? [])]}
        />
        <label className="flex items-center gap-2 pb-1.5 text-xs font-medium" style={{ color: "var(--mf-muted)" }}>
          <input type="checkbox" checked={showSmallCats} onChange={(e) => setShowSmallCats(e.target.checked)} />
          Include categories with 3–4 funds
          <FormulaTooltip label="Small categories" description="A category's median over three or four funds is mostly those funds' own story. They are hidden by default; categories with fewer than 3 funds are never shown." />
        </label>
      </div>

      <QueryStatus query={rotationQ} what="category rotation" />
      {!rotation ? (
        rotationQ.isPending ? <p className="text-sm" style={{ color: "var(--mf-muted)" }}>Measuring category rotation...</p> : null
      ) : rotationCats.length === 0 ? (
        <Banner level="info">No categories with enough funds in this selection and window.</Banner>
      ) : (
        <>
          {rotationTooShort && (
            <Banner level="info">
              This window is too short to tell momentum from strength: the &quot;recent&quot; stretch (the last {rotation.recent_days} days) covers the whole window, so every
              category sits on the diagonal and none can be Weakening or Improving. Pick a window of a month or more.
            </Banner>
          )}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {ROTATION.map((q) => {
              const inQ = rotationCats.filter((c) => c.quadrant === q.key).sort((a, b) => (b.aum_cr ?? 0) - (a.aum_cr ?? 0));
              return (
                <QuadrantTile
                  key={q.key}
                  label={q.key}
                  count={inQ.length}
                  share={null}
                  color={q.color}
                  about={q.about}
                  active={rotPick === q.key}
                  onClick={() => setRotPick(rotPick === q.key ? "All" : q.key)}
                  sub={inQ.slice(0, 3).map((c) => rotLabel(c)).join(", ")}
                />
              );
            })}
          </div>

          <Card
            title="Which categories are gaining or losing leadership"
            basis="window"
            about={`Each bubble is a category, sized by its assets (AUM). Right/left: its median fund's return over the window minus the whole market's median. Up/down: the same over the window's last ${rotation.recent_days} days. A category on the right that has dropped below the line was strong but has faded lately (Weakening). One on the left above the line has been ahead lately after a weak window (Improving). Each fund counts once (its Direct plan), and IDCW plans are left out.`}
            caption={`Market median: ${formatSignedPct(rotation.market_median, 2)} over the window, ${formatSignedPct(rotation.market_recent_median, 2)} over its last ${rotation.recent_days} days. Labels on the 14 largest categories by assets; hover for the rest.`}
          >
            <PlotlyChart figure={rrgFigure} />
          </Card>

          <Card
            title={`Category leadership, ${rotation.unit ?? "month"} by ${rotation.unit ?? "month"}`}
            basis="window"
            about={`How far each category ran ahead of (green) or behind (red) its own asset class in each ${rotation.unit ?? "month"}, in percentage points: Mid Cap against all Equity, Gilt against all Debt. Against its own class, not the market, so a falling market does not paint every equity category red: what shows is which categories led. Each category and class is an index of all its funds, each counted once (its Direct plan when all plans are shown) from the first month it was priced at the month's start, closed funds included, held through each month; a fund-month that moved over 10x is a figure AMFI got wrong and is left out. Months for a window up to about a year, quarters up to four years, calendar years beyond. Only periods that begin inside the window; a category with under 3 funds at a period's start shows nothing for it.`}
            caption={`Sorted by the category's return over the whole window, best first.${rotation.partial_last ? " * runs only to the window's end." : ""}`}
          >
            {rotation.periods.length ? (
              <PlotlyChart figure={heatFigure} />
            ) : (
              <Banner level="info">This window holds no whole {rotation.unit ?? "month"}: pick a window of a month or more to compare categories period by period.</Banner>
            )}
          </Card>

          <Card
            title={rotPick === "All" ? "Every category" : `${rotPick} categories`}
            basis="window"
            about="All the figures behind the charts. Click a tile above to show only its categories, and click it again to show all."
          >
            <DataTable
              // Unique per (asset class, category): "Index Funds" appears under several classes.
              keyField="row_key"
              rows={rotationListed.map((c) => ({ ...c, label: rotLabel(c), row_key: `${c.asset_class}|${c.category}` }))}
              columns={[
                { key: "asset_class", label: "Asset class" },
                { key: "label", label: "Category" },
                { key: "quadrant", label: "Rotation", render: (_r, v) => (v ? <span style={{ color: ROTATION.find((q) => q.key === v)?.color }}>{String(v)}</span> : "-"), tooltip: "Leading, Weakening, Lagging or Improving: see the tiles above." },
                { key: "funds", label: "Funds", format: "number", decimals: 0, tooltip: "Distinct funds priced across the window (Direct and Regular plans count once)." },
                { key: "aum_cr", label: "AUM", render: (_r, v) => formatCrore(v as number | null), tooltip: "The category's assets as AMFI reports them." },
                { key: "median_return", label: "Window", render: (_r, v) => toned(v as number, signed2(v)), tooltip: "Median fund's return over the whole window." },
                { key: "recent_median_return", label: `Last ${rotation.recent_days}D`, render: (_r, v) => toned(v as number | null, signed2(v)), tooltip: "Median fund's return over the window's closing stretch (its last third)." },
                { key: "strength_pp", label: "Strength", render: (_r, v) => formatPp(v as number), tooltip: "Window median minus the market's window median." },
                { key: "momentum_pp", label: "Momentum", render: (_r, v) => formatPp(v as number | null), tooltip: "Recent median minus the market's recent median." },
                { key: "pct_up", label: "Funds up", format: "pct", decimals: 0, tooltip: "Share of the category's funds with a positive return over the window: how broad the move was." },
                { key: "p25_return", label: "Middle half", sortValue: (r) => (r.p75_return as number) - (r.p25_return as number), render: (r) => `${signed2(r.p25_return)} to ${signed2(r.p75_return)}`, tooltip: "The range of the middle 50% of funds (25th to 75th percentile). Wide = picking the fund matters more than picking the category. Unlike max minus min, one odd fund cannot stretch it." },
                { key: "median_vol", label: "Volatility", render: (_r, v) => (v == null ? "-" : `${(v as number).toFixed(2)}%`), tooltip: "Median fund's annualised volatility." },
                { key: "median_drawdown", label: "Max drawdown", render: (_r, v) => signed2(v), tooltip: "Median fund's worst peak-to-trough fall inside the window." },
                { key: "avg_ter", label: "Avg TER %", render: (_r, v) => formatTer(v as number | null), tooltip: "Mean expense ratio of the category's funds (Direct plans where a fund has one)." },
              ]}
            />
          </Card>
        </>
      )}

      <Card
        title="Category performance matrix"
        basis="trailing"
        about="Every SEBI category, one row each: how many live funds, their assets, the typical cost and the median fund's trailing returns. Also shown: how far the median fund sits below its 52-week high, and the best and worst single funds over 30 days."
        caption="Trailing windows as of the latest NAV date, independent of the date picker. Over Growth-type plans; 1Y only counts funds at least a year old."
      >
        <div className="filter-box flex flex-wrap items-center gap-4">
          <PillRadio options={["All Asset Classes", ...(stats?.asset_classes ?? [])]} value={catScope} onChange={onCatScopeChange} />
          <input
            type="text"
            placeholder="Filter categories in any order (e.g. small cap, liquid)..."
            value={catSearch}
            onChange={(e) => setCatSearch(e.target.value)}
            className="min-w-[260px] flex-1 rounded-lg border px-3 py-1.5 text-sm"
            style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)", color: "var(--mf-fg)" }}
          />
        </div>
        <div className="mt-3 space-y-2">
          <QueryStatus query={catQ} what="the category matrix" />
          {catMatrix ? (
            <DataTable keyField="row_key" columns={CAT_MATRIX_COLUMNS} rows={catMatrixFiltered as CategoryMatrixRow[]} />
          ) : catQ.isPending ? (
            <Banner level="info">Loading…</Banner>
          ) : null}
        </div>
      </Card>
    </div>
  );
}
