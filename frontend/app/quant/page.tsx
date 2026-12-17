"use client";

/** Quant analysis of one fund over the date window: a Summary, then Risk, Versus benchmark
 *  and Costs, each its own component in components/quant/. This page holds what they share:
 *  the fund, benchmark and risk-free controls, the URL, the requests and the warnings.
 *
 *  Until Nov 2026 this was ten tabs in one file. Monte Carlo, the factor-shock sliders and a
 *  dozen niche statistics were cut; the rest was merged into these four. The verdict is the
 *  fund's standing among its peers, from the same ranking the Overview shows. */

import { useState, Suspense } from "react";
import { useQuery, keepPreviousData } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";

import { AppShell } from "@/components/layout/AppShell";
import { BenchmarkTab } from "@/components/quant/BenchmarkTab";
import { CostsTab } from "@/components/quant/CostsTab";
import { RiskTab } from "@/components/quant/RiskTab";
import { SummaryTab } from "@/components/quant/SummaryTab";
import { Banner } from "@/components/shared/Banner";
import { SearchCombobox } from "@/components/shared/SearchCombobox";
import { ApiError } from "@/lib/api/client";
import { getFactorAttribution, getFeeDrag, getQuantAnalysis, getStressTest, getTailRisk, type BenchMode } from "@/lib/api/quant";
import { formatDate } from "@/lib/format";
import { useUrlSync } from "@/lib/hooks";
import { QUANT_TABS, QUANT_TAB_LABELS, type QuantTab, resolveQuantTab } from "@/lib/quant";
import { useDateRangeStore } from "@/lib/stores/dateRange";
import { useFilterStore } from "@/lib/stores/filters";

const SECTION = "quant";
/** Parag Parikh Flexi Cap, Direct Growth: a Growth plan, so its figures are sound out of the
 *  box. (The old default was an IDCW debt plan, whose payouts read as losses.) */
const DEFAULT_SCHEME_CODE = 122639;
const DEFAULT_RISK_FREE_PCT = 6.5;

const BENCH_MODES: { mode: BenchMode; label: string }[] = [
  { mode: "Category Benchmark (Synthesized Peer Average)", label: "Category average" },
  { mode: "Nifty 50 Index Fund Proxy", label: "Nifty 50 index fund" },
  { mode: "Custom Peer Mutual Fund", label: "Another fund" },
];
const CUSTOM_PEER: BenchMode = "Custom Peer Mutual Fund";

const positiveInt = (raw: string | null): number | undefined => {
  const n = Number(raw);
  return raw && Number.isInteger(n) && n > 0 ? n : undefined;
};

export default function QuantAnalysisPage() {
  return (
    <Suspense fallback={<div className="p-6 text-sm font-medium" style={{ color: "var(--mf-muted)" }}>Loading Quantitative Analysis...</div>}>
      <QuantAnalysisContent />
    </Suspense>
  );
}

function QuantAnalysisContent() {
  const searchParams = useSearchParams();
  const { start, end, planType, optionType } = useDateRangeStore();
  const getFilter = useFilterStore((s) => s.getFilter);
  const setFilter = useFilterStore((s) => s.setFilter);

  const [schemeCode, setSchemeCodeState] = useState<number>(
    () => positiveInt(searchParams.get("scheme_code")) ?? getFilter(SECTION, "scheme_code", DEFAULT_SCHEME_CODE),
  );
  const [benchMode, setBenchModeState] = useState<BenchMode>(() => {
    const asked = searchParams.get("bench_mode");
    return BENCH_MODES.find((b) => b.mode === asked)?.mode ?? BENCH_MODES[0].mode;
  });
  const [customPeerCode, setCustomPeerCodeState] = useState<number | undefined>(() => positiveInt(searchParams.get("custom_peer_code")));
  const [riskFreeRatePct, setRiskFreeRatePctState] = useState<number>(() => {
    const rf = Number(searchParams.get("rf"));
    return searchParams.get("rf") && Number.isFinite(rf) && rf >= 0 && rf <= 20 ? rf : DEFAULT_RISK_FREE_PCT;
  });
  // Old tab ids (intel, capm, montecarlo, ...) open the tab their content moved to.
  const [activeTab, setActiveTab] = useState<QuantTab>(() => resolveQuantTab(searchParams.get("tab")));

  useUrlSync(
    {
      scheme_code: schemeCode,
      tab: activeTab !== "summary" ? activeTab : undefined,
      bench_mode: benchMode !== BENCH_MODES[0].mode ? benchMode : undefined,
      custom_peer_code: benchMode === CUSTOM_PEER ? customPeerCode : undefined,
      rf: riskFreeRatePct !== DEFAULT_RISK_FREE_PCT ? riskFreeRatePct : undefined,
      // No start/end: the header's date picker puts the window in the URL itself (its preset,
      // or the dates of a custom range). Writing the dates here too turned every reloaded or
      // bookmarked Quant link into a custom range, app-wide, which stops the window following
      // new data.
    },
    300,
  );

  function setSchemeCode(code: number) {
    setSchemeCodeState(code);
    setFilter(SECTION, "scheme_code", code);
  }
  // Only the fund is remembered between visits. The benchmark, peer and risk-free rate live
  // in the URL; they were also written to the filter store, which nothing read back.
  const setBenchMode = setBenchModeState;
  const setCustomPeerCode = setCustomPeerCodeState;
  const setRiskFreeRatePct = setRiskFreeRatePctState;

  const windowReady = !!start && !!end;
  const enabled = windowReady && (benchMode !== CUSTOM_PEER || !!customPeerCode);

  // The main analysis feeds every tab. The others load when their tab is first opened.
  const mainQ = useQuery({
    queryKey: ["quant", schemeCode, start, end, benchMode, customPeerCode, riskFreeRatePct],
    queryFn: () => getQuantAnalysis(schemeCode, { startDate: start, endDate: end, benchMode, customPeerCode, riskFreeRatePct }),
    enabled,
    retry: false,
    placeholderData: keepPreviousData,
  });
  const result = mainQ.data;

  const tailQ = useQuery({
    queryKey: ["quant-tail", schemeCode, start, end, riskFreeRatePct],
    queryFn: () => getTailRisk(schemeCode, start, end, riskFreeRatePct),
    enabled: windowReady && activeTab === "risk",
    retry: false,
  });
  const stressQ = useQuery({
    queryKey: ["quant-stress", schemeCode],
    queryFn: () => getStressTest(schemeCode),
    enabled: activeTab === "risk",
    retry: false,
  });
  const factorsQ = useQuery({
    queryKey: ["quant-factors", schemeCode, start, end, riskFreeRatePct],
    queryFn: () => getFactorAttribution(schemeCode, start, end, riskFreeRatePct),
    // Equity funds only: on anything else the equity factors explain nothing.
    enabled: windowReady && activeTab === "benchmark" && result?.profile.scheme_code === schemeCode && result.plan.factors_apply,
    retry: false,
  });
  const feeQ = useQuery({
    queryKey: ["quant-fee-drag", schemeCode],
    queryFn: () => getFeeDrag(schemeCode),
    enabled: activeTab === "costs",
    retry: false,
  });

  const factorsError = !factorsQ.isError
    ? null
    : factorsQ.error instanceof ApiError && /Insufficient trading days|No NAV records/.test(factorsQ.error.message)
      ? "The style tilts need at least 60 trading days in the window."
      : "The style tilts are not available: the factor data for this window is incomplete.";

  const inputStyle = { borderColor: "var(--mf-border)", background: "var(--mf-card-bg)", color: "var(--mf-fg)" } as const;

  return (
    <AppShell>
      <h1 className="sr-only">Quantitative MF Analysis</h1>

      {/* The controls every tab shares. */}
      <div className="filter-box grid grid-cols-1 gap-3 md:grid-cols-6">
        <div className="flex flex-col gap-1 text-xs font-semibold md:col-span-3" style={{ color: "var(--mf-fg)" }}>
          <div className="flex items-center justify-between">
            <span>Fund</span>
            <span className="text-[0.7rem] font-bold" style={{ color: "var(--mf-accent)" }}>
              {planType} • {optionType}
            </span>
          </div>
          <SearchCombobox
            placeholder="Search fund name or AMFI code..."
            extraParams={{
              plan_type: planType !== "All Plans" ? planType : undefined,
              option_type: optionType !== "All Options" ? optionType : undefined,
            }}
            onSelect={(s) => setSchemeCode(s.scheme_code)}
          />
        </div>
        <label className="flex flex-col gap-1 text-xs font-semibold md:col-span-2" style={{ color: "var(--mf-fg)" }}>
          Benchmark
          <select value={benchMode} onChange={(e) => setBenchMode(e.target.value as BenchMode)} className="rounded-lg border px-2 py-1.5 text-sm font-medium" style={inputStyle}>
            {BENCH_MODES.map((b) => (
              <option key={b.mode} value={b.mode} className="bg-white text-slate-900">
                {b.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs font-semibold" style={{ color: "var(--mf-fg)" }}>
          Risk-free rate (%)
          <input
            type="number"
            step="0.05"
            min="0"
            max="20"
            value={riskFreeRatePct}
            onChange={(e) => setRiskFreeRatePct(Number(e.target.value))}
            className="rounded-lg border px-2 py-1.5 text-sm font-medium"
            style={inputStyle}
          />
        </label>
      </div>

      {benchMode === CUSTOM_PEER && (
        <div className="filter-box mt-2">
          <div className="flex flex-col gap-1 text-xs font-semibold" style={{ color: "var(--mf-fg)" }}>
            <span>Fund to measure against</span>
            <SearchCombobox placeholder="Search a fund to use as the benchmark..." onSelect={(s) => setCustomPeerCode(s.scheme_code)} />
          </div>
        </div>
      )}

      {benchMode === CUSTOM_PEER && !customPeerCode ? (
        <div className="mt-6">
          <Banner level="info">Pick the fund to measure against, above.</Banner>
        </div>
      ) : mainQ.isError ? (
        <div className="mt-6">
          <Banner level="warning">{mainQ.error instanceof ApiError ? mainQ.error.message : "Could not analyze this fund for the selected window."}</Banner>
        </div>
      ) : !result ? (
        <p className="mt-6 text-sm font-medium" style={{ color: "var(--mf-muted)" }}>
          Working out the fund&apos;s figures...
        </p>
      ) : (
        <>
          {/* Which fund, and how much of the window it covers. */}
          <div className="mt-3 flex flex-wrap items-center gap-2.5 text-xs font-medium" style={{ color: "var(--mf-muted)" }}>
            <span className="text-sm font-bold" style={{ color: "var(--mf-fg)" }}>{result.profile.display_name ?? result.profile.scheme_name}</span>
            <span>·</span>
            <span className="font-semibold" style={{ color: "var(--mf-fg)" }}>{result.profile.category ?? "Uncategorized"}</span>
            <span>·</span>
            <span>
              {result.coverage.n_trading_days} trading days ({formatDate(result.coverage.actual_start)} to {formatDate(result.coverage.actual_end)})
            </span>
            {mainQ.isFetching && <span>· Updating...</span>}
          </div>

          <div className="mt-2 space-y-2 empty:hidden">
            {result.plan.is_idcw && (
              <Banner level="warning">
                This is an IDCW plan. Every payout lowers its NAV, and the figures below count that as a loss, so returns, falls and ratios all look worse than the fund really did.{" "}
                {result.plan.growth_twin_code != null ? (
                  <button type="button" className="font-bold underline" onClick={() => setSchemeCode(result.plan.growth_twin_code as number)}>
                    Analyse its Growth plan instead
                  </button>
                ) : (
                  "Analyse its Growth plan instead."
                )}
              </Banner>
            )}
            {result.coverage.is_partial && (
              <Banner level="info">
                This fund&apos;s NAV history does not cover the whole window: the figures use the {result.coverage.n_trading_days} trading days it has.
              </Banner>
            )}
            {result.metrics.total_days < 330 && (
              <Banner level="info">Under a year of data: yearly rates and ratios are rough at this length. Read them as a description of the window.</Banner>
            )}
          </div>

          <div className="mt-5 flex flex-wrap gap-2 border-b pb-2" style={{ borderColor: "var(--mf-border)" }}>
            {QUANT_TABS.map((t) => (
              <button
                key={t}
                type="button"
                onClick={() => setActiveTab(t)}
                className="rounded-full px-4 py-2 text-sm font-semibold transition-all"
                style={{
                  background: activeTab === t ? "var(--mf-accent)" : "var(--mf-card-bg)",
                  color: activeTab === t ? "white" : "var(--mf-fg)",
                  border: "1px solid var(--mf-border)",
                }}
              >
                {QUANT_TAB_LABELS[t]}
              </button>
            ))}
          </div>

          {activeTab === "summary" && <SummaryTab result={result} />}
          {activeTab === "risk" && (
            <RiskTab result={result} drawdown={tailQ.isError ? null : tailQ.data?.tail_risk.drawdown} stress={stressQ.data} stressFailed={stressQ.isError} />
          )}
          {activeTab === "benchmark" && (
            <BenchmarkTab result={result} factors={factorsQ.data} factorsLoading={factorsQ.isFetching} factorsError={factorsError} />
          )}
          {activeTab === "costs" && <CostsTab result={result} feeDrag={feeQ.data} loading={feeQ.isFetching} />}
        </>
      )}
    </AppShell>
  );
}
