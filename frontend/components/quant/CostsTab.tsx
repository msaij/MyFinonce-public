"use client";

import { FeeDragPanel } from "@/components/quant/FeeDragPanel";
import { StatCard } from "@/components/shared/StatCard";
import type { QuantAnalysisResult } from "@/lib/api/quant";
import { formatSignedPct, toneOf } from "@/lib/format";
import { formatTer } from "@/lib/holdings";

/** What the fund costs and what that cost takes away: its expense ratio, alpha before and
 *  after it, and the Direct plan against the Regular plan over 1 to 10 years. */
export function CostsTab({ result, feeDrag, loading }: { result: QuantAnalysisResult; feeDrag: Record<string, unknown> | undefined; loading: boolean }) {
  const { profile, benchmark } = result;
  const alpha = benchmark.available ? benchmark.metrics?.alpha_annualized_pct ?? null : null;
  return (
    <div className="mt-4 space-y-4">
      <div className="grid grid-cols-2 gap-4 md:grid-cols-3">
        <StatCard
          title="Expense ratio"
          value={profile.expense_ratio != null ? `${formatTer(profile.expense_ratio)}%` : "N/A"}
          sub={profile.ter_status === "official" ? "Official, charged every year" : "Not officially disclosed"}
        />
        <StatCard
          title="Alpha, after costs"
          value={alpha != null ? formatSignedPct(alpha, 2) : "N/A"}
          sub={benchmark.available ? `A year, vs ${benchmark.label}` : "No benchmark for this window"}
          tone={toneOf(alpha)}
        />
        <StatCard
          title="Alpha, before costs"
          value={result.gross_alpha_pct != null ? formatSignedPct(result.gross_alpha_pct, 2) : "N/A"}
          sub={result.gross_alpha_pct != null ? "What the manager earned before the fee" : "Needs an official expense ratio"}
          tone={toneOf(result.gross_alpha_pct)}
        />
      </div>
      <div>
        <h3 className="text-base font-bold" style={{ color: "var(--mf-fg)" }}>Direct plan against Regular plan</h3>
        <p className="mt-0.5 mb-3 text-xs" style={{ color: "var(--mf-muted)" }}>
          What ₹1,00,000 grew to in each plan of this fund, and what the Regular plan&apos;s extra commission cost.
        </p>
        {loading && !feeDrag ? <p className="text-xs" style={{ color: "var(--mf-muted)" }}>Loading...</p> : <FeeDragPanel data={feeDrag} />}
      </div>
    </div>
  );
}
