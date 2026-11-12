"use client";

/** The Overview's Compare & Simulate tab: up to eight funds, set side by side (Head-to-Head)
 *  or run as a portfolio (Backtest). It was its own page, /compare, until Nov 2026; that
 *  address now redirects here with its funds and settings. */

import { useState } from "react";
import { useQuery, useQueries, keepPreviousData } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";

import { BacktestPanel } from "@/components/compare/BacktestPanel";
import { CompareTab } from "@/components/compare/CompareTab";
import { Banner } from "@/components/shared/Banner";
import { SearchCombobox } from "@/components/shared/SearchCombobox";
import { getNavHistory, getSchemeProfile } from "@/lib/api/schemes";
import { useUrlSync } from "@/lib/hooks";
import type { CompareSubTab } from "@/lib/overview";
import { useFilterStore } from "@/lib/stores/filters";

// The page's old section name, so the funds and amount saved there carry over.
const SECTION = "compare_simulate";
const DEFAULT_SCHEME_CODES = [122639, 118989];
// Nothing on the server enforces this -- the backtest endpoint and /api/schemes/nav-history
// both take an unbounded list of codes, and adding 14 funds to a one-year request measured
// at +270ms. The ceiling is legibility, not cost: eight is about as many overlapping NAV
// lines as distinct colours can still identify, and the Simulate tab needs one weight input
// per fund that all have to add to 100%. Past eight, the Screener's table compares funds
// better than overlaid lines do.
const MAX_SCHEMES = 8;

const SUB_TAB_LABELS: Record<CompareSubTab, string> = {
  compare: "Head-to-Head Comparison",
  backtest: "Portfolio Backtest",
};

export function CompareSimulateTab({
  start,
  end,
  planType,
  optionType,
  subTab,
  onSubTabChange,
}: {
  start: string;
  end: string;
  planType: string;
  optionType: string;
  subTab: CompareSubTab;
  onSubTabChange: (t: CompareSubTab) => void;
}) {
  const searchParams = useSearchParams();
  const getFilter = useFilterStore((s) => s.getFilter);
  const setFilter = useFilterStore((s) => s.setFilter);

  const [selectedCodes, setSelectedCodesState] = useState<number[]>(() => {
    const raw = searchParams.get("codes");
    const codes = raw
      ? raw
          .split(",")
          .map(Number)
          .filter((c, i, all) => Number.isInteger(c) && c > 0 && all.indexOf(c) === i)
      : getFilter(SECTION, "selected_scheme_codes", DEFAULT_SCHEME_CODES);
    // A shared link is not allowed past the picker's own ceiling.
    const capped = codes.slice(0, MAX_SCHEMES);
    return capped.length > 0 ? capped : DEFAULT_SCHEME_CODES;
  });
  const [investmentAmount, setInvestmentAmountState] = useState<number>(() => {
    const p = searchParams.get("amount");
    return p && !Number.isNaN(Number(p)) ? Number(p) : getFilter(SECTION, "investment_amount", 10000);
  });

  function setSelectedCodes(codes: number[]) {
    setSelectedCodesState(codes);
    setFilter(SECTION, "selected_scheme_codes", codes);
  }
  function setInvestmentAmount(v: number) {
    setInvestmentAmountState(v);
    setFilter(SECTION, "investment_amount", v);
  }
  function addScheme(code: number) {
    if (selectedCodes.includes(code) || selectedCodes.length >= MAX_SCHEMES) return;
    setSelectedCodes([...selectedCodes, code]);
  }
  function removeScheme(code: number) {
    setSelectedCodes(selectedCodes.filter((c) => c !== code));
  }
  function resetSelection() {
    setSelectedCodes(DEFAULT_SCHEME_CODES);
    setInvestmentAmount(10000);
  }

  // Profile only: /api/schemes/{code} also ships the fund's ENTIRE NAV history (thousands of
  // rows per fund), which this tab never reads -- it only needs the name.
  const profileQueries = useQueries({
    queries: selectedCodes.map((code) => ({
      queryKey: ["scheme-profile", code],
      queryFn: () => getSchemeProfile(code),
    })),
  });
  const profiles = profileQueries.map((q) => q.data).filter((p): p is NonNullable<typeof p> => !!p);
  const schemeNames = new Map(profiles.map((p) => [p.scheme_code, p.display_name ?? p.scheme_name]));

  const { data: navHistory } = useQuery({
    queryKey: ["compare-nav", selectedCodes, start, end],
    queryFn: ({ signal }) => getNavHistory(selectedCodes, start || undefined, end || undefined, signal),
    enabled: selectedCodes.length > 0 && !!start && !!end,
    placeholderData: keepPreviousData,
  });

  // The funds and amount go in the URL for sharing while this tab is open, and come out when
  // another tab opens (the filter store keeps them). The Overview syncs `tab` and `subTab`;
  // the Backtest's own inputs are synced by components/compare/BacktestPanel.tsx.
  useUrlSync(
    {
      codes: selectedCodes.length > 0 ? selectedCodes.join(",") : undefined,
      amount: investmentAmount !== 10000 ? investmentAmount : undefined,
    },
    0,
    { clearOnUnmount: true },
  );

  return (
    <div className="mt-4">
      {/* --- Shared fund selector --- */}
      <div className="filter-box">
        <div className="mb-2 flex items-center justify-between">
          <span className="text-sm" style={{ color: "var(--mf-muted)" }}>
            Select up to {MAX_SCHEMES} funds -- shared by both tabs below.
            {selectedCodes.length >= MAX_SCHEMES && (
              <span className="ml-2 text-xs font-semibold" style={{ color: "var(--mf-warning)" }}>
                {MAX_SCHEMES} of {MAX_SCHEMES} selected -- remove one to add another.
              </span>
            )}
            <span className="ml-2 inline-flex items-center gap-1.5 text-xs font-semibold" style={{ color: "var(--mf-accent)" }}>
              • Universe: {planType} / {optionType}
            </span>
          </span>
          <button type="button" onClick={resetSelection} className="rounded-lg border px-3 py-1.5 text-xs font-semibold hover:bg-slate-50 transition-colors" style={{ borderColor: "var(--mf-border)", color: "var(--mf-fg)" }}>
            Reset Selection
          </button>
        </div>
        <SearchCombobox
          placeholder="Search & add a fund (filtered by header Plan/Option)..."
          extraParams={{
            plan_type: planType !== "All Plans" ? planType : undefined,
            option_type: optionType !== "All Options" ? optionType : undefined,
          }}
          onSelect={(s) => addScheme(s.scheme_code)}
        />
        <div className="mt-2 flex flex-wrap gap-2">
          {selectedCodes.map((code) => (
            <span key={code} className="mf-pill mf-pill-neutral">
              {schemeNames.get(code) ?? code}
              <button type="button" onClick={() => removeScheme(code)} className="ml-2 font-bold">
                ×
              </button>
            </span>
          ))}
        </div>
      </div>

      {selectedCodes.length === 0 ? (
        <div className="mt-6">
          <Banner level="info">Please select at least 1 fund from the dropdown above to compare or simulate.</Banner>
        </div>
      ) : !navHistory ? null : navHistory.length === 0 ? (
        <div className="mt-6">
          <Banner level="warning">No historical NAV records for any selected fund in this time window. Widen the time horizon, or pick different funds.</Banner>
        </div>
      ) : (
        <>
          <div className="mt-6 flex gap-1.5 border-b pb-2" style={{ borderColor: "var(--mf-border)" }}>
            {(Object.keys(SUB_TAB_LABELS) as CompareSubTab[]).map((id) => (
              <button
                key={id}
                type="button"
                onClick={() => onSubTabChange(id)}
                className="rounded-full px-3 py-1.5 text-xs font-semibold"
                style={{ background: subTab === id ? "var(--mf-accent-bg)" : "transparent", color: subTab === id ? "var(--mf-accent)" : "var(--mf-fg)" }}
              >
                {SUB_TAB_LABELS[id]}
              </button>
            ))}
          </div>

          {subTab === "compare" && (
            <CompareTab codes={selectedCodes} start={start} end={end} amount={investmentAmount} onAmountChange={setInvestmentAmount} />
          )}
          {subTab === "backtest" && <BacktestPanel selectedCodes={selectedCodes} schemeNames={schemeNames} start={start} end={end} />}
        </>
      )}
    </div>
  );
}
