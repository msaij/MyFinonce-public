"use client";

import { Banner } from "@/components/shared/Banner";
import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { StatCard } from "@/components/shared/StatCard";
import type { DrawdownDetail, QuantAnalysisResult, StressTestResponse } from "@/lib/api/quant";
import { formatDate } from "@/lib/format";
import { colorForValue, SHARPE_THRESHOLDS, SORTINO_THRESHOLDS } from "@/lib/metricThresholds";
import { crisisRows } from "@/lib/quant";
import { ChartCard, cardStyle, num, pctText } from "./ui";

const days = (n: number | null | undefined) => (n == null ? "" : `${n} day${n === 1 ? "" : "s"}`);

/** How bumpy the ride was and how deep the falls went: the ratios, the worst fall with its
 *  dates, daily loss thresholds, volatility over time, and how the fund came through past
 *  crises. (These were the Risk, Drawdown, Tail Risk, Rolling and Stress tabs.) */
export function RiskTab({
  result,
  drawdown,
  stress,
  stressFailed,
}: {
  result: QuantAnalysisResult;
  /** The worst fall's dates: undefined until its request lands, null when it failed. */
  drawdown: DrawdownDetail | null | undefined;
  stress: StressTestResponse | undefined;
  stressFailed: boolean;
}) {
  const { metrics, figures } = result;
  const crises = crisisRows(stress?.scenarios);
  const fallDates =
    drawdown?.max_drawdown_peak_date && drawdown.max_drawdown_trough_date
      ? `${formatDate(drawdown.max_drawdown_peak_date)} to ${formatDate(drawdown.max_drawdown_trough_date)}`
      : "Deepest peak-to-trough fall";

  return (
    <div className="mt-4 space-y-4">
      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <StatCard title="Volatility" value={pctText(metrics.vol_annualized_pct)} sub="A year, from daily moves" />
        <StatCard
          title="Sharpe ratio"
          value={num(metrics.sharpe_ratio)}
          sub="Return per unit of total risk"
          tone={colorForValue(metrics.sharpe_ratio, SHARPE_THRESHOLDS)}
          tooltip={
            <FormulaTooltip
              label="Sharpe ratio"
              formula="\text{Sharpe} = \frac{R_p - R_f}{\sigma_p}"
              description="Annualised return above the risk-free rate, per unit of annualised volatility. Annualised on the number of NAVs the fund actually publishes a year, not a fixed 252."
            />
          }
        />
        <StatCard
          title="Sortino ratio"
          value={num(metrics.sortino_ratio)}
          sub="Return per unit of downside risk"
          tone={colorForValue(metrics.sortino_ratio, SORTINO_THRESHOLDS)}
          tooltip={
            <FormulaTooltip
              label="Sortino ratio"
              formula="\text{Sortino} = \frac{R_p - R_f}{\sigma_d}"
              description="Like Sharpe, but only the falls count as risk: a fund is not marked down for jumping up."
            />
          }
        />
        <StatCard
          title="Now below peak"
          value={pctText(metrics.current_drawdown_pct)}
          sub="Against the window's high"
          tone={metrics.current_drawdown_pct < -0.01 ? "warn" : "pos"}
        />
        <StatCard title="Worst fall" value={pctText(metrics.max_drawdown_pct)} sub={fallDates} tone="neg" />
        <StatCard
          title="Recovery"
          value={drawdown === undefined ? "..." : drawdown === null ? "N/A" : drawdown.recovered ? days(drawdown.drawdown_recovery_days) || "Recovered" : "Not yet"}
          sub={
            !drawdown
              ? ""
              : drawdown.recovered && drawdown.max_drawdown_recovery_date
                ? `Back at its peak on ${formatDate(drawdown.max_drawdown_recovery_date)}`
                : "Still below the peak before the worst fall"
          }
          tone={drawdown && !drawdown.recovered ? "warn" : ""}
        />
        <StatCard
          title="Bad day (1 in 20)"
          value={pctText(metrics.var_95_daily_pct)}
          sub="Daily VaR, 95%"
          tooltip={
            <FormulaTooltip
              label="Value at Risk, 95% daily"
              formula="\text{VaR}_{95} = Q_{0.05}(R_{\text{daily}})"
              description="On 19 days out of 20 in this window the fund lost less than this in a day. Read straight from the window's own daily returns; no bell curve is assumed."
            />
          }
        />
        <StatCard
          title="Average of the bad days"
          value={pctText(metrics.cvar_95_daily_pct)}
          sub="Daily CVaR, 95%"
          tooltip={
            <FormulaTooltip
              label="Conditional VaR (expected shortfall)"
              formula="\text{CVaR}_{95} = \mathbb{E}[R \mid R \le \text{VaR}_{95}]"
              description="The average loss on the worst 1-in-20 days: how bad it is once the VaR line is crossed."
            />
          }
        />
      </div>

      <ChartCard title="Falls from the peak" note="How far below its previous high the fund sat on each day. 0% is a new high." figure={figures.drawdown} />
      <ChartCard
        title="Volatility over time"
        note={`Annualised, over a rolling ${result.rolling_window} days${result.rolling_window === 10 ? " (30 needs more history than this window has)" : ""}.`}
        figure={figures.rolling_volatility}
      />

      <div className="rounded-xl border p-5 shadow-sm" style={cardStyle}>
        <h3 className="text-base font-bold" style={{ color: "var(--mf-fg)" }}>Past crises</h3>
        <p className="mt-0.5 text-xs" style={{ color: "var(--mf-muted)" }}>
          What actually happened to this fund in each crisis, from its whole NAV history, whatever window is selected above.
        </p>
        {stressFailed ? (
          <div className="mt-3">
            <Banner level="warning">The crisis replay could not be loaded.</Banner>
          </div>
        ) : !stress ? (
          <p className="mt-3 text-xs" style={{ color: "var(--mf-muted)" }}>Loading...</p>
        ) : crises.length === 0 ? (
          <p className="mt-3 text-sm" style={{ color: "var(--mf-muted)" }}>This fund has no NAVs covering any of the crises replayed (2020, 2022, 2024).</p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b" style={{ borderColor: "var(--mf-border)", color: "var(--mf-muted)" }}>
                  <th className="px-3 py-2 font-semibold">Crisis</th>
                  <th className="px-3 py-2 text-right font-semibold">Fund fell</th>
                  <th className="px-3 py-2 text-right font-semibold">Benchmark fell</th>
                  <th className="px-3 py-2 font-semibold">Peak to trough</th>
                  <th className="px-3 py-2 font-semibold">Recovery</th>
                </tr>
              </thead>
              <tbody>
                {crises.map((c) => (
                  <tr key={c.id ?? c.name} className="border-b last:border-b-0" style={{ borderColor: "var(--mf-border)" }}>
                    <td className="px-3 py-2.5 font-semibold" style={{ color: "var(--mf-fg)" }}>{c.name}</td>
                    <td className="px-3 py-2.5 text-right font-semibold tabular-nums mf-neg">{pctText(c.max_drawdown_pct)}</td>
                    <td className="px-3 py-2.5 text-right tabular-nums" style={{ color: "var(--mf-muted)" }}>{pctText(c.benchmark_drawdown_pct)}</td>
                    <td className="px-3 py-2.5" style={{ color: "var(--mf-muted)" }}>
                      {c.peak_date && c.trough_date ? `${formatDate(c.peak_date)} to ${formatDate(c.trough_date)}` : "-"}
                    </td>
                    <td className="px-3 py-2.5" style={{ color: "var(--mf-muted)" }}>
                      {c.recovered ? `${days(c.recovery_days)}${c.recovery_date ? `, by ${formatDate(c.recovery_date)}` : ""}` : "Not within the period checked"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
