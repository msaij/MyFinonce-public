"use client";

/** The Overview: the headline tiles, then tabs that each answer one question, from the whole
 *  market down to single funds, ending with Compare & Simulate for funds you pick. Each tab is
 *  its own component in components/overview/; this page holds what they share: the tiles, the
 *  URL-synced filters and the tab bar. */

import { Suspense, useEffect, useState } from "react";
import { useQuery, keepPreviousData } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";

import { AppShell } from "@/components/layout/AppShell";
import { AllFundsTab } from "@/components/overview/AllFundsTab";
import { CategoriesTab } from "@/components/overview/CategoriesTab";
import { CompareSimulateTab } from "@/components/overview/CompareSimulateTab";
import { FundsTab } from "@/components/overview/FundsTab";
import { DEFAULT_HORIZON, HORIZON_LABELS, MarketTab } from "@/components/overview/MarketTab";
import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { QueryStatus } from "@/components/shared/QueryStatus";
import { StatCard } from "@/components/shared/StatCard";
import { getOverviewStats, getPulseKpis } from "@/lib/api/overview";
import { formatDate, formatSignedPct, toneOf, toneOfShown } from "@/lib/format";
import { useUrlSync } from "@/lib/hooks";
import {
  type CompareSubTab,
  type FundsSubTab,
  type OverviewTab,
  VOL_LOOKBACKS,
  type VolLookback,
  breadthPct,
  classBreadthSummary,
  formatCrore,
  formatPp,
  pickOption,
  resolveCompareSubTab,
  resolveOverviewTab,
  windowDays,
} from "@/lib/overview";
import { useDateRangeStore } from "@/lib/stores/dateRange";

const MAIN_TABS: { id: OverviewTab; label: string; question: string }[] = [
  { id: "market", label: "📊 Market", question: "What moved, asset class by asset class: over the date window, and over trailing periods." },
  { id: "categories", label: "🔄 Categories", question: "Where leadership is moving between categories over the window, and every category's trailing record." },
  { id: "leaders", label: "🏆 Funds vs their peers", question: "Which funds are ahead of the funds they compete with over the window, and which fund houses are over a year." },
  { id: "funds", label: "📋 All Funds", question: "Every live scheme in one list." },
  { id: "compare", label: "⚖️ Compare & Simulate", question: "Up to eight funds you pick: side by side over one common period, or run together as a portfolio." },
];

export default function Home() {
  return (
    <Suspense fallback={<div className="p-6 text-sm">Loading Overview Dashboard...</div>}>
      <OverviewContent />
    </Suspense>
  );
}

function OverviewContent() {
  const searchParams = useSearchParams();
  // Old tab ids (pulse, rotation, quadrant) open the panels' new homes.
  const [initial] = useState(() => resolveOverviewTab(searchParams.get("tab"), searchParams.get("subTab")));

  const { start, end, planType, optionType } = useDateRangeStore();
  const [activeMainTab, setActiveMainTab] = useState<OverviewTab>(initial.tab);
  const [fundsSubTab, setFundsSubTab] = useState<FundsSubTab>(initial.subTab);
  const [compareSubTab, setCompareSubTab] = useState<CompareSubTab>(() =>
    initial.tab === "compare" ? resolveCompareSubTab(searchParams.get("subTab")) : "compare",
  );

  // A link to another tab while the Overview is already open (F then C) changes the URL
  // without remounting the page, so the tab follows it. The tab bar's
  // own clicks write the same value back through useUrlSync, so this never undoes one.
  const tabParam = searchParams.get("tab");
  useEffect(() => {
    const next = resolveOverviewTab(tabParam, null).tab;
    setActiveMainTab((current) => (current === next ? current : next));
  }, [tabParam]);

  // The filters a URL can carry. Values are kept only if they are one of the choices (pickOption).
  const [horizonChoice, setHorizonChoice] = useState(() => pickOption(searchParams.get("horizon"), HORIZON_LABELS, DEFAULT_HORIZON));
  const [catScope, setCatScope] = useState(() => searchParams.get("catScope") || "All Asset Classes");
  // Shared by the Funds filters and Category Rotation's asset-class picker.
  const [broadCat, setBroadCat] = useState(() => searchParams.get("broad_cat") || "All Categories");
  const [subCat, setSubCat] = useState(() => searchParams.get("sub_cat") || "All Sub-Categories");
  // The backend answers 422 to any other lookback, so an old ?vol_lookback=2Y bookmark falls back.
  const [volLookback, setVolLookback] = useState<VolLookback>(() => pickOption(searchParams.get("vol_lookback"), VOL_LOOKBACKS, "1Y"));
  const onBroadCatChange = (v: string) => {
    setBroadCat(v);
    setSubCat("All Sub-Categories");
  };

  useUrlSync({
    tab: activeMainTab !== "market" ? activeMainTab : undefined,
    horizon: horizonChoice !== DEFAULT_HORIZON ? horizonChoice : undefined,
    catScope: catScope !== "All Asset Classes" ? catScope : undefined,
    broad_cat: broadCat !== "All Categories" ? broadCat : undefined,
    sub_cat: subCat !== "All Sub-Categories" ? subCat : undefined,
    // Only where it means something: written on every tab, it made "?tab=quadrant" ambiguous.
    subTab:
      activeMainTab === "leaders" && fundsSubTab !== "alpha"
        ? fundsSubTab
        : activeMainTab === "compare" && compareSubTab !== "compare"
          ? compareSubTab
          : undefined,
    vol_lookback: volLookback !== "1Y" ? volLookback : undefined,
  });

  // Each query is kept whole (statsQ, ...) so every panel can tell failed from loading from
  // empty: before, a failed fetch read as "0 schemes" or "No funds match these filters".
  // No polling: these figures change with a sync, and DateRangePicker refetches everything
  // when one lands (data_version).
  const statsQ = useQuery({
    queryKey: ["overview-stats", planType, optionType],
    queryFn: ({ signal }) => getOverviewStats(planType, optionType, signal),
  });
  const stats = statsQ.data;

  const kpisQ = useQuery({
    queryKey: ["overview-pulse-kpis", planType, optionType, start, end],
    queryFn: ({ signal }) => getPulseKpis(start, end, planType, optionType, signal),
    enabled: !!start && !!end,
    placeholderData: keepPreviousData,
  });
  const kpis = kpisQ.data;

  // The window as requested; rotation's "recent" stretch is a share of it.
  const requestedSpan = start && end ? Math.round((new Date(end).getTime() - new Date(start).getTime()) / 86400000) : 0;
  const span = windowDays(kpis?.first_nav_date, kpis?.last_nav_date) ?? requestedSpan;
  const windowText = kpis?.first_nav_date && kpis?.last_nav_date ? `${formatDate(kpis.first_nav_date)} → ${formatDate(kpis.last_nav_date)}` : "";

  // The breadth and median tiles lead with equity: debt and cash funds rise in almost any
  // window, so over every class at once a sell-off read as mild. Each fund counts once.
  const eq = kpis?.headline;
  const eqBreadth = breadthPct(eq);
  const marketBreadth = breadthPct(kpis ? { funds: kpis.ranked_funds, advancers: kpis.advancers } : null);
  const otherClasses = classBreadthSummary(kpis?.by_asset_class, eq?.asset_class ?? undefined);

  const activeQuestion = MAIN_TABS.find((t) => t.id === activeMainTab)?.question;

  return (
    <AppShell>
      {/* No visible header: the top bar's Plan and Option boxes already show the filters. */}
      <h1 className="sr-only">Executive Market Overview & Alpha Intelligence</h1>

      {/* --- Executive KPI Bar --- */}
      {(statsQ.error || kpisQ.error) && (
        <div className="mb-4 space-y-2">
          <QueryStatus query={statsQ} what="market stats" />
          <QueryStatus query={kpisQ} what="headline figures for this window" />
        </div>
      )}
      <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
        <StatCard
          title="Schemes publishing NAVs"
          value={stats ? stats.active_schemes.toLocaleString() : statsQ.isError ? "-" : "..."}
          sub={stats ? `${stats.total_amcs} fund houses · ${stats.total_schemes.toLocaleString()} ever listed` : ""}
          tooltip={<FormulaTooltip label="Schemes publishing NAVs" description="Live schemes: every plan and option counts separately (a fund's Direct-Growth and Regular-IDCW are two schemes). Ever listed includes matured FMPs and wound-up schemes." />}
        />
        <StatCard
          title="Industry assets (AUM)"
          value={stats ? (stats.aum_total_cr ? formatCrore(stats.aum_total_cr) : "-") : statsQ.isError ? "-" : "..."}
          sub={stats ? (stats.aum_as_of ? `AMFI, as of ${formatDate(stats.aum_as_of)}` : "Syncs with the nightly AMFI refresh") : ""}
          tooltip={<FormulaTooltip label="Industry assets" description="Assets under management of every open-ended fund, as AMFI's fund-performance data reports them (in Rs crore, one figure per fund across all its plans). 1 lakh crore = 1,00,000 crore." />}
        />
        <StatCard
          title={`Equity breadth (${span}D)`}
          // "-" when nothing is ranked (0 of 0 is not 0% breadth) or the figures failed to load.
          value={kpis ? (eqBreadth != null ? `${eqBreadth.toFixed(1)}%` : "-") : kpisQ.isError ? "-" : "..."}
          sub={eq ? `Up ${eq.advancers.toLocaleString()} · Down ${eq.decliners.toLocaleString()} of ${eq.funds.toLocaleString()} equity funds` : ""}
          tone={toneOf((eq?.advancers ?? 0) - (eq?.decliners ?? 0))}
          tooltip={
            <FormulaTooltip
              // Opens below the icon: above, this long text ran off the top of the page.
              fixed
              label="Equity breadth"
              description={`Share of Indian equity funds whose NAV rose over the window${windowText ? ` (${windowText})` : ""}. Each fund counts once (its Direct plan when all plans are shown), priced across the whole window; IDCW plans are left out because a payout lowers the NAV and would count as a fall.${kpis ? ` Funds that launched, stopped pricing or went over a month without a NAV inside the window have no return over all of it and are left out too: ${kpis.excluded_partial_window.toLocaleString()} schemes here, so a long window describes only funds that existed when it opens.` : ""} Debt and cash funds rise in almost any window, so counted together with equity they hid how broad a fall was.${otherClasses ? ` Other classes: ${otherClasses}.` : ""}${marketBreadth != null ? ` Every class together: ${marketBreadth.toFixed(1)}% of ${kpis?.ranked_funds.toLocaleString()} funds.` : ""}`}
            />
          }
        />
        <StatCard
          title={`Median equity fund (${span}D)`}
          value={formatSignedPct(eq?.median_return ?? null, 2)}
          sub={`Mean ${formatSignedPct(eq?.mean_return ?? null, 2)} · All funds ${formatSignedPct(kpis?.median_return ?? null, 2)}`}
          tone={toneOfShown(eq?.median_return ?? null, 2)}
          tooltip={<FormulaTooltip label="Median equity fund" description="The middle equity fund's return over the window, among the same funds as Equity breadth. The mean is shown beside it: a gap between the two means a few funds moved a lot. All funds is the median over every asset class, each fund counted once." />}
        />
        <StatCard
          title="Top fund vs its peers"
          value={kpis?.top_alpha ? formatPp(kpis.top_alpha.return_pct) : "-"}
          sub={kpis?.top_alpha?.name ?? (kpis ? "No fund is ahead of its peers in this window" : "")}
          tone={kpis?.top_alpha ? toneOfShown(kpis.top_alpha.return_pct, 2) : "neutral"}
          tooltip={<FormulaTooltip label="Top fund vs its peers" description="The fund furthest ahead of its own peer group's median return over the window (same asset class, peer group and plan; 5+ peers). The peer group is the SEBI category, or for an index fund the index it tracks and for a sectoral fund its theme. A gap in percentage points, not its raw return. This tile covers the whole market whatever the Funds tab is filtered to." />}
        />
        <StatCard
          title={`Leading category (${span}D)`}
          value={kpis ? (kpis.leading_category?.name ?? "N/A") : kpisQ.isError ? "-" : "..."}
          sub={kpis?.leading_category ? `Median ${formatSignedPct(kpis.leading_category.return_pct, 2)} · ${kpis.leading_category.funds} funds${kpis.lagging_category ? ` · Weakest: ${kpis.lagging_category.name} ${formatSignedPct(kpis.lagging_category.return_pct, 2)}` : ""}` : ""}
          subTone={(kpis?.leading_category?.return_pct ?? 0) >= 0 ? "pos" : "neg"}
          tooltip={<FormulaTooltip label="Leading category" description="The category whose median fund did best over the window, among categories with at least 5 distinct funds. Each fund counts once in both the count and the median (its Direct plan when all plans are shown), as on Category Rotation." />}
        />
      </div>

      {/* --- Main Dashboard Navigation Tabs --- */}
      <div className="mt-6 flex flex-wrap gap-2 border-b pb-2" style={{ borderColor: "var(--mf-border)" }}>
        {MAIN_TABS.map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => setActiveMainTab(tab.id)}
            className="rounded-full px-4 py-2 text-sm font-semibold transition-all"
            style={{
              background: activeMainTab === tab.id ? "var(--mf-accent)" : "var(--mf-card-bg)",
              color: activeMainTab === tab.id ? "white" : "var(--mf-fg)",
              border: "1px solid var(--mf-border)",
            }}
          >
            {tab.label}
          </button>
        ))}
      </div>
      {activeQuestion && (
        <p className="mt-2 text-sm" style={{ color: "var(--mf-muted)" }}>
          {activeQuestion}
        </p>
      )}

      {/* Each tab fetches its own data while it is shown. */}
      {activeMainTab === "market" && (
        <MarketTab
          stats={stats}
          statsError={statsQ.isError}
          start={start}
          end={end}
          planType={planType}
          optionType={optionType}
          windowText={windowText}
          horizonChoice={horizonChoice}
          onHorizonChange={setHorizonChoice}
        />
      )}
      {activeMainTab === "categories" && (
        <CategoriesTab
          stats={stats}
          start={start}
          end={end}
          planType={planType}
          optionType={optionType}
          requestedSpan={requestedSpan}
          broadCat={broadCat}
          onBroadCatChange={onBroadCatChange}
          catScope={catScope}
          onCatScopeChange={setCatScope}
        />
      )}
      {activeMainTab === "leaders" && (
        <FundsTab
          stats={stats}
          statsError={statsQ.isError}
          start={start}
          end={end}
          planType={planType}
          optionType={optionType}
          span={span}
          windowText={windowText}
          broadCat={broadCat}
          onBroadCatChange={onBroadCatChange}
          subCat={subCat}
          onSubCatChange={setSubCat}
          subTab={fundsSubTab}
          onSubTabChange={setFundsSubTab}
          volLookback={volLookback}
          onVolLookbackChange={setVolLookback}
        />
      )}
      {activeMainTab === "funds" && <AllFundsTab planType={planType} optionType={optionType} />}
      {activeMainTab === "compare" && (
        <CompareSimulateTab
          start={start}
          end={end}
          planType={planType}
          optionType={optionType}
          subTab={compareSubTab}
          onSubTabChange={setCompareSubTab}
        />
      )}
    </AppShell>
  );
}
