"use client";

import { useMemo } from "react";

import { PlotlyChart } from "@/components/shared/PlotlyChart";
import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { addMonths, durationLabel, monthsBetween, simulatePortfolio, type LoanResult, type LoanTerms } from "@/lib/calculators/loans";
import { NumInput, panel, pillStyle } from "../fields";
import { KINDS, LOAN_COLORS, standing, thisMonth, type Built, type LoanInput, type PlanInput } from "./model";
import { Choice, Dot, downloadCsv, labelCls, monthLabel, muted, pct, rupees, Tile } from "./ui";

export interface PortfolioEntry {
  loan: LoanInput;
  built: Built;
  /** The loan run on its own; null when its inputs have a problem. */
  result: LoanResult | null;
}

/**
 * All loans together: what goes out this month and how much is owed, how that changes until
 * the last loan ends, the EMI load against take-home pay, and a payoff plan that puts extra
 * money (and the EMIs of loans as they close) into one loan at a time.
 */
export function Portfolio({
  entries,
  income,
  setIncome,
  plan,
  setPlan,
  chartView,
  setChartView,
  basis,
  setBasis,
  onSelect,
}: {
  entries: PortfolioEntry[];
  income: number;
  setIncome: (v: number) => void;
  plan: PlanInput;
  setPlan: (p: PlanInput) => void;
  chartView: "owed" | "outgo";
  setChartView: (v: "owed" | "outgo") => void;
  basis: "calendar" | "financial";
  setBasis: (b: "calendar" | "financial") => void;
  onSelect: (id: string) => void;
}) {
  const now = thisMonth();
  const valid = useMemo(() => entries.filter((e): e is PortfolioEntry & { result: LoanResult } => !!e.result && !!e.built.terms), [entries]);
  const broken = entries.filter((e) => !e.result);
  const terms = useMemo(() => valid.map((e) => e.built.terms as LoanTerms), [valid]);
  const planned = useMemo(
    () => (plan.on && terms.length ? simulatePortfolio(terms, { extra: plan.extra, strategy: plan.strategy, rollover: plan.rollover, from: now }) : null),
    [plan.on, plan.extra, plan.strategy, plan.rollover, terms, now]
  );
  const base = useMemo(() => valid.map((e) => e.result), [valid]);
  const shown = planned ?? base;

  const stand = shown.map((r) => standing(r.rows, r.disbursements, now));
  const dueNow = stand.reduce((s, x) => s + x.dueNow, 0);
  const owed = stand.reduce((s, x) => s + x.owed, 0);
  const interestLeft = stand.reduce((s, x) => s + x.interestLeft, 0);
  const lastOf = (rs: LoanResult[]) => rs.map((r) => r.rows.at(-1)?.month ?? "").sort().at(-1) ?? "";
  const debtFree = lastOf(shown);
  const baseDebtFree = lastOf(base);
  const baseInterest = base.reduce((s, r) => s + r.totalInterest, 0);
  const plannedInterest = planned ? planned.reduce((s, r) => s + r.totalInterest, 0) : baseInterest;
  const planExtra = planned ? planned.reduce((s, r) => s + r.planPrepaid, 0) : 0;
  const ratio = Number.isFinite(income) && income > 0 ? dueNow / income : null;
  // The rate each loan is charged now: a floating loan's latest, a flat loan's reducing equivalent.
  const rateNow = (r: LoanResult) => r.rows.filter((x) => x.month <= now).at(-1)?.rate ?? r.effectiveRate;

  // Months from the first loan's first row to the last loan's last row.
  const months = useMemo(() => {
    const all = shown.flatMap((r) => (r.rows.length ? [r.rows[0].month, r.rows[r.rows.length - 1].month] : [])).sort();
    if (!all.length) return [];
    const out: string[] = [];
    for (let m = addMonths(all[0], -1); m <= all[all.length - 1]; m = addMonths(m, 1)) out.push(m);
    return out;
  }, [shown]);

  /** One loan's value per month: owed at the month's end, or paid in it. */
  const series = (r: LoanResult, what: "owed" | "outgo") => {
    const byMonth = new Map(r.rows.map((x) => [x.month, x]));
    const plain = !r.rows.some((x) => x.disbursed > 0); // its disbursement month has no row
    let last = 0;
    return months.map((m) => {
      const row = byMonth.get(m);
      if (what === "outgo") return row ? Math.round(row.emi + row.prepayment + row.gst) : 0;
      if (row) last = row.balance;
      else if (plain && r.disbursements[0]?.month === m) last = r.disbursed;
      else if (r.rows.length && m > r.rows[r.rows.length - 1].month) last = 0;
      return Math.round(last);
    });
  };

  const figure = useMemo(() => {
    const x = months.map((m) => `${m}-01`);
    const data: Record<string, unknown>[] = valid.map((e, i) => ({
      type: "scatter",
      mode: "lines",
      name: e.loan.name || KINDS[e.loan.kind].label,
      x,
      y: series(shown[i], chartView),
      stackgroup: "loans",
      line: { color: LOAN_COLORS[e.loan.color], width: 1, shape: chartView === "outgo" ? "hv" : "linear" },
      fillcolor: `${LOAN_COLORS[e.loan.color]}B3`,
      hovertemplate: `${(e.loan.name || KINDS[e.loan.kind].label).replace(/</g, "")}: Rs %{y:,.0f}<extra></extra>`,
    }));
    if (planned && chartView === "owed") {
      const each = base.map((r) => series(r, "owed"));
      const totals = months.map((_, k) => each.reduce((s, ys) => s + ys[k], 0));
      data.push({ type: "scatter", mode: "lines", name: "Total without the plan", x, y: totals, line: { color: "#94A3B8", width: 2, dash: "dash" }, hovertemplate: "Without the plan: Rs %{y:,.0f}<extra></extra>" });
    }
    const inRange = months.length && now >= months[0] && now <= months[months.length - 1];
    return {
      data,
      layout: {
        height: 340,
        hovermode: "x unified",
        legend: { orientation: "h", traceorder: "normal", yanchor: "bottom", y: 1.02, xanchor: "left", x: 0 },
        xaxis: { type: "date", showgrid: false, hoverformat: "%b %Y" },
        yaxis: { showgrid: true, gridcolor: "rgba(100,116,139,0.18)", tickprefix: "Rs ", separatethousands: true, rangemode: "tozero" },
        shapes: inRange ? [{ type: "line", xref: "x", yref: "paper", x0: `${now}-01`, x1: `${now}-01`, y0: 0, y1: 1, line: { color: "#64748B", width: 1, dash: "dot" } }] : [],
        annotations: inRange ? [{ x: `${now}-01`, y: 1, xref: "x", yref: "paper", text: "Today", showarrow: false, yanchor: "bottom", font: { size: 10, color: "#64748B" } }] : [],
        margin: { t: 30, l: 80 },
      },
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [months, valid, shown, chartView, planned, base, now]);

  // Year by year, all loans together.
  const years = useMemo(() => {
    const out: { label: string; paid: number; interest: number; prepaid: number; owed: number }[] = [];
    const owedSeries = shown.map((r) => series(r, "owed"));
    const byMonth = shown.map((r) => new Map(r.rows.map((x) => [x.month, x])));
    months.forEach((m, k) => {
      const [y, mo] = m.split("-").map(Number);
      const fy = mo >= 4 ? y : y - 1;
      const label = basis === "calendar" ? String(y) : `FY ${fy}-${String((fy + 1) % 100).padStart(2, "0")}`;
      let g = out[out.length - 1];
      if (!g || g.label !== label) out.push((g = { label, paid: 0, interest: 0, prepaid: 0, owed: 0 }));
      for (const rowsOf of byMonth) {
        const row = rowsOf.get(m);
        if (row) {
          g.paid += row.emi + row.prepayment + row.gst;
          g.interest += row.interest - row.capitalised;
          g.prepaid += row.prepayment;
        }
      }
      g.owed = owedSeries.reduce((s, ys) => s + ys[k], 0);
    });
    return out.filter((g) => g.paid > 0 || g.owed > 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [months, shown, basis]);

  const csv = () => {
    const names = valid.map((e) => (e.loan.name || KINDS[e.loan.kind].label).replace(/[",]/g, " "));
    const paid = shown.map((r) => series(r, "outgo"));
    const owedS = shown.map((r) => series(r, "owed"));
    downloadCsv("all-loans.csv", [
      ["Month", ...names.map((n) => `${n} paid`), ...names.map((n) => `${n} owed`), "Total paid", "Total owed"],
      ...months.map((m, k) => [m, ...paid.map((p) => p[k]), ...owedS.map((o) => o[k]), paid.reduce((s, p) => s + p[k], 0), owedS.reduce((s, o) => s + o[k], 0)]),
    ]);
  };

  // Which open loan the plan pays first, second...: the order it would pick today.
  const order = useMemo(() => {
    const open = valid.map((e, i) => ({ id: e.loan.id, rate: e.built.terms?.planRate ?? rateNow(base[i]), owed: standing(base[i].rows, base[i].disbursements, now).owed, ended: !!base[i].rows.length && base[i].rows[base[i].rows.length - 1].month < now })).filter((x) => !x.ended);
    open.sort(plan.strategy === "avalanche" ? (a, b) => b.rate - a.rate || a.owed - b.owed : (a, b) => a.owed - b.owed || b.rate - a.rate);
    return new Map(open.map((x, i) => [x.id, i + 1]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [valid, base, plan.strategy, now]);

  const band = ratio === null ? null : ratio <= 0.3 ? { tone: "var(--mf-success)", text: "Comfortable" } : ratio <= 0.5 ? { tone: "var(--mf-warning)", text: "Stretched" } : { tone: "var(--mf-danger)", text: "High" };

  return (
    <div className="space-y-5">
      {broken.length > 0 && (
        <div className="mf-banner mf-banner-warning">
          Left out until fixed:{" "}
          {broken.map((e, i) => (
            <span key={e.loan.id}>
              {i > 0 && "; "}
              <button type="button" className="font-semibold underline" onClick={() => onSelect(e.loan.id)}>
                {e.loan.name || KINDS[e.loan.kind].label}
              </button>{" "}
              ({e.built.problem})
            </span>
          ))}
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Tile label={`Paid in ${monthLabel(now)}`} value={rupees(dueNow)} sub="EMIs and GST due this month" tone="accent" />
        <Tile label="Still owed" value={rupees(owed)} sub={`across ${stand.filter((s) => s.owed > 0).length} running loan${stand.filter((s) => s.owed > 0).length === 1 ? "" : "s"}`} />
        <Tile label="Interest still to pay" value={rupees(interestLeft)} sub="from this month on" />
        <Tile label="Debt-free by" value={debtFree ? monthLabel(debtFree) : "-"} sub={!debtFree ? undefined : debtFree < now ? "every loan already paid off" : `in ${durationLabel(monthsBetween(now, debtFree) + 1)}`} />
      </div>

      <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(0,23rem)_minmax(0,1fr)]">
        <div className="space-y-5 rounded-xl border p-4" style={panel}>
          {/* ---- EMI load ---- */}
          <div>
            <div className="flex items-center justify-between gap-2">
              <span className={`flex items-center ${labelCls}`} style={muted}>
                Monthly take-home pay
                <FormulaTooltip
                  label="EMI load"
                  description="The share of take-home pay that goes to EMIs. Lenders call it FOIR and rarely lend past 50-60%; under 30% leaves room for savings and surprises. Optional, and kept in this browser only."
                />
              </span>
              <NumInput label="Monthly take-home pay" value={income} onChange={setIncome} placeholder="optional" />
            </div>
            {ratio !== null && band && (
              <div className="mt-2">
                <div className="h-2 w-full overflow-hidden rounded-full" style={{ background: "var(--mf-border)" }} role="img" aria-label={`EMIs take ${Math.round(ratio * 100)}% of take-home pay`}>
                  <div className="h-full rounded-full" style={{ width: `${Math.min(100, ratio * 100)}%`, background: band.tone }} />
                </div>
                <div className="mt-1 text-xs">
                  <b style={{ color: band.tone }}>{band.text}:</b> EMIs take {pct(ratio * 100, 1)} of take-home, leaving {rupees(Math.max(0, income - dueNow))} a month.
                  {ratio > 0.5 && " Most lenders will not approve another loan at this level."}
                </div>
              </div>
            )}
          </div>

          {/* ---- Payoff plan ---- */}
          <div className="border-t pt-4" style={{ borderColor: "var(--mf-border)" }}>
            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="flex items-center text-sm font-bold">
                Payoff plan
                <FormulaTooltip
                  label="Payoff plan"
                  description="Extra money each month, paid into one loan at a time on top of every EMI, from this month. When that loan is closed the money moves to the next. Each loan keeps its own prepayments as well."
                />
              </span>
              <input type="checkbox" checked={plan.on} onChange={(e) => setPlan({ ...plan, on: e.target.checked })} className="h-4 w-4 accent-blue-600" aria-label="Payoff plan" />
            </label>
            {!plan.on && <div className="text-[0.72rem]" style={muted}>Which loan to prepay first, and how soon you could be debt-free.</div>}
            {plan.on && (
              <div className="mt-3 space-y-3 text-sm">
                <div className="flex items-center justify-between gap-2">
                  <span className={labelCls} style={muted}>Extra every month</span>
                  <NumInput label="Plan extra every month" value={plan.extra} onChange={(v) => setPlan({ ...plan, extra: v })} />
                </div>
                <Choice
                  label="Pay first"
                  value={plan.strategy}
                  onChange={(v) => setPlan({ ...plan, strategy: v })}
                  options={[
                    ["avalanche", "Highest rate", "Saves the most interest"],
                    ["snowball", "Smallest balance", "Closes loans soonest"],
                  ]}
                />
                <label className="flex items-center justify-between gap-2">
                  <span className={labelCls} style={muted}>When a loan closes, add its EMI to the extra</span>
                  <input type="checkbox" checked={plan.rollover} onChange={(e) => setPlan({ ...plan, rollover: e.target.checked })} className="h-4 w-4 accent-blue-600" aria-label="Roll over closed EMIs" />
                </label>
                <p className="text-[0.72rem]" style={muted}>
                  Before prepaying, compare: paying off a loan at 9% earns a sure 9%, tax-free; money invested may earn more, or less. A home loan&apos;s interest cuts tax under the old
                  regime, so its real rate is lower than quoted; fixed-rate loans may charge for prepayment; a no-cost EMI is paid last, as closing it early can forfeit its
                  discount; and keep an emergency fund first.
                </p>
              </div>
            )}
          </div>
        </div>

        <div className="min-w-0 space-y-4">
          {planned && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <Tile label="Interest saved" value={rupees(baseInterest - plannedInterest)} sub={`${baseInterest ? (((baseInterest - plannedInterest) / baseInterest) * 100).toFixed(0) : 0}% of ${rupees(baseInterest)}`} tone="pos" />
              <Tile
                label="Debt-free earlier by"
                value={debtFree && baseDebtFree && monthsBetween(debtFree, baseDebtFree) > 0 ? durationLabel(monthsBetween(debtFree, baseDebtFree)) : "-"}
                sub={baseDebtFree ? `instead of ${monthLabel(baseDebtFree)}` : undefined}
                tone="pos"
              />
              <Tile label="Extra paid in" value={rupees(planExtra)} sub={planExtra ? `each Rs 1 saved Rs ${((baseInterest - plannedInterest) / planExtra).toFixed(2)}` : "nothing to prepay yet"} />
            </div>
          )}

          <div className="rounded-xl border p-3" style={panel}>
            <div className="flex flex-wrap items-center justify-between gap-2 px-1">
              <div className="flex items-center text-sm font-bold">
                {chartView === "owed" ? "Owed on each loan over time" : "Paid each month, by loan"}
                <FormulaTooltip
                  label="Chart"
                  description={
                    chartView === "owed"
                      ? "Each band is one loan, stacked: the top edge is everything you owe. With a payoff plan, the dashed line is the total without it."
                      : "What leaves your account each month: EMIs, prepayments and GST, by loan. Each step down is a loan ending."
                  }
                />
              </div>
              <div className="flex gap-1.5">
                {(
                  [
                    ["owed", "Owed"],
                    ["outgo", "Monthly outgo"],
                  ] as const
                ).map(([k, t]) => (
                  <button key={k} type="button" onClick={() => setChartView(k)} className="rounded-full border px-3 py-0.5 text-xs font-semibold" style={pillStyle(chartView === k)}>
                    {t}
                  </button>
                ))}
              </div>
            </div>
            <PlotlyChart figure={figure} />
          </div>
        </div>
      </div>

      {/* ---- The loans, side by side ---- */}
      <div className="rounded-xl border p-4" style={panel}>
        <h3 className="text-sm font-bold">Your loans</h3>
        <div className="mt-3 overflow-x-auto rounded-lg border" style={{ borderColor: "var(--mf-border)" }}>
          <table className="w-full whitespace-nowrap text-sm tabular-nums">
            <thead>
              <tr className="text-left text-xs font-bold uppercase" style={{ borderBottom: "1px solid var(--mf-border)" }}>
                <th className="px-3 py-2">Loan</th>
                <th className="px-3 py-2 text-right">Rate now</th>
                <th className="px-3 py-2 text-right">Paid this month</th>
                <th className="px-3 py-2 text-right">Still owed</th>
                <th className="px-3 py-2 text-right">Interest to come</th>
                <th className="px-3 py-2 text-right">Ends</th>
                {plan.on && <th className="px-3 py-2 text-right">Plan pays</th>}
              </tr>
            </thead>
            <tbody>
              {valid.map((e, i) => {
                const s = stand[i];
                const end = shown[i].rows.at(-1)?.month;
                const baseEnd = base[i].rows.at(-1)?.month;
                const n = order.get(e.loan.id);
                return (
                  <tr key={e.loan.id} style={{ borderBottom: "1px solid var(--mf-border)" }}>
                    <td className="px-3 py-2">
                      <button type="button" onClick={() => onSelect(e.loan.id)} className="flex items-center gap-2 text-left font-semibold" title="Open this loan">
                        <Dot color={LOAN_COLORS[e.loan.color]} />
                        <span>
                          {e.loan.name || KINDS[e.loan.kind].label}
                          <span className="block text-[0.68rem] font-normal" style={muted}>
                            {KINDS[e.loan.kind].icon} {KINDS[e.loan.kind].label}
                            {e.loan.method === "flat" ? `, ${pct(e.loan.rate)} flat` : ""}
                          </span>
                        </span>
                      </button>
                    </td>
                    <td className="px-3 py-2 text-right">
                      {pct(rateNow(shown[i]))}
                      {e.built.noCost && <div className="text-[0.68rem]" style={muted}>refunded: no-cost</div>}
                    </td>
                    <td className="px-3 py-2 text-right">{s.dueNow ? rupees(s.dueNow) : s.ended ? "paid off" : !s.started ? `from ${monthLabel(shown[i].rows[0]?.month ?? e.loan.start)}` : "-"}</td>
                    <td className="px-3 py-2 text-right">{rupees(s.owed)}</td>
                    <td className="px-3 py-2 text-right">{rupees(s.interestLeft)}</td>
                    <td className="px-3 py-2 text-right">
                      {end ? monthLabel(end) : "-"}
                      {planned && baseEnd && end && end < baseEnd && <div className="text-[0.68rem]" style={muted}>was {monthLabel(baseEnd)}</div>}
                    </td>
                    {plan.on && <td className="px-3 py-2 text-right">{n ? (n === 1 ? "1st" : n === 2 ? "2nd" : n === 3 ? "3rd" : `${n}th`) : "-"}</td>}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* ---- Year by year ---- */}
      {years.length > 0 && (
        <div className="rounded-xl border p-4" style={panel}>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-sm font-bold">All loans, year by year{planned ? ", with the plan" : ""}</h3>
            <div className="flex flex-wrap items-center gap-2">
              {(["calendar", "financial"] as const).map((b) => (
                <button key={b} type="button" onClick={() => setBasis(b)} className="rounded-full border px-3 py-1 text-xs font-semibold" style={pillStyle(basis === b)}>
                  {b === "calendar" ? "Calendar year" : "Financial year (Apr–Mar)"}
                </button>
              ))}
              <button type="button" onClick={csv} className="rounded-lg border px-3 py-1 text-xs font-semibold" style={{ borderColor: "var(--mf-border)" }}>
                Download month by month (.csv)
              </button>
            </div>
          </div>
          <div className="mt-3 overflow-x-auto rounded-lg border" style={{ borderColor: "var(--mf-border)" }}>
            <table className="w-full whitespace-nowrap text-sm tabular-nums">
              <thead>
                <tr className="text-left text-xs font-bold uppercase" style={{ borderBottom: "1px solid var(--mf-border)" }}>
                  <th className="px-3 py-2">{basis === "calendar" ? "Year" : "Financial year"}</th>
                  <th className="px-3 py-2 text-right">Paid</th>
                  <th className="px-3 py-2 text-right">of which interest</th>
                  <th className="px-3 py-2 text-right">Prepaid</th>
                  <th className="px-3 py-2 text-right">Owed at year end</th>
                </tr>
              </thead>
              <tbody>
                {years.map((y) => (
                  <tr key={y.label} style={{ borderBottom: "1px solid var(--mf-border)" }}>
                    <td className="px-3 py-2 font-semibold">{y.label}</td>
                    <td className="px-3 py-2 text-right">{rupees(y.paid)}</td>
                    <td className="px-3 py-2 text-right">{rupees(y.interest)}</td>
                    <td className="px-3 py-2 text-right">{y.prepaid ? rupees(y.prepaid) : "-"}</td>
                    <td className="px-3 py-2 text-right">{rupees(y.owed)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
