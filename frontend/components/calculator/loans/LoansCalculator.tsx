"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { simulateLoan } from "@/lib/calculators/loans";
import { buildLoan, defaultSaved, itemId, KIND_ORDER, KINDS, LOAN_COLORS, loadSaved, MAX_LOANS, newLoan, save, standing, thisMonth, type LoanInput, type LoanKind, type Saved } from "./model";
import { LoanForm } from "./LoanForm";
import { LoanView } from "./LoanView";
import { Portfolio, type PortfolioEntry } from "./Portfolio";
import { Dot, muted, rupees } from "./ui";

/**
 * Loans: every loan you have or are weighing (home, car, education, gold, card EMIs...), each
 * with its own schedule, and all of them together. The inputs are remembered in this browser
 * (localStorage) so a refresh keeps them; nothing is sent anywhere.
 */
export function LoansCalculator() {
  const [s, setS] = useState<Saved>(defaultSaved);
  const [adding, setAdding] = useState(false);
  const addRef = useRef<HTMLDivElement>(null);

  // Restore after mount, not during render: the server renders the defaults, and reading
  // storage in the first render would make the client's HTML disagree with it.
  const [restored, setRestored] = useState(false);
  useEffect(() => {
    const saved = loadSaved();
    if (saved) setS(saved);
    setRestored(true);
  }, []);
  useEffect(() => {
    if (restored) save(s); // never overwrite the saved inputs with the defaults before they load
  }, [restored, s]);

  // Close the "add a loan" menu on a click elsewhere or Escape.
  useEffect(() => {
    if (!adding) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !addRef.current?.contains(e.target as Node)) setAdding(false);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [adding]);

  const patch = (p: Partial<Saved>) => setS((x) => ({ ...x, ...p }));
  const updateLoan = (id: string, p: Partial<LoanInput>) => setS((x) => ({ ...x, loans: x.loans.map((l) => (l.id === id ? { ...l, ...p } : l)) }));

  const entries: PortfolioEntry[] = useMemo(
    () =>
      s.loans.map((loan) => {
        const built = buildLoan(loan);
        return { loan, built, result: built.terms ? simulateLoan(built.terms) : null };
      }),
    [s.loans]
  );

  const multi = s.loans.length > 1;
  const selected = s.selected === "all" && multi ? "all" : (s.loans.find((l) => l.id === s.selected) ?? s.loans[0]).id;
  const entry = entries.find((e) => e.loan.id === selected);
  const base = useMemo(
    () => (entry?.built.terms && entry.built.hasPrepay ? simulateLoan({ ...entry.built.terms, prepay: undefined }) : null),
    [entry?.built.terms, entry?.built.hasPrepay]
  );

  const add = (kind: LoanKind) => {
    setAdding(false);
    setS((x) => {
      if (x.loans.length >= MAX_LOANS) return x;
      const l = newLoan(kind, x.loans);
      return { ...x, loans: [...x.loans, l], selected: l.id };
    });
  };
  const duplicate = (id: string) =>
    setS((x) => {
      const src = x.loans.find((l) => l.id === id);
      if (!src || x.loans.length >= MAX_LOANS) return x;
      const fresh = newLoan(src.kind, x.loans);
      const copy: LoanInput = {
        ...src,
        id: fresh.id,
        color: fresh.color,
        name: `${src.name || KINDS[src.kind].label} (copy)`.slice(0, 60),
        tranches: src.tranches.map((t) => ({ ...t, id: itemId() })),
        rateChanges: src.rateChanges.map((t) => ({ ...t, id: itemId() })),
        oneTime: src.oneTime.map((t) => ({ ...t, id: itemId() })),
      };
      const at = x.loans.findIndex((l) => l.id === id);
      return { ...x, loans: [...x.loans.slice(0, at + 1), copy, ...x.loans.slice(at + 1)], selected: copy.id };
    });
  const remove = (id: string) =>
    setS((x) => {
      const at = x.loans.findIndex((l) => l.id === id);
      const rest = x.loans.filter((l) => l.id !== id);
      // There is always a loan to show: deleting the last one starts a fresh one.
      if (!rest.length) {
        const l = newLoan("home", []);
        return { ...x, loans: [l], selected: l.id };
      }
      return { ...x, loans: rest, selected: rest.length > 1 ? "all" : rest[Math.min(at, rest.length - 1)].id };
    });

  const chip = (on: boolean) => ({
    background: on ? "var(--mf-accent-bg)" : "var(--mf-card-bg)",
    borderColor: on ? "var(--mf-accent)" : "var(--mf-border)",
    color: "var(--mf-fg)",
  });
  const now = thisMonth();
  const totalNow = entries.reduce((sum, e) => sum + (e.result ? standing(e.result.rows, e.result.disbursements, now).dueNow : 0), 0);

  return (
    <div className="space-y-4">
      {/* ---- The loans ---- */}
      <nav aria-label="Loans" className="flex flex-wrap items-stretch gap-2">
        {multi && (
          <button
            type="button"
            onClick={() => patch({ selected: "all" })}
            aria-current={selected === "all" ? "page" : undefined}
            className="rounded-xl border px-3 py-1.5 text-left"
            style={chip(selected === "all")}
          >
            <div className="text-sm font-bold">All loans</div>
            <div className="text-[0.7rem] tabular-nums" style={muted}>{s.loans.length} loans</div>
          </button>
        )}
        {entries.map(({ loan, result }) => (
          <button
            key={loan.id}
            type="button"
            onClick={() => patch({ selected: loan.id })}
            aria-current={selected === loan.id ? "page" : undefined}
            className="max-w-[16rem] rounded-xl border px-3 py-1.5 text-left"
            style={chip(selected === loan.id)}
          >
            <div className="flex items-center gap-1.5 text-sm font-bold">
              {multi && <Dot color={LOAN_COLORS[loan.color]} />}
              <span aria-hidden>{KINDS[loan.kind].icon}</span>
              <span className="truncate">{loan.name || KINDS[loan.kind].label}</span>
            </div>
            <div className="text-[0.7rem] tabular-nums" style={muted}>
              {result ? `${rupees(result.fullEmi)}${loan.repayment === "interest-only" ? " interest" : ""} a month` : "needs fixing"}
            </div>
          </button>
        ))}
        <div className="relative" ref={addRef}>
          <button
            type="button"
            onClick={() => setAdding((a) => !a)}
            disabled={s.loans.length >= MAX_LOANS}
            aria-expanded={adding}
            className="h-full rounded-xl border border-dashed px-3 py-1.5 text-sm font-semibold disabled:opacity-40"
            style={{ borderColor: "var(--mf-accent)", color: "var(--mf-accent)" }}
            title={s.loans.length >= MAX_LOANS ? `Up to ${MAX_LOANS} loans` : "Add another loan"}
          >
            + Add a loan
          </button>
          {adding && (
            <div role="menu" className="absolute left-0 top-full z-20 mt-1 w-64 rounded-xl border p-1 shadow-lg" style={{ borderColor: "var(--mf-border)", background: "var(--mf-bg)" }}>
              {KIND_ORDER.map((k) => (
                <button key={k} type="button" role="menuitem" onClick={() => add(k)} className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm hover:bg-slate-100">
                  <span aria-hidden>{KINDS[k].icon}</span>
                  {KINDS[k].label}
                </button>
              ))}
            </div>
          )}
        </div>
        {multi && (
          <div className="ml-auto self-center text-xs tabular-nums" style={muted}>
            {rupees(totalNow)} due this month, all loans
          </div>
        )}
      </nav>

      {selected === "all" ? (
        <Portfolio
          entries={entries}
          income={s.income}
          setIncome={(v) => patch({ income: v })}
          plan={s.plan}
          setPlan={(p) => patch({ plan: p })}
          chartView={s.portfolioView}
          setChartView={(v) => patch({ portfolioView: v })}
          basis={s.basis}
          setBasis={(b) => patch({ basis: b })}
          onSelect={(id) => patch({ selected: id })}
        />
      ) : (
        entry && (
          <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(0,23rem)_minmax(0,1fr)]">
            <LoanForm
              key={entry.loan.id}
              loan={entry.loan}
              built={entry.built}
              lastMonth={entry.result?.rows.at(-1)?.month}
              onChange={(p) => updateLoan(entry.loan.id, p)}
              onDuplicate={() => duplicate(entry.loan.id)}
              onDelete={() => remove(entry.loan.id)}
              canDuplicate={s.loans.length < MAX_LOANS}
            />
            {entry.result ? (
              <LoanView
                loan={entry.loan}
                built={entry.built}
                result={entry.result}
                base={base}
                basis={s.basis}
                setBasis={(b) => patch({ basis: b })}
                view={s.view}
                setView={(v) => patch({ view: v })}
              />
            ) : (
              <div className="mf-banner mf-banner-warning">{entry.built.problem}</div>
            )}
          </div>
        )
      )}
    </div>
  );
}
