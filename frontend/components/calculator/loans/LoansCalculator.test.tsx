import React from "react";
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// vitest compiles JSX with the classic runtime, and the app's components (written for
// Next's automatic runtime) do not import React themselves.
(globalThis as { React?: typeof React }).React = React;

// The chart library needs a real browser; the tiles and schedule do not.
vi.mock("@/components/shared/PlotlyChart", () => ({ PlotlyChart: () => null }));

import { LoansCalculator } from "./LoansCalculator";
import { LEGACY_KEY, STORE_KEY } from "./model";

describe("LoansCalculator", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    localStorage.clear();
  });

  /** Renders with these saved loans (first EMI in Oct 2026 unless given, so the months are fixed). */
  const renderWith = async (loans: Record<string, unknown>[], rest: Record<string, unknown> = {}) => {
    localStorage.setItem(STORE_KEY, JSON.stringify({ loans: loans.map((l, i) => ({ id: `t${i}`, kind: "home", start: "2026-10", ...l })), ...rest }));
    await act(async () => root.render(<LoansCalculator />));
  };
  const text = () => container.textContent ?? "";
  const field = (label: string) => container.querySelector(`input[aria-label="${label}"]`) as HTMLInputElement;
  const button = (label: string) => Array.from(container.querySelectorAll("button")).find((b) => b.textContent === label) as HTMLButtonElement;
  const saved = () => JSON.parse(localStorage.getItem(STORE_KEY)!);

  it("switching the tenure unit keeps the same loan", async () => {
    await renderWith([{ tenure: 15, unit: "months" }]);
    act(() => button("Yr").click());
    expect(field("Tenure").value).toBe("1.25");
    expect(text()).toContain("15 monthly instalments");
    act(() => button("Mo").click());
    expect(field("Tenure").value).toBe("15");
  });

  it("a 0% loan with prepayments shows no NaN", async () => {
    await renderWith([{ rate: 0, prepayOn: true, monthly: 5000 }]);
    expect(text()).toContain("No interest at 0%");
    expect(text()).not.toContain("NaN");
  });

  it("the step-up box is disabled under Reduce EMI", async () => {
    await renderWith([{ prepayOn: true, effect: "emi", stepUp: 5 }]);
    expect(field("EMI step-up % a year").disabled).toBe(true);
  });

  it("flags a one-time prepayment before the first EMI as not counted", async () => {
    await renderWith([{ prepayOn: true, oneTime: [{ month: "2020-01", amount: 100_000 }] }]);
    expect(text()).toContain("Not counted: before the first EMI");
  });

  it("under Reduce EMI, a prepayment that clears the loan says it closed early", async () => {
    await renderWith([{ amount: 100_000, rate: 10, tenure: 12, unit: "months", prepayOn: true, effect: "emi", oneTime: [{ month: "2026-10", amount: 1_000_000 }] }]);
    expect(text()).toContain("Loan closed early by");
    expect(text()).toContain("11 mo");
    expect(text()).toContain("for 1 month");
    expect(text()).not.toContain("EMI reduced by");
  });

  it("refuses an amount too large to work with", async () => {
    await renderWith([{ amount: 1e300 }]);
    expect(container.querySelector(".mf-banner-warning")?.textContent).toContain("at most Rs 1 lakh crore");
  });

  it("carries the old EMI calculator's loan over", async () => {
    localStorage.setItem(LEGACY_KEY, JSON.stringify({ amount: 4_000_000, rate: 9.1, tenure: 25, unit: "years", start: "2026-10", prepayOn: true, monthly: 2000 }));
    await act(async () => root.render(<LoansCalculator />));
    expect(field("Loan amount (Rs)").value).toBe("40,00,000");
    expect(field("Interest rate (% a year)").value).toBe("9.1");
    expect(field("Extra every month").value).toBe("2,000");
    const s = saved();
    expect(s.loans).toHaveLength(1);
    expect(s.loans[0].kind).toBe("home");
  });

  it("adds a loan from the menu and shows all loans together", async () => {
    await renderWith([{ name: "Flat" }]);
    act(() => button("+ Add a loan").click());
    const car = Array.from(container.querySelectorAll('[role="menuitem"]')).find((b) => b.textContent?.includes("Car loan")) as HTMLButtonElement;
    act(() => car.click());
    expect(saved().loans.map((l: { kind: string }) => l.kind)).toEqual(["home", "car"]);
    expect(field("Loan name").value).toBe("Car loan");
    const all = Array.from(container.querySelectorAll("nav button")).find((b) => b.textContent?.startsWith("All loans")) as HTMLButtonElement;
    act(() => all.click());
    expect(text()).toContain("Your loans");
    expect(text()).toContain("Debt-free by");
    expect(text()).toContain("Flat");
  });

  it("a payoff plan shows interest saved", async () => {
    await renderWith(
      [
        { name: "Big", amount: 300_000, rate: 14, tenure: 5, unit: "years" },
        { name: "Small", kind: "personal", amount: 50_000, rate: 10, tenure: 2, unit: "years" },
      ],
      { selected: "all", plan: { on: true, extra: 5000, strategy: "avalanche", rollover: true } }
    );
    expect(text()).toContain("Interest saved");
    expect(text()).toContain("1st");
    expect(text()).not.toContain("NaN");
  });

  it("a staged loan with pre-EMI shows the pre-EMI interest", async () => {
    await renderWith([
      {
        amount: 1_000_000,
        rate: 12,
        tenure: 10,
        unit: "years",
        start: "2026-07",
        stagedOn: true,
        beforeEmi: "pay-interest",
        tranches: [
          { month: "2026-01", amount: 400_000 },
          { month: "2026-06", amount: 600_000 },
        ],
      },
    ]);
    expect(text()).toContain("Rs 20,000 of pre-EMI interest");
    expect(text()).toContain("Disbursed");
  });

  it("warns when the disbursements do not add up to the loan", async () => {
    await renderWith([{ amount: 1_000_000, stagedOn: true, tranches: [{ month: "2026-01", amount: 400_000 }] }]);
    expect(text()).toContain("Rs 6,00,000 short of");
  });

  it("deleting asks first, and the last loan is replaced by a fresh one", async () => {
    await renderWith([{ name: "Only one" }]);
    act(() => button("Delete loan").click());
    expect(text()).toContain("Delete Only one?");
    act(() => button("Keep").click());
    expect(saved().loans[0].name).toBe("Only one");
    act(() => button("Delete loan").click());
    act(() => button("Yes, delete").click());
    expect(saved().loans).toHaveLength(1);
    expect(saved().loans[0].name).toBe("Home loan");
  });

  it("changing the kind renames a page-given name and moves the card-only charges with it", async () => {
    await renderWith([{ name: "Home loan 2" }]);
    const kind = (k: string) =>
      act(() => {
        const select = container.querySelector('select[aria-label="Kind of loan"]') as HTMLSelectElement;
        select.value = k;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      });
    kind("card");
    expect(saved().loans[0]).toMatchObject({ name: "Card / consumer EMI 2", feesOn: true, gstOnInterest: true });
    kind("personal");
    expect(saved().loans[0]).toMatchObject({ name: "Personal loan 2", gstOnInterest: false });
  });

  it("a flat rate shows its reducing equivalent and the all-in rate", async () => {
    await renderWith([{ kind: "car", amount: 500_000, rate: 9, tenure: 5, unit: "years", method: "flat" }]);
    expect(text()).toContain("= 15.71% on a reducing balance");
    expect(text()).toContain("All-in rate");
  });
});
