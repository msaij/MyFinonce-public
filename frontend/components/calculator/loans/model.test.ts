import { describe, expect, it } from "vitest";

import { buildLoan, itemId, newLoan, type LoanInput } from "./model";

const staged = (months: string[]): LoanInput => ({
  ...newLoan("home", []),
  start: "2027-01",
  tenure: 1,
  unit: "years",
  stagedOn: true,
  tranches: months.map((month) => ({ id: itemId(), month, amount: 100_000 })),
});

describe("buildLoan: disbursement dates", () => {
  it("accepts tranches before and after the first EMI, within the tenure", () => {
    expect(buildLoan(staged(["2026-06", "2027-06"])).problem).toBeNull();
  });
  it("needs something lent before the first EMI", () => {
    // Nothing owed at the first EMI would make it Rs 0.
    expect(buildLoan(staged(["2027-01"])).problem).toMatch(/before the first EMI/);
    expect(buildLoan(staged(["2027-03", "2027-06"])).problem).toMatch(/before the first EMI/);
  });
  it("refuses a tranche after the last EMI", () => {
    // 12 EMIs from Jan 2027: the last is Dec 2027.
    expect(buildLoan(staged(["2026-12", "2027-12"])).problem).toBeNull();
    expect(buildLoan(staged(["2026-12", "2028-01"])).problem).toMatch(/after the last EMI month \(Dec 2027\)/);
  });
});
