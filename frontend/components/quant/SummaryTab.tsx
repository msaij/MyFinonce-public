"use client";

import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { StatCard } from "@/components/shared/StatCard";
import type { QuantAnalysisResult } from "@/lib/api/quant";
import { formatSignedPct, toneOf } from "@/lib/format";
import { formatTer } from "@/lib/holdings";
import { colorForValue, SHARPE_THRESHOLDS } from "@/lib/metricThresholds";
import { QUADRANT_LABELS } from "@/lib/overview";
import { peerVerdict } from "@/lib/quant";
import { ChartCard, cardStyle, num, pctText } from "./ui";

/** The Overview quadrant's colours: green ahead and calmer, red behind and bumpier. */
const QUADRANT_TONE: Record<string, { bg: string; text: string }> = {
  [QUADRANT_LABELS.aheadCalmer]: { bg: "var(--mf-success-bg)", text: "var(--mf-success)" },
  [QUADRANT_LABELS.aheadBumpier]: { bg: "var(--mf-accent-bg)", text: "var(--mf-accent)" },
  [QUADRANT_LABELS.behindCalmer]: { bg: "rgba(71, 85, 105, 0.12)", text: "var(--mf-fg)" },
  [QUADRANT_LABELS.behindBumpier]: { bg: "var(--mf-danger-bg)", text: "var(--mf-danger)" },
};

/** Where the fund stands among its peers, the handful of numbers that matter, and its growth
 *  against the benchmark. Everything else is one tab away. */
export function SummaryTab({ result }: { result: QuantAnalysisResult }) {
  const { metrics, benchmark, profile } = result;
  const verdict = peerVerdict(result.peer_standing, result.plan.is_idcw);
  const tone = QUADRANT_TONE[verdict.headline] ?? { bg: "rgba(71, 85, 105, 0.12)", text: "var(--mf-fg)" };
  const alpha = benchmark.available ? benchmark.metrics?.alpha_annualized_pct ?? null : null;

  return (
    <div className="mt-4 space-y-4">
      <div className="rounded-xl border p-4 shadow-sm" style={cardStyle}>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-bold" style={{ color: "var(--mf-fg)" }}>Against its peers</span>
          <span className="rounded-full px-2.5 py-0.5 text-xs font-bold" style={{ backgroundColor: tone.bg, color: tone.text }}>
            {verdict.headline}
          </span>
          <FormulaTooltip
            label="Against its peers"
            description="The same ranking the Overview's Funds vs their peers tab shows for this window: the fund's return against its peer group's median, and its 1-year volatility against theirs. Peers are the same asset class, peer group and plan (the SEBI category; for an index fund the index it tracks, for a sectoral fund its theme). A description of the window, not a recommendation."
          />
        </div>
        <p className="mt-2 text-sm leading-relaxed" style={{ color: "var(--mf-fg)" }}>{verdict.detail}</p>
      </div>

      <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
        <StatCard
          title="Return"
          value={formatSignedPct(metrics.total_return_pct, 2)}
          sub={`${formatSignedPct(metrics.cagr_pct, 2)} a year · ${metrics.total_days} days`}
          tone={toneOf(metrics.total_return_pct)}
        />
        <StatCard title="Volatility" value={pctText(metrics.vol_annualized_pct)} sub="A year, from daily moves" />
        <StatCard
          title="Sharpe ratio"
          value={num(metrics.sharpe_ratio)}
          sub="Return per unit of risk"
          tone={colorForValue(metrics.sharpe_ratio, SHARPE_THRESHOLDS)}
          tooltip={
            <FormulaTooltip
              label="Sharpe ratio"
              formula="Sharpe = (Rp − Rf) / σp"
              description="Annualised return above the risk-free rate, per unit of annualised volatility. Above 1 is strong, above 0.5 good, below 0 the fund earned less than the risk-free rate."
            />
          }
        />
        <StatCard title="Worst fall" value={pctText(metrics.max_drawdown_pct)} sub="Peak to trough in the window" tone="neg" />
        <StatCard
          title="Alpha"
          value={alpha != null ? formatSignedPct(alpha, 2) : "N/A"}
          sub={benchmark.available ? `A year, vs ${benchmark.label}` : "No benchmark for this window"}
          tone={toneOf(alpha)}
          tooltip={
            <FormulaTooltip
              label="Alpha against the benchmark"
              description="The yearly return left over once the fund's sensitivity to the benchmark (its beta) is accounted for. Measured against the benchmark chosen above; the Versus benchmark tab has the detail."
            />
          }
        />
        <StatCard
          title="Expense ratio"
          value={profile.expense_ratio != null ? `${formatTer(profile.expense_ratio)}%` : "N/A"}
          sub={profile.ter_status === "official" ? "Official, a year" : "Not officially disclosed"}
        />
      </div>

      <ChartCard
        title="Growth over the window"
        note={benchmark.available ? `Cumulative return, with ${benchmark.label} for comparison.` : "Cumulative return."}
        figure={result.figures.cumulative_return}
      />
    </div>
  );
}
