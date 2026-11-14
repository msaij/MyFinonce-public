"use client";

import { Banner } from "@/components/shared/Banner";
import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { StatCard } from "@/components/shared/StatCard";
import type { FactorAttributionResponse, QuantAnalysisResult } from "@/lib/api/quant";
import { formatSignedPct, toneOf } from "@/lib/format";
import { ChartCard, cardStyle, num, pctText } from "./ui";

const FACTORS: { key: string; name: string; reads: (beta: number) => string }[] = [
  { key: "market", name: "Market (Nifty 50)", reads: (b) => (b > 1.05 ? "Moves more than the market" : b < 0.95 ? "Moves less than the market" : "Moves with the market") },
  { key: "size", name: "Size (mid and small caps)", reads: (b) => (b > 0 ? "Leans to smaller companies" : "Leans to large companies") },
  { key: "value", name: "Value", reads: (b) => (b > 0 ? "Leans to value stocks" : "Leans away from value stocks") },
  { key: "momentum", name: "Momentum", reads: (b) => (b > 0 ? "Leans to recent winners" : "Leans away from recent winners") },
];

/** The fund against the benchmark chosen in the toolbar (beta, alpha, how closely it tracks,
 *  what it captures of rises and falls), and, for equity funds, which way its style leans.
 *  (These were the CAPM and Factor tabs.) */
export function BenchmarkTab({
  result,
  factors,
  factorsLoading,
  factorsError,
}: {
  result: QuantAnalysisResult;
  factors: FactorAttributionResponse | undefined;
  factorsLoading: boolean;
  factorsError: string | null;
}) {
  const bench = result.benchmark;
  const m = bench.metrics;

  return (
    <div className="mt-4 space-y-4">
      {!bench.available || !m ? (
        <Banner level="warning">{bench.unavailable_reason ?? "Benchmark comparison is not available for this selection."}</Banner>
      ) : (
        <>
          <p className="text-xs font-medium" style={{ color: "var(--mf-muted)" }}>
            Measured against <b style={{ color: "var(--mf-fg)" }}>{bench.label}</b> over {m.common_trading_days} shared trading days.
          </p>
          <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
            <StatCard
              title="Beta"
              value={num(m.beta)}
              sub="Move per 1% benchmark move"
              tooltip={
                <FormulaTooltip
                  label="Beta"
                  formula="\beta = \frac{\text{Cov}(R_p, R_b)}{\text{Var}(R_b)}"
                  description="1.0 moves in step with the benchmark; above 1 swings more, below 1 swings less."
                />
              }
            />
            <StatCard
              title="Alpha, after costs"
              value={formatSignedPct(m.alpha_annualized_pct, 2)}
              sub="A year, beyond what beta explains"
              tone={toneOf(m.alpha_annualized_pct)}
            />
            <StatCard
              title="Alpha, before costs"
              value={result.gross_alpha_pct != null ? formatSignedPct(result.gross_alpha_pct, 2) : "N/A"}
              sub={result.gross_alpha_pct != null ? "Alpha plus the official expense ratio" : "Needs an official expense ratio"}
              tone={toneOf(result.gross_alpha_pct)}
            />
            <StatCard title="Explained by benchmark" value={pctText(m.r_squared * 100, 0)} sub="R², share of daily moves" />
            <StatCard
              title="Tracking error"
              value={pctText(m.tracking_error_pct)}
              sub="A year, drift from the benchmark"
              tooltip={
                <FormulaTooltip
                  label="Tracking error"
                  formula="\text{TE} = \sigma(R_p - R_b)"
                  description="How much the fund's daily return wanders from the benchmark's, annualised. Low for an index fund; higher means more active bets."
                />
              }
            />
            <StatCard
              title="Information ratio"
              value={num(m.information_ratio)}
              sub="Extra return per unit of drift"
              tooltip={<FormulaTooltip label="Information ratio" description="Return above the benchmark divided by the tracking error: whether the active bets paid for the drift they caused." />}
            />
            <StatCard title="Rises captured" value={pctText(m.up_market_capture_pct, 1)} sub="Of the benchmark's up days" tone={m.up_market_capture_pct >= 100 ? "pos" : ""} />
            <StatCard title="Falls captured" value={pctText(m.down_market_capture_pct, 1)} sub="Of the benchmark's down days" tone={m.down_market_capture_pct <= 100 ? "pos" : "warn"} />
          </div>
          <ChartCard
            title="Rises and falls captured"
            note="Above 100% on the left and below 100% on the right is the shape to want: more of the rises, less of the falls."
            figure={result.figures.capture}
          />
        </>
      )}

      <div className="rounded-xl border p-5 shadow-sm" style={cardStyle}>
        <div className="flex items-center gap-1.5">
          <h3 className="text-base font-bold" style={{ color: "var(--mf-fg)" }}>Style tilts</h3>
          <FormulaTooltip
            label="Four-factor model"
            formula="R_i - R_f = \alpha + \beta_{mkt} MKT + \beta_{smb} SMB + \beta_{hml} HML + \beta_{wml} WML + \epsilon"
            description="A regression of the fund's daily returns on four Indian equity factors: the market (a Nifty 50 index fund), size (mid and small-cap funds' average minus large-cap), value and momentum. The factors are built from fund categories and index funds, not from stock-level data, so read the tilts as directions, not precise weights. Needs 60 shared trading days."
          />
        </div>
        {!result.plan.factors_apply ? (
          <p className="mt-2 text-sm" style={{ color: "var(--mf-muted)" }}>
            Not shown for this fund ({result.plan.asset_class}). The factors are equity factors: on a debt, liquid or gold fund they explain almost none of its moves.
          </p>
        ) : factorsError ? (
          <div className="mt-3">
            <Banner level="warning">{factorsError}</Banner>
          </div>
        ) : !factors ? (
          <p className="mt-2 text-xs" style={{ color: "var(--mf-muted)" }}>{factorsLoading ? "Working out the tilts..." : "Not available for this window."}</p>
        ) : (
          <>
            <p className="mt-1 text-xs" style={{ color: "var(--mf-muted)" }}>
              Together the factors explain {(factors.regression.r_squared * 100).toFixed(0)}% of the fund&apos;s daily moves. What they leave over is{" "}
              {formatSignedPct(factors.regression.alpha_annualized_pct, 2)} a year
              {(factors.regression.p_values?.alpha ?? 1) < 0.05 ? ", a gap too large to be chance alone." : ", which is within what chance alone would give over this window."}
            </p>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b" style={{ borderColor: "var(--mf-border)", color: "var(--mf-muted)" }}>
                    <th className="px-3 py-2 font-semibold">Factor</th>
                    <th className="px-3 py-2 text-right font-semibold">Tilt (beta)</th>
                    <th className="px-3 py-2 font-semibold">Reads as</th>
                  </tr>
                </thead>
                <tbody>
                  {FACTORS.filter((f) => factors.regression.factor_betas[f.key] != null).map((f) => {
                    const beta = factors.regression.factor_betas[f.key];
                    const clear = (factors.regression.p_values?.[f.key] ?? 1) < 0.05;
                    return (
                      <tr key={f.key} className="border-b last:border-b-0" style={{ borderColor: "var(--mf-border)" }}>
                        <td className="px-3 py-2.5 font-semibold" style={{ color: "var(--mf-fg)" }}>{f.name}</td>
                        <td className="px-3 py-2.5 text-right font-semibold tabular-nums" style={{ color: clear ? "var(--mf-fg)" : "var(--mf-muted)" }}>{beta.toFixed(2)}</td>
                        <td className="px-3 py-2.5" style={{ color: clear ? "var(--mf-fg)" : "var(--mf-muted)" }}>
                          {clear ? f.reads(beta) : "No clear tilt in this window"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
