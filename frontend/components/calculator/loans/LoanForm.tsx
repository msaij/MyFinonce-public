"use client";

import { useState } from "react";

import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { addMonths, durationLabel, monthsBetween, monthsToYears, YM } from "@/lib/calculators/loans";
import { NumInput, panel, pillStyle } from "../fields";
import { itemId, KIND_ORDER, KINDS, type Built, type LoanInput, type LoanKind } from "./model";
import { AddButton, Choice, Field, inputStyle, inWords, labelCls, MONTHS, MonthInput, muted, pct, RemoveButton, Row, rupees, Section, Warn } from "./ui";

/** Every input of one loan. Changes go up as patches; the parent keeps the list of loans. */
export function LoanForm({
  loan: l,
  built,
  lastMonth,
  onChange,
  onDuplicate,
  onDelete,
  canDuplicate,
}: {
  loan: LoanInput;
  built: Built;
  /** The schedule's last month, to flag inputs that fall after the loan ends. */
  lastMonth?: string;
  onChange: (patch: Partial<LoanInput>) => void;
  onDuplicate: () => void;
  onDelete: () => void;
  canDuplicate: boolean;
}) {
  const [confirming, setConfirming] = useState(false);
  const set = <K extends keyof LoanInput>(k: K) => (v: LoanInput[K]) => onChange({ [k]: v } as Partial<LoanInput>);
  const { months, prepayStart } = built;
  const kind = KINDS[l.kind];
  const flat = l.method === "flat";
  const interestOnly = l.repayment === "interest-only";
  const prepayDelay = YM.test(l.start) ? monthsBetween(l.start, prepayStart) : 0;
  const firstTranche = l.stagedOn ? l.tranches.filter((t) => YM.test(t.month)).map((t) => t.month).sort()[0] : undefined;
  const loanFrom = firstTranche ?? (YM.test(l.start) ? addMonths(l.start, -1) : undefined);

  const changeKind = (k: LoanKind) => {
    const d = KINDS[k];
    // Carry the kind's typical rate and tenure only while they are still the old kind's defaults.
    const patch: Partial<LoanInput> = { kind: k, feePct: d.feePct, feeFlat: d.feeFlat };
    // A name the page gave ("Car loan", "Car loan 2") follows the kind; one you typed stays.
    const auto = l.name.match(/^(.*?)(?: (\d+))?$/);
    if (!l.name.trim()) patch.name = d.label;
    else if (auto && auto[1] === kind.label) patch.name = auto[2] ? `${d.label} ${auto[2]}` : d.label;
    if (l.rate === kind.rate) patch.rate = d.rate;
    if (months === kind.months) {
      patch.unit = d.months % 12 === 0 ? "years" : "months";
      patch.tenure = d.months % 12 === 0 ? d.months / 12 : d.months;
    }
    if (k === "gold") patch.repayment = "interest-only";
    else if (l.kind === "gold") patch.repayment = "emi";
    // GST on interest is a card and consumer-finance charge: on with the kind, off when leaving it.
    if (k === "card") Object.assign(patch, { feesOn: true, gstOnInterest: true });
    else if (l.kind === "card") Object.assign(patch, { gstOnInterest: false, noCost: false });
    onChange(patch);
  };

  return (
    <div className="space-y-5 rounded-xl border p-4" style={panel}>
      {/* ---- What the loan is ---- */}
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <input
            value={l.name}
            onChange={(e) => onChange({ name: e.target.value.slice(0, 60) })}
            placeholder={kind.label}
            aria-label="Loan name"
            className="min-w-0 flex-1 rounded-lg border px-2 py-1 text-sm font-bold"
            style={inputStyle}
          />
          <select value={l.kind} onChange={(e) => changeKind(e.target.value as LoanKind)} aria-label="Kind of loan" className="rounded-lg border px-1.5 py-1 text-xs" style={inputStyle}>
            {KIND_ORDER.map((k) => (
              <option key={k} value={k} className="bg-white text-slate-900">
                {KINDS[k].icon} {KINDS[k].label}
              </option>
            ))}
          </select>
        </div>
        {kind.hint && <div className="text-[0.72rem]" style={muted}>{kind.hint}</div>}
      </div>

      <Field
        label={built.noCost ? "Price (Rs)" : "Loan amount (Rs)"}
        value={l.amount}
        onChange={set("amount")}
        min={1_000}
        max={l.kind === "card" ? 500_000 : 50_000_000}
        step={l.kind === "card" ? 1_000 : 10_000}
        hint={Number.isFinite(l.amount) && inWords(l.amount) ? `${inWords(l.amount)}${l.stagedOn ? " sanctioned" : ""}` : undefined}
      />
      <Field
        label={flat ? "Interest rate (% a year, flat)" : "Interest rate (% a year)"}
        value={l.rate}
        onChange={set("rate")}
        min={0}
        max={30}
        step={0.05}
        hint={
          flat && built.reducingRate !== null
            ? `= ${pct(built.reducingRate)} on a reducing balance: the rate to compare with other offers.`
            : built.noCost
              ? "The rate the card charges; a no-cost offer refunds this interest as a discount."
              : "Annual rate on the reducing balance, as lenders quote it."
        }
      />
      <Field
        label="Tenure"
        value={l.tenure}
        onChange={set("tenure")}
        min={1}
        max={l.unit === "years" ? 30 : 360}
        step={1}
        suffix={
          <div className="flex gap-1">
            {(["years", "months"] as const).map((u) => (
              <button
                key={u}
                type="button"
                onClick={() => {
                  if (u === l.unit) return;
                  // Convert the months in force, so a round trip keeps the same loan.
                  onChange({ tenure: u === "months" ? months : monthsToYears(months), unit: u });
                }}
                className="rounded-full border px-2 py-0.5 text-[0.7rem] font-semibold"
                style={pillStyle(l.unit === u)}
              >
                {u === "years" ? "Yr" : "Mo"}
              </button>
            ))}
          </div>
        }
        hint={Number.isFinite(months) && months > 0 ? (interestOnly ? `${months} months of interest, then the principal` : `${months} monthly instalments`) : undefined}
      />
      <Row label={interestOnly ? "First payment month" : "First EMI month"} tip="A loan you are already paying: enter its original amount and first EMI month, and the page shows where it stands today. Or enter today's outstanding and the months left, starting next month.">
        <MonthInput value={l.start} onChange={set("start")} label="First EMI month" />
      </Row>

      <Choice
        label="Interest is charged"
        value={l.method}
        onChange={set("method")}
        options={[
          ["reducing", "On what's owed", "Reducing balance: banks, most loans"],
          ["flat", "Flat", "On the full amount, every year"],
        ]}
      />
      <Choice
        label="Repayment"
        value={l.repayment}
        onChange={set("repayment")}
        options={[
          ["emi", "EMI", "Principal and interest monthly"],
          ["interest-only", "Interest only", "Principal paid at the end"],
        ]}
      />

      {/* ---- Disbursement ---- */}
      <Section
        title="Disbursed in stages"
        tip="An under-construction home is paid to the builder in stages; an education loan, per year of the course. Each tranche is charged interest from the month after it is paid out. A gap between the loan and the first EMI is a moratorium."
        on={l.stagedOn}
        summary="All of it the month before the first EMI."
        onToggle={(on) =>
          onChange({
            stagedOn: on,
            // Start with the whole loan in one tranche, so turning it on changes nothing yet.
            tranches: on && !l.tranches.length && YM.test(l.start) ? [{ id: itemId(), month: addMonths(l.start, -1), amount: l.amount }] : l.tranches,
          })
        }
      >
        <div>
          <div className={labelCls} style={muted}>Disbursements</div>
          {l.tranches.map((t) => (
            <div key={t.id} className="mt-1.5 flex items-center gap-1.5">
              <MonthInput small value={t.month} label="Disbursement month" onChange={(v) => set("tranches")(l.tranches.map((x) => (x.id === t.id ? { ...x, month: v } : x)))} />
              <NumInput label="Disbursement amount" value={t.amount} onChange={(v) => set("tranches")(l.tranches.map((x) => (x.id === t.id ? { ...x, amount: v } : x)))} className="w-28 flex-1" />
              <RemoveButton label="Remove this disbursement" onClick={() => set("tranches")(l.tranches.filter((x) => x.id !== t.id))} />
            </div>
          ))}
          <AddButton
            onClick={() => {
              const last = l.tranches.map((t) => t.month).filter((m) => YM.test(m)).sort().at(-1);
              const left = Math.max(0, l.amount - built.trancheTotal);
              set("tranches")([...l.tranches, { id: itemId(), month: last ? addMonths(last, 6) : addMonths(l.start, -1), amount: left || 100_000 }]);
            }}
          >
            + Add a disbursement
          </AddButton>
          {Number.isFinite(l.amount) && Math.abs(built.trancheTotal - l.amount) >= 1 && (
            <Warn>
              Disbursements add up to {rupees(built.trancheTotal)}, {built.trancheTotal < l.amount ? `${rupees(l.amount - built.trancheTotal)} short of` : `${rupees(built.trancheTotal - l.amount)} over`} the{" "}
              {rupees(l.amount)} sanctioned. The schedule uses the disbursements.
            </Warn>
          )}
        </div>
        <Choice
          label="Until the first EMI"
          value={l.beforeEmi}
          onChange={set("beforeEmi")}
          options={[
            ["pay-interest", "Pay the interest", "Pre-EMI, monthly"],
            ["capitalise", "Let it accrue", "Added to the loan at the first EMI"],
          ]}
        />
        <div className="text-[0.72rem]" style={muted}>
          Full EMIs from the first EMI month. To pay a full EMI on what is disbursed from the start instead, set the first EMI month to the month after the first
          disbursement: each later tranche then raises the EMI, keeping the end date.
        </div>
      </Section>

      {/* ---- Floating rate ---- */}
      {!flat && (
        <Section
          title="Rate changes"
          tip="Floating-rate loans are linked to an external benchmark (often the RBI repo rate) and reset when it moves. RBI requires lenders to let you choose between a higher EMI and a longer tenure at a reset; most extend the tenure by default."
          on={l.ratesOn}
          onToggle={(on) => onChange({ ratesOn: on, rateChanges: on && !l.rateChanges.length && YM.test(l.start) ? [{ id: itemId(), month: addMonths(l.start, 12), rate: +(l.rate + 0.5).toFixed(2) }] : l.rateChanges })}
          summary="The rate stays as entered for the whole loan."
        >
          <div>
            <div className={labelCls} style={muted}>From the month, the new annual rate</div>
            {l.rateChanges.map((c) => {
              // A change in the disbursement month itself counts: the loan runs at it from the start.
              const before = !!loanFrom && c.month < loanFrom;
              const outside = YM.test(c.month) && (before || (!!lastMonth && c.month > lastMonth));
              return (
                <div key={c.id} className="mt-1.5">
                  <div className="flex items-center gap-1.5">
                    <MonthInput small value={c.month} label="Rate change month" onChange={(v) => set("rateChanges")(l.rateChanges.map((x) => (x.id === c.id ? { ...x, month: v } : x)))} />
                    <NumInput label="New rate %" grouped={false} value={c.rate} onChange={(v) => set("rateChanges")(l.rateChanges.map((x) => (x.id === c.id ? { ...x, rate: v } : x)))} className="w-20 flex-1" />
                    <span className="text-xs" style={muted}>%</span>
                    <RemoveButton label="Remove this rate change" onClick={() => set("rateChanges")(l.rateChanges.filter((x) => x.id !== c.id))} />
                  </div>
                  {outside && <Warn>Not counted: {before ? "before the loan starts" : "after the loan ends"}</Warn>}
                  {!(c.rate >= 0 && c.rate <= 50) && <Warn>Not counted: enter a rate between 0% and 50%</Warn>}
                </div>
              );
            })}
            <AddButton
              onClick={() => {
                const last = [...l.rateChanges].sort((a, b) => (a.month < b.month ? -1 : 1)).at(-1);
                set("rateChanges")([...l.rateChanges, { id: itemId(), month: last && YM.test(last.month) ? addMonths(last.month, 12) : addMonths(l.start, 12), rate: last?.rate ?? l.rate }]);
              }}
            >
              + Add a rate change
            </AddButton>
          </div>
          {!interestOnly && (
            <Choice
              label="When the rate changes"
              value={l.onRateChange}
              onChange={set("onRateChange")}
              options={[
                ["tenure", "Keep the EMI", "The end date moves (bank default)"],
                ["emi", "Keep the end date", "The EMI changes"],
              ]}
            />
          )}
        </Section>
      )}

      {/* ---- Prepayments ---- */}
      <Section
        title="Prepayments"
        tip="Money paid on top of the EMI goes straight to principal, so every later month is charged interest on a smaller balance. RBI does not allow prepayment charges on floating-rate loans to individuals; fixed-rate and flat-rate loans may carry a fee, so check your loan agreement."
        on={l.prepayOn}
        onToggle={set("prepayOn")}
      >
        <div>
          <Row label="Prepayments start from" tip="The first month the monthly extra, the yearly extra and the EMI step-up apply, e.g. once your lender's lock-in period ends. One-time prepayments keep their own months.">
            <MonthInput value={prepayStart} min={l.start} onChange={set("prepayFrom")} label="Prepayments start from" />
          </Row>
          <div className="text-[0.72rem]" style={muted}>{prepayDelay > 0 ? `${durationLabel(prepayDelay)} after the first EMI` : "From the first EMI"}</div>
        </div>
        <Row label="Extra every month">
          <NumInput label="Extra every month" value={l.monthly} onChange={set("monthly")} />
        </Row>
        <Row label="Extra every year, in">
          <div className="flex items-center gap-1.5">
            <select value={l.yearlyMonth} onChange={(e) => set("yearlyMonth")(Number(e.target.value))} className="rounded-lg border px-1.5 py-1 text-xs" style={inputStyle} aria-label="Month of the yearly prepayment">
              {MONTHS.map((m, i) => (
                <option key={m} value={i + 1} className="bg-white text-slate-900">{m}</option>
              ))}
            </select>
            <NumInput label="Extra every year" value={l.yearly} onChange={set("yearly")} className="w-28" />
          </div>
        </Row>
        {!interestOnly && (
          <Row label="Raise EMI each year by (%)" dim={l.effect === "emi"} tip="Raise the EMI on every loan anniversary, e.g. in step with pay rises. Only with 'Reduce tenure': a lower-EMI plan would undo it.">
            <NumInput label="EMI step-up % a year" value={l.effect === "emi" ? 0 : l.stepUp} onChange={set("stepUp")} className="w-20" disabled={l.effect === "emi"} />
          </Row>
        )}
        <div>
          <div className={labelCls} style={muted}>One-time prepayments</div>
          {l.oneTime.map((p) => {
            // The schedule only has the months from the first EMI to the last one.
            const outside = YM.test(p.month) && (p.month < l.start || (!!lastMonth && p.month > lastMonth));
            return (
              <div key={p.id} className="mt-1.5">
                <div className="flex items-center gap-1.5">
                  <MonthInput small value={p.month} min={l.start} label="Prepayment month" onChange={(v) => set("oneTime")(l.oneTime.map((x) => (x.id === p.id ? { ...x, month: v } : x)))} />
                  <NumInput label="Prepayment amount" value={p.amount} onChange={(v) => set("oneTime")(l.oneTime.map((x) => (x.id === p.id ? { ...x, amount: v } : x)))} className="w-28 flex-1" />
                  <RemoveButton label="Remove this prepayment" onClick={() => set("oneTime")(l.oneTime.filter((x) => x.id !== p.id))} />
                </div>
                {outside && <Warn>Not counted: {p.month < l.start ? "before the first EMI" : "after the loan ends"}</Warn>}
              </div>
            );
          })}
          <AddButton onClick={() => set("oneTime")([...l.oneTime, { id: itemId(), month: prepayStart, amount: 100_000 }])}>+ Add a one-time prepayment</AddButton>
        </div>
        {!interestOnly && (
          <Choice
            label="After each prepayment"
            value={l.effect}
            onChange={set("effect")}
            options={[
              ["tenure", "Reduce tenure", "Same EMI, loan ends sooner. Saves more."],
              ["emi", "Reduce EMI", "Same end date, smaller EMI."],
            ]}
          />
        )}
      </Section>

      {/* ---- Fees ---- */}
      <Section
        title="Fees and charges"
        tip="What the loan costs beyond its interest. The page folds these into an all-in rate: the rate at which what you received equals what you pay back, comparable with the quoted rate. Lenders must show a similar figure (the APR) in the Key Fact Statement."
        on={l.feesOn}
        onToggle={set("feesOn")}
        summary="Processing fee, insurance, GST: off."
      >
        <Row label="Processing fee">
          <div className="flex items-center gap-1.5">
            <NumInput label="Processing fee %" grouped={false} value={l.feePct} onChange={set("feePct")} className="w-16" />
            <span className="text-xs" style={muted}>% +</span>
            <NumInput label="Processing fee Rs" value={l.feeFlat} onChange={set("feeFlat")} className="w-24" />
          </div>
        </Row>
        <label className="flex items-center justify-between gap-2">
          <span className={labelCls} style={muted}>18% GST on the fee</span>
          <input type="checkbox" checked={l.feeGst} onChange={(e) => set("feeGst")(e.target.checked)} className="h-4 w-4 accent-blue-600" />
        </label>
        <Row label="Other upfront charges" tip="Loan insurance, legal and valuation fees, stamp duty, documentation. Insurance is often added to the loan amount: if so, include it in the loan amount instead.">
          <NumInput label="Other upfront charges" value={l.otherCharges} onChange={set("otherCharges")} className="w-28" />
        </Row>
        <label className="flex items-center justify-between gap-2">
          <span className={`flex items-center ${labelCls}`} style={muted}>
            18% GST on the interest
            <FormulaTooltip label="GST on interest" description="Card issuers and consumer-finance EMIs charge GST on the interest part of every EMI. Bank home, car and personal loans do not." />
          </span>
          <input type="checkbox" checked={l.gstOnInterest} onChange={(e) => set("gstOnInterest")(e.target.checked)} className="h-4 w-4 accent-blue-600" aria-label="GST on interest" />
        </label>
        {l.kind === "card" && (
          <label className="flex items-center justify-between gap-2">
            <span className={`flex items-center ${labelCls}`} style={muted}>
              No-cost EMI
              <FormulaTooltip
                label="No-cost EMI"
                description="The seller gives the interest back as an upfront discount, so the EMIs add up to the price. You still pay GST on the interest and the processing fee, and you may lose a cash discount offered to those who pay at once."
              />
            </span>
            <input type="checkbox" checked={l.noCost} onChange={(e) => set("noCost")(e.target.checked)} className="h-4 w-4 accent-blue-600" aria-label="No-cost EMI" />
          </label>
        )}
        {l.kind === "card" && l.noCost && !built.noCost && <Warn>No-cost needs a reducing rate, EMI repayment and a single disbursement.</Warn>}
      </Section>

      <div className="flex items-center justify-between border-t pt-3 text-[0.72rem]" style={{ borderColor: "var(--mf-border)", color: "var(--mf-muted)" }}>
        <span>Kept in this browser, so a refresh keeps them.</span>
        <div className="flex gap-3">
          {canDuplicate && (
            <button type="button" onClick={onDuplicate} className="font-semibold" style={{ color: "var(--mf-accent)" }} title="A copy to try different terms on">
              Duplicate
            </button>
          )}
          {confirming ? (
            <span className="flex gap-2">
              <span>Delete {l.name.trim() || kind.label}?</span>
              <button type="button" onClick={onDelete} className="font-semibold" style={{ color: "var(--mf-danger)" }}>
                Yes, delete
              </button>
              <button type="button" onClick={() => setConfirming(false)} className="font-semibold">
                Keep
              </button>
            </span>
          ) : (
            <button type="button" onClick={() => setConfirming(true)} className="font-semibold" style={{ color: "var(--mf-danger)" }}>
              Delete loan
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
