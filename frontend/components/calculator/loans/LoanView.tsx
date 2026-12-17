"use client";

import { Fragment, useMemo, useState } from "react";

import { PlotlyChart } from "@/components/shared/PlotlyChart";
import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { addMonths, allInRate, durationLabel, groupByYear, monthsBetween, taxDeductions, type LoanResult } from "@/lib/calculators/loans";
import { panel, pillStyle } from "../fields";
import { KINDS, standing, thisMonth, type Built, type LoanInput } from "./model";
import { downloadCsv, monthLabel, muted, pct, rupees, Tile } from "./ui";

// Validated for colour-vision deficiency and contrast (dataviz validator): principal blue,
// prepayment teal, interest amber. Light only, as the app has been since 2026-09-12.
const COLORS = { principal: "#2563EB", prepayment: "#0D9488", interest: "#D97706" };
// The "without prepayments" line is a reference, not a series: recessive grey, dashed.
const BASELINE = "#94A3B8";

/** One loan's results: the headline figures, where it stands today, a chart and the schedule. */
export function LoanView({
  loan: l,
  built,
  result,
  base,
  basis,
  setBasis,
  view,
  setView,
}: {
  loan: LoanInput;
  built: Built;
  result: LoanResult;
  /** The same loan without its prepayments, when it has any. */
  base: LoanResult | null;
  basis: "calendar" | "financial";
  setBasis: (b: "calendar" | "financial") => void;
  view: "balance" | "yearly";
  setView: (v: "balance" | "yearly") => void;
}) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const c = COLORS;
  const withPrepay = built.hasPrepay ? result : null;
  const interestOnly = l.repayment === "interest-only";
  const staged = l.stagedOn;
  const rows = result.rows;
  const emiRows = rows.filter((r) => r.phase === "emi");
  const years = useMemo(() => groupByYear(rows, basis), [rows, basis]);
  const taxKind = l.kind === "home" || l.kind === "education" ? l.kind : null;
  const tax = useMemo(() => (taxKind && basis === "financial" ? taxDeductions(rows, taxKind, l.start) : null), [taxKind, basis, rows, l.start]);
  const now = thisMonth();
  const today = standing(rows, result.disbursements, now);

  const lastMonth = rows.at(-1)?.month;
  const baseLast = base?.rows.at(-1)?.month;
  const saved = withPrepay && base ? base.totalInterest - withPrepay.totalInterest : 0;
  const earlier = withPrepay && lastMonth && baseLast ? monthsBetween(lastMonth, baseLast) : 0;
  const effect = l.effect;
  // "Reduce EMI" keeps the end date, unless the prepayments paid the whole loan off sooner.
  const closedEarly = effect === "emi" && !!withPrepay && !!base && withPrepay.rows.length < base.rows.length;
  const lateBy = emiRows.length - built.months; // a rate rise under "keep EMI"
  const charges = built.fees + result.totalGst;
  const allIn = useMemo(() => (l.feesOn || l.method === "flat" || built.noCost ? allInRate(built.inflows, rows) : null), [l.feesOn, l.method, built.noCost, built.inflows, rows]);
  const principalShare = result.disbursed / (result.disbursed + result.totalInterest || 1);
  const changedRate = rows.some((r) => r.rate !== result.effectiveRate);
  const showGst = result.totalGst > 0;

  const emiSub = (() => {
    if (withPrepay && effect === "emi" && !closedEarly && !interestOnly && base && Math.abs(withPrepay.finalEmi - base.fullEmi) > 1) return `drops to ${rupees(withPrepay.finalEmi)}`;
    if (result.fullEmiMonth > l.start && Math.abs(result.fullEmi - result.emi) > 1) return `from ${monthLabel(result.fullEmiMonth)}; ${rupees(result.emi)} at first`;
    if (!interestOnly && Math.abs(result.finalEmi - result.fullEmi) > 1 && !closedEarly) return `${result.finalEmi > result.fullEmi ? "rises" : "falls"} to ${rupees(result.finalEmi)}`;
    if (interestOnly) return `then ${rupees(result.disbursed)} at the end`;
    return `for ${emiRows.length} month${emiRows.length === 1 ? "" : "s"}`;
  })();

  const figure = useMemo(() => {
    if (view === "balance") {
      // A plain loan starts at its full amount the month before the first EMI; a staged one
      // climbs with each tranche.
      const points = (rs: LoanResult["rows"], from: LoanResult) => (staged ? rs : [{ month: addMonths(l.start, -1), balance: from.disbursed }, ...rs]);
      const line = (r: LoanResult, name: string, color: string, dash?: string) => {
        const pts = points(r.rows, r);
        return {
          type: "scatter",
          mode: "lines",
          name,
          x: pts.map((p) => `${p.month}-01`),
          y: pts.map((p) => Math.round(p.balance)),
          line: { color, width: 2, dash, shape: staged ? "hv" : "linear" },
          hovertemplate: `${name}: Rs %{y:,.0f}<extra></extra>`,
        };
      };
      const todayLine = today.started && !today.ended ? [{ type: "line", xref: "x", yref: "paper", x0: `${now}-01`, x1: `${now}-01`, y0: 0, y1: 1, line: { color: "#64748B", width: 1, dash: "dot" } }] : [];
      return {
        data: withPrepay && base ? [line(base, "Without prepayments", BASELINE, "dash"), line(withPrepay, "With prepayments", c.principal)] : [line(result, "Still owed", c.principal)],
        layout: {
          height: 330,
          hovermode: "x unified",
          showlegend: !!withPrepay,
          shapes: todayLine,
          annotations: todayLine.length ? [{ x: `${now}-01`, y: 1, xref: "x", yref: "paper", text: "Today", showarrow: false, yanchor: "bottom", font: { size: 10, color: "#64748B" } }] : [],
          legend: { orientation: "h", traceorder: "normal", yanchor: "bottom", y: 1.02, xanchor: "left", x: 0 },
          xaxis: { type: "date", showgrid: false, hoverformat: "%b %Y" },
          yaxis: { showgrid: true, gridcolor: "rgba(100,116,139,0.18)", tickprefix: "Rs ", separatethousands: true, rangemode: "tozero" },
          margin: { t: 30, l: 80 },
        },
      };
    }
    const bar = (name: string, key: "principal" | "prepayment" | "interest", color: string) => ({
      type: "bar",
      name,
      x: years.map((y) => y.label),
      // Interest accrued in a moratorium is not paid that year; it joins the principal.
      y: years.map((y) => Math.round(key === "interest" ? y.interest - y.capitalised : y[key])),
      marker: { color, line: { color: "rgba(0,0,0,0)", width: 0 } },
      hovertemplate: `${name}: Rs %{y:,.0f}<extra></extra>`,
    });
    const traces = [bar("Principal (EMI)", "principal", c.principal)];
    if (withPrepay) traces.push(bar("Prepayment", "prepayment", c.prepayment));
    traces.push(bar("Interest", "interest", c.interest));
    return {
      data: traces,
      layout: {
        barmode: "stack",
        bargap: 0.3,
        height: 330,
        hovermode: "x unified",
        legend: { orientation: "h", traceorder: "normal", yanchor: "bottom", y: 1.02, xanchor: "left", x: 0 },
        xaxis: { type: "category", showgrid: false, tickangle: years.length > 12 ? -45 : 0 },
        yaxis: { showgrid: true, gridcolor: "rgba(100,116,139,0.18)", tickprefix: "Rs ", separatethousands: true, rangemode: "tozero" },
        margin: { t: 30, l: 80 },
      },
    };
  }, [view, result, base, withPrepay, years, c, staged, l.start, today.started, today.ended, now]);

  const csv = () =>
    downloadCsv(`loan-schedule-${(l.name || KINDS[l.kind].label).replace(/[^A-Za-z0-9]+/g, "-").toLowerCase()}.csv`, [
      ["Instalment", "Month", "Phase", "Disbursed", "Payment", "Principal", "Interest", "Interest accrued", "Prepayment", "GST", "Rate %", "Balance"],
      ...rows.map((r) => [r.n || "", r.month, r.phase === "pre" ? "before EMIs" : "EMI", r.disbursed.toFixed(2), r.emi.toFixed(2), r.principal.toFixed(2), r.interest.toFixed(2), r.capitalised.toFixed(2), r.prepayment.toFixed(2), r.gst.toFixed(2), r.rate, r.balance.toFixed(2)]),
    ]);

  const toggle = (label: string) =>
    setOpen((s) => {
      const n = new Set(s);
      if (n.has(label)) n.delete(label);
      else n.add(label);
      return n;
    });

  // Cumulative share of the disbursed amount repaid, row by row.
  const paidOff = useMemo(() => {
    const m = new Map<string, number>();
    let repaid = 0;
    for (const r of rows) {
      repaid += r.principal + r.prepayment;
      m.set(r.month, result.disbursed ? Math.min(1, repaid / result.disbursed) : 0);
    }
    return m;
  }, [rows, result.disbursed]);

  const rowLabel = (r: LoanResult["rows"][number], prevRate: number) => {
    const bits: string[] = [];
    if (r.phase === "pre") bits.push(r.capitalised > 0 ? "interest accrues" : r.emi > 0 ? `pre-EMI ${rupees(r.emi)}` : "");
    else bits.push(`#${r.n} · ${interestOnly ? "pays" : "EMI"} ${rupees(r.emi)}`);
    if (r.disbursed > 0) bits.push(`disbursed ${rupees(r.disbursed)}`);
    if (r.rate !== prevRate) bits.push(`rate ${pct(r.rate)}`);
    return bits.filter(Boolean).join(" · ");
  };

  return (
    <div className="min-w-0 space-y-4">
      {today.started && !today.ended && (
        <div className="rounded-xl border px-3.5 py-2.5 text-sm" style={{ borderColor: "var(--mf-accent)", background: "var(--mf-accent-bg)" }}>
          <span className="font-bold">As of {monthLabel(now)}:</span> {rupees(today.owed)} still owed
          {emiRows.length > 0 && ` · ${today.emisPaid} of ${today.emisPaid + today.emisLeft} ${interestOnly ? "payments" : "EMIs"} paid`}
          {` · ${rupees(today.interestLeft)} of interest still to come`}
          {today.dueNow > 0 && ` · this month ${rupees(today.dueNow)}`}
        </div>
      )}
      {today.ended && (
        <div className="rounded-xl border px-3.5 py-2.5 text-sm" style={{ borderColor: "var(--mf-success)", background: "var(--mf-success-bg)" }}>
          Paid off in {lastMonth ? monthLabel(lastMonth) : "-"}.
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Tile label={interestOnly ? "Monthly interest" : "Monthly EMI"} value={rupees(result.fullEmi)} sub={emiSub} tone="accent" />
        <Tile
          label="Total interest"
          value={rupees(result.totalInterest)}
          sub={built.noCost ? "given back as the no-cost discount" : `${((result.totalInterest / (result.disbursed || 1)) * 100).toFixed(1)}% of the loan`}
        />
        <Tile
          label="Total payable"
          value={rupees(result.totalPayment + built.fees)}
          sub={charges > 0.5 ? `incl. ${rupees(charges)} of fees and GST` : `on ${rupees(result.disbursed)} borrowed`}
        />
        <Tile
          label="Loan ends"
          value={lastMonth ? monthLabel(lastMonth) : "-"}
          sub={lateBy > 0 && !withPrepay ? `${durationLabel(lateBy)} later than planned` : `after ${durationLabel(emiRows.length)} of ${interestOnly ? "payments" : "EMIs"}`}
          tone={lateBy > 0 && !withPrepay ? "warn" : undefined}
        />
      </div>

      {/* What the loan's own shape costs: the months before EMIs, rate moves, flat rates. */}
      {(result.preEmiInterest > 0.5 || result.capitalised > 0.5 || result.rateRaisedEmi || (lateBy > 0 && !withPrepay)) && (
        <ul className="space-y-1 rounded-xl border px-3.5 py-2.5 text-[0.8rem]" style={panel}>
          {result.preEmiInterest > 0.5 && (
            <li>
              <b>{rupees(result.preEmiInterest)}</b> of pre-EMI interest is paid before EMIs start in {monthLabel(l.start)}. It does not reduce the loan.
            </li>
          )}
          {result.capitalised > 0.5 && (
            <li>
              <b>{rupees(result.capitalised)}</b> of interest accrues before the first EMI and joins the loan, so EMIs are worked out on {rupees(result.disbursed + result.capitalised)}.
              Paying that interest as it accrues keeps the loan from growing.
            </li>
          )}
          {lateBy > 0 && !withPrepay && (
            <li>
              With the rate changes and the EMI kept, the loan runs <b>{durationLabel(lateBy)}</b> longer than its {durationLabel(built.months)}. Lenders often cap the tenure by your age; past
              that they raise the EMI.
            </li>
          )}
          {result.rateRaisedEmi && <li style={{ color: "var(--mf-warning)" }}>A rate rise made the interest larger than the EMI, so the EMI has to rise anyway: the loan would never end otherwise.</li>}
        </ul>
      )}

      {(allIn !== null || showGst || built.noCost) && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          {built.noCost ? (
            <Tile label="No-cost discount" value={rupees(built.discount)} sub={`the interest, given back; the EMIs add up to ${rupees(l.amount)}`} />
          ) : (
            <Tile label="Fees and charges" value={rupees(built.fees)} sub={l.feesOn ? "paid upfront, GST included" : "none entered"} />
          )}
          {showGst && <Tile label="GST on interest" value={rupees(result.totalGst)} sub="18% of each month's interest" />}
          {allIn !== null && (
            <Tile
              label="All-in rate"
              value={pct(allIn)}
              sub={
                built.noCost
                  ? `a "no-cost" EMI that costs ${rupees(charges)}`
                  : `vs ${pct(l.rate)} ${l.method === "flat" ? "flat" : "quoted"}${changedRate && l.method !== "flat" ? ", with the rate changes" : ""}`
              }
              tone={allIn > (built.noCost ? 0.5 : l.rate + 0.25) ? "warn" : undefined}
            />
          )}
        </div>
      )}

      {withPrepay && base && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Tile
            label="Interest saved"
            value={rupees(saved)}
            sub={base.totalInterest ? `${((saved / base.totalInterest) * 100).toFixed(0)}% less than ${rupees(base.totalInterest)}` : "No interest at 0%"}
            tone="pos"
          />
          {/* Under "Reduce EMI" a prepayment that clears the loan leaves no EMI to reduce: say when it ended. */}
          <Tile
            label={closedEarly ? "Loan closed early by" : effect === "emi" && !interestOnly ? "EMI reduced by" : "Loan ends earlier by"}
            value={effect === "emi" && !closedEarly && !interestOnly ? rupees(base.finalEmi - withPrepay.finalEmi) : earlier > 0 ? durationLabel(earlier) : "-"}
            sub={effect === "emi" && !closedEarly && !interestOnly ? "a month, after the last prepayment" : baseLast ? `instead of ${monthLabel(baseLast)}` : undefined}
            tone="pos"
          />
          <Tile label="Total prepaid" value={rupees(withPrepay.totalPrepaid)} sub={`Each Rs 1 prepaid saved Rs ${withPrepay.totalPrepaid ? (saved / withPrepay.totalPrepaid).toFixed(2) : "0"} of interest`} />
        </div>
      )}

      {/* Part-to-whole: two parts, so one split bar with labels says it better than a pie. */}
      <div>
        <div className="flex h-3 w-full gap-[2px] overflow-hidden rounded-full" role="img" aria-label={`Principal ${Math.round(principalShare * 100)}%, interest ${Math.round((1 - principalShare) * 100)}% of principal and interest`}>
          <div style={{ width: `${principalShare * 100}%`, background: c.principal }} />
          <div style={{ width: `${(1 - principalShare) * 100}%`, background: c.interest }} />
        </div>
        <div className="mt-1.5 flex flex-wrap justify-between gap-2 text-xs">
          <span className="flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: c.principal }} />
            Principal {Math.round(principalShare * 100)}% of what you repay
          </span>
          <span className="flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: c.interest }} />
            Interest {Math.round((1 - principalShare) * 100)}%
          </span>
        </div>
      </div>

      <div className="rounded-xl border p-3" style={panel}>
        <div className="flex flex-wrap items-center justify-between gap-2 px-1">
          <div className="flex items-center text-sm font-bold">
            {view === "balance" ? "Loan balance over time" : "Principal and interest paid each year"}
            <FormulaTooltip
              label="Chart"
              description={
                view === "balance"
                  ? "How much you still owe, month by month. With prepayments, the dashed line is the same loan without them: the gap is what prepaying buys you."
                  : "Each EMI is the same, but early on most of it is interest; the principal share grows as the balance falls. Prepayments are shown separately."
              }
            />
          </div>
          <div className="flex gap-1.5">
            {(
              [
                ["balance", "Balance"],
                ["yearly", "Yearly split"],
              ] as const
            ).map(([k, t]) => (
              <button key={k} type="button" onClick={() => setView(k)} className="rounded-full border px-3 py-0.5 text-xs font-semibold" style={pillStyle(view === k)}>
                {t}
              </button>
            ))}
          </div>
        </div>
        <PlotlyChart figure={figure} />
      </div>

      {/* ---- Schedule ---- */}
      <div className="rounded-xl border p-4" style={panel}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-bold">Repayment schedule{withPrepay ? ", with prepayments" : ""}</h3>
          <div className="flex flex-wrap items-center gap-2">
            {(["calendar", "financial"] as const).map((b) => (
              <button key={b} type="button" onClick={() => setBasis(b)} className="rounded-full border px-3 py-1 text-xs font-semibold" style={pillStyle(basis === b)}>
                {b === "calendar" ? "Calendar year" : "Financial year (Apr–Mar)"}
              </button>
            ))}
            <FormulaTooltip
              label="Financial year"
              description={
                taxKind
                  ? "Tax deductions are claimed per financial year, April to March. The financial-year view adds the deductions this loan allows under the old regime."
                  : "Tax deductions are claimed per financial year, April to March."
              }
            />
            <button type="button" onClick={() => setOpen(open.size ? new Set() : new Set(years.map((y) => y.label)))} className="rounded-lg border px-3 py-1 text-xs font-semibold" style={{ borderColor: "var(--mf-border)" }}>
              {open.size ? "Collapse all" : "Expand all"}
            </button>
            <button type="button" onClick={csv} className="rounded-lg border px-3 py-1 text-xs font-semibold" style={{ borderColor: "var(--mf-border)" }}>
              Download (.csv)
            </button>
          </div>
        </div>
        <div className="mt-3 overflow-x-auto rounded-lg border" style={{ borderColor: "var(--mf-border)" }}>
          <table className="w-full whitespace-nowrap text-sm tabular-nums">
            <thead>
              <tr className="text-left text-xs font-bold uppercase" style={{ borderBottom: "1px solid var(--mf-border)" }}>
                <th className="px-3 py-2">{basis === "calendar" ? "Year" : "Financial year"}</th>
                {staged && <th className="px-3 py-2 text-right">Disbursed</th>}
                <th className="px-3 py-2 text-right">Principal</th>
                <th className="px-3 py-2 text-right">Interest</th>
                {withPrepay && <th className="px-3 py-2 text-right">Prepaid</th>}
                {showGst && <th className="px-3 py-2 text-right">GST</th>}
                <th className="px-3 py-2 text-right">Total paid</th>
                <th className="px-3 py-2 text-right">Balance</th>
                <th className="px-3 py-2 text-right">Loan paid off</th>
                {tax && <th className="px-3 py-2 text-right">{taxKind === "home" ? "24(b) interest" : "80E interest"}</th>}
                {tax && taxKind === "home" && <th className="px-3 py-2 text-right">80C principal</th>}
              </tr>
            </thead>
            <tbody>
              {years.map((y, yi) => {
                const isOpen = open.has(y.label);
                const t = tax?.get(y.label);
                const ems = y.rows.filter((r) => r.phase === "emi").length;
                const prevYear = years[yi - 1];
                let prevRate = prevYear ? prevYear.rows[prevYear.rows.length - 1].rate : result.effectiveRate;
                return (
                  <Fragment key={y.label}>
                    <tr style={{ borderBottom: "1px solid var(--mf-border)" }}>
                      <td className="px-3 py-2">
                        <button type="button" onClick={() => toggle(y.label)} className="font-semibold" aria-expanded={isOpen}>
                          {isOpen ? "▾" : "▸"} {y.label}
                        </button>
                        <span className="ml-2 text-xs" style={muted}>
                          {ems ? `${ems} ${interestOnly ? "payment" : "EMI"}${ems === 1 ? "" : "s"}` : "before EMIs"}
                        </span>
                      </td>
                      {staged && <td className="px-3 py-2 text-right">{y.disbursed ? rupees(y.disbursed) : "-"}</td>}
                      <td className="px-3 py-2 text-right">{rupees(y.principal)}</td>
                      <td className="px-3 py-2 text-right">
                        {rupees(y.interest)}
                        {y.capitalised > 0.5 && <div className="text-[0.68rem]" style={muted}>{rupees(y.capitalised)} accrued</div>}
                      </td>
                      {withPrepay && <td className="px-3 py-2 text-right">{y.prepayment ? rupees(y.prepayment) : "-"}</td>}
                      {showGst && <td className="px-3 py-2 text-right">{rupees(y.gst)}</td>}
                      <td className="px-3 py-2 text-right">{rupees(y.paid + y.prepayment + y.gst)}</td>
                      <td className="px-3 py-2 text-right">{rupees(y.balance)}</td>
                      <td className="px-3 py-2 text-right">{((paidOff.get(y.rows[y.rows.length - 1].month) ?? 0) * 100).toFixed(1)}%</td>
                      {tax && <td className="px-3 py-2 text-right">{t ? rupees(t.interest) : "-"}</td>}
                      {tax && taxKind === "home" && <td className="px-3 py-2 text-right">{t ? rupees(t.principal) : "-"}</td>}
                    </tr>
                    {isOpen &&
                      y.rows.map((r) => {
                        const label = rowLabel(r, prevRate);
                        prevRate = r.rate;
                        return (
                          <tr key={r.month} className="text-xs" style={{ borderBottom: "1px solid var(--mf-border)", color: "var(--mf-muted)" }}>
                            <td className="py-1.5 pl-9 pr-3">
                              {monthLabel(r.month)} <span className="opacity-70">{label}</span>
                            </td>
                            {staged && <td className="px-3 py-1.5 text-right">{r.disbursed ? rupees(r.disbursed) : "-"}</td>}
                            <td className="px-3 py-1.5 text-right">{rupees(r.principal)}</td>
                            <td className="px-3 py-1.5 text-right">{rupees(r.interest)}</td>
                            {withPrepay && <td className="px-3 py-1.5 text-right">{r.prepayment ? rupees(r.prepayment) : "-"}</td>}
                            {showGst && <td className="px-3 py-1.5 text-right">{rupees(r.gst)}</td>}
                            <td className="px-3 py-1.5 text-right">{rupees(r.emi + r.prepayment + r.gst)}</td>
                            <td className="px-3 py-1.5 text-right">{rupees(r.balance)}</td>
                            <td className="px-3 py-1.5 text-right">{((paidOff.get(r.month) ?? 0) * 100).toFixed(1)}%</td>
                            {tax && <td />}
                            {tax && taxKind === "home" && <td />}
                          </tr>
                        );
                      })}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-[0.72rem]" style={muted}>
          Reducing-balance method, monthly{changedRate ? ", at the rates entered" : ", with a fixed rate"}; prepayments are applied after that month&apos;s EMI, and a disbursement is
          charged interest from the next month. {l.method === "flat" ? "A flat-rate loan is shown at its reducing equivalent, so its balance is what a foreclosure would roughly cost. " : ""}
          Amounts are rounded to the rupee for display. Lenders may differ slightly on day counts, fees and when a payment takes effect.
        </p>
        {taxKind && basis === "calendar" && <p className="mt-1 text-[0.72rem]" style={muted}>Switch to the financial year to see the tax deductions this loan allows.</p>}
        {tax && (
          <p className="mt-1 text-[0.72rem]" style={muted}>
            {taxKind === "home"
              ? "Old tax regime, self-occupied home, one borrower: interest up to Rs 2 lakh a year under 24(b), principal (prepayments included) up to Rs 1.5 lakh under 80C, which is shared with PPF, ELSS and the rest. Interest paid before the year of the first EMI (taken as the year of possession) is claimed in five equal parts from then. Co-borrowers each claim on their share. A let-out home has no interest cap. The new regime, the default, allows none of these for a self-occupied home."
              : "Old tax regime: all interest paid on an education loan for yourself, your spouse or children is deductible under 80E, with no cap, for the year repayment starts and the seven after. Interest that only accrues is not paid, so not deductible until it is. The new regime does not allow 80E."}
          </p>
        )}
      </div>
    </div>
  );
}
