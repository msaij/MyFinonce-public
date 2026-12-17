import { describe, expect, it } from "vitest";

import {
  addMonths,
  allInRate,
  fyLabel,
  flatToReducing,
  monthlyEmi,
  monthsToRepay,
  presentValue,
  simulateLoan,
  simulatePortfolio,
  taxDeductions,
  type LoanResult,
  type LoanTerms,
} from "./loans";

const sum = (r: LoanResult, f: (x: LoanResult["rows"][number]) => number) => r.rows.reduce((s, x) => s + f(x), 0);
const emiRows = (r: LoanResult) => r.rows.filter((x) => x.phase === "emi");

describe("a plain loan through simulateLoan", () => {
  it("matches the formula and ends at zero, with no rows before the first EMI", () => {
    const r = simulateLoan({ amount: 1_000_000, rate: 8.5, months: 240, start: "2026-10" });
    expect(r.emi).toBeCloseTo(8678.23, 2);
    expect(r.fullEmi).toBeCloseTo(r.emi, 9);
    expect(r.rows).toHaveLength(240);
    expect(r.rows[0].month).toBe("2026-10");
    expect(r.rows.at(-1)!.balance).toBe(0);
    expect(r.totalPayment).toBeCloseTo(1_000_000 + r.totalInterest, 6);
    expect(r.disbursements).toEqual([{ month: "2026-09", amount: 1_000_000 }]);
  });
});

describe("flat rate", () => {
  it("converts to the reducing rate with the same EMI", () => {
    // Rs 1 lakh at 10% flat for a year: interest 10,000 on the full amount, EMI 1,10,000 / 12.
    const reducing = flatToReducing(10, 12);
    expect(monthlyEmi(100_000, reducing, 12)).toBeCloseTo(110_000 / 12, 6);
    expect(reducing).toBeGreaterThan(17.9);
    expect(reducing).toBeLessThan(18.0);
  });
  it("a flat-rate loan pays the flat EMI and the flat interest", () => {
    const r = simulateLoan({ amount: 500_000, rate: 9, months: 60, start: "2026-10", method: "flat" });
    // 5 lakh × 9% × 5 years = 2,25,000 of interest.
    expect(r.emi).toBeCloseTo(725_000 / 60, 6);
    expect(r.totalInterest).toBeCloseTo(225_000, 4);
    expect(r.effectiveRate).toBeCloseTo(15.71, 2);
  });
});

describe("staged disbursement", () => {
  it("pre-EMI: interest on what is disbursed, then the full EMI", () => {
    // 4 lakh in Jan, 6 lakh in Jun, at 12% (1% a month). Interest from the month after each
    // tranche: Feb-Jun on 4 lakh = 5 × 4,000. Full EMI from Jul on 10 lakh.
    const r = simulateLoan({
      amount: 1_000_000,
      rate: 12,
      months: 120,
      start: "2026-07",
      tranches: [
        { month: "2026-01", amount: 400_000 },
        { month: "2026-06", amount: 600_000 },
      ],
      beforeEmi: "pay-interest",
    });
    const pre = r.rows.filter((x) => x.phase === "pre");
    expect(pre.map((x) => x.month)).toEqual(["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]);
    expect(pre[1].emi).toBeCloseTo(4000, 9);
    expect(r.preEmiInterest).toBeCloseTo(20_000, 6);
    expect(r.emi).toBeCloseTo(monthlyEmi(1_000_000, 12, 120), 6);
    expect(emiRows(r)).toHaveLength(120);
    expect(r.disbursed).toBe(1_000_000);
    expect(r.totalPayment).toBeCloseTo(r.disbursed + r.totalInterest, 4);
  });

  it("moratorium: simple interest accrues and joins the loan when EMIs start", () => {
    // 1 lakh in Jan 2026 at 12%, first EMI Jan 2027: Feb-Dec is 11 months × 1,000.
    const r = simulateLoan({ amount: 100_000, rate: 12, months: 60, start: "2027-01", tranches: [{ month: "2026-01", amount: 100_000 }], beforeEmi: "capitalise" });
    expect(r.capitalised).toBeCloseTo(11_000, 6);
    expect(r.preEmiInterest).toBe(0);
    expect(r.rows.find((x) => x.month === "2026-12")!.balance).toBeCloseTo(111_000, 6);
    const first = emiRows(r)[0];
    expect(first.interest).toBeCloseTo(1110, 6);
    expect(r.emi).toBeCloseTo(monthlyEmi(111_000, 12, 60), 6);
    expect(r.totalPayment).toBeCloseTo(r.disbursed + r.totalInterest, 4);
  });

  it("a tranche after EMIs start raises the EMI and keeps the end date", () => {
    const r = simulateLoan({
      amount: 800_000,
      rate: 9,
      months: 120,
      start: "2026-10",
      tranches: [
        { month: "2026-09", amount: 600_000 },
        { month: "2027-03", amount: 200_000 },
      ],
    });
    const rows = emiRows(r);
    expect(rows).toHaveLength(120);
    expect(rows.at(-1)!.month).toBe(addMonths("2026-10", 119));
    expect(rows[6].emi).toBeGreaterThan(rows[5].emi * 1.3);
    expect(r.emi).toBeCloseTo(monthlyEmi(600_000, 9, 120), 6);
    expect(r.fullEmi).toBeCloseTo(rows[6].emi, 6);
    expect(r.fullEmiMonth).toBe("2027-04");
  });
});

describe("floating-rate changes", () => {
  const base: LoanTerms = { amount: 2_500_000, rate: 8.5, months: 240, start: "2026-10" };
  it("keeping the EMI moves the end date", () => {
    const r = simulateLoan({ ...base, rateChanges: [{ month: "2028-10", rate: 9.5 }], onRateChange: "tenure" });
    expect(r.rows[30].emi).toBeCloseTo(r.emi, 6);
    expect(r.rows.length).toBeGreaterThan(240);
    expect(r.rows[30].rate).toBe(9.5);
    expect(r.rows.at(-1)!.balance).toBe(0);
  });
  it("keeping the end date moves the EMI", () => {
    const r = simulateLoan({ ...base, rateChanges: [{ month: "2028-10", rate: 9.5 }], onRateChange: "emi" });
    expect(r.rows).toHaveLength(240);
    expect(r.rows[24].emi).toBeGreaterThan(r.emi);
    expect(r.finalEmi).toBeGreaterThan(r.emi);
  });
  it("a rise the EMI cannot cover raises the EMI anyway", () => {
    const r = simulateLoan({ ...base, rateChanges: [{ month: "2027-10", rate: 20 }], onRateChange: "tenure" });
    expect(r.rateRaisedEmi).toBe(true);
    expect(r.rows.at(-1)!.balance).toBe(0);
    expect(r.rows.length).toBeLessThanOrEqual(241);
  });
  it("months to repay", () => {
    expect(monthsToRepay(1_000_000, 8.5, monthlyEmi(1_000_000, 8.5, 240))).toBe(240);
    expect(monthsToRepay(100_000, 12, 1000)).toBe(Infinity);
  });
});

describe("interest-only repayment", () => {
  it("pays the interest each month and the principal at the end", () => {
    const r = simulateLoan({ amount: 100_000, rate: 12, months: 12, start: "2026-10", repayment: "interest-only" });
    expect(r.rows).toHaveLength(12);
    expect(r.rows[0].emi).toBeCloseTo(1000, 9);
    expect(r.rows[11].emi).toBeCloseTo(101_000, 9);
    expect(r.totalInterest).toBeCloseTo(12_000, 9);
  });
  it("a prepayment lowers the interest that follows", () => {
    const r = simulateLoan({ amount: 100_000, rate: 12, months: 12, start: "2026-10", repayment: "interest-only", prepay: { oneTime: [{ month: "2026-12", amount: 50_000 }] } });
    expect(r.rows[3].emi).toBeCloseTo(500, 9);
  });
});

describe("GST on interest and the all-in rate", () => {
  it("charges GST on each month's interest", () => {
    const r = simulateLoan({ amount: 12_000, rate: 12, months: 3, start: "2026-10", gstOnInterestPct: 18 });
    expect(r.totalGst).toBeCloseTo(r.totalInterest * 0.18, 9);
    expect(r.totalPayment).toBeCloseTo(12_000 + r.totalInterest * 1.18, 6);
  });
  it("is the quoted rate with no fees, and more with them", () => {
    const r = simulateLoan({ amount: 1_000_000, rate: 8.5, months: 240, start: "2026-10" });
    expect(allInRate(r.disbursements, r.rows)).toBeCloseTo(8.5, 6);
    const lessFee = r.disbursements.map((d) => ({ ...d, amount: d.amount - 10_000 }));
    expect(allInRate(lessFee, r.rows)!).toBeGreaterThan(8.6);
  });
  it("a no-cost EMI's real cost is the GST", () => {
    // A 60,000 phone over 6 months at 15%: the loan is the EMIs' present value.
    const principal = presentValue(10_000, 15, 6);
    const r = simulateLoan({ amount: principal, rate: 15, months: 6, start: "2026-10", gstOnInterestPct: 18 });
    expect(r.emi).toBeCloseTo(10_000, 6);
    expect(r.totalInterest).toBeCloseTo(60_000 - principal, 6);
    expect(allInRate([{ month: "2026-09", amount: 60_000 }], r.rows)!).toBeGreaterThan(0);
  });
});

describe("several loans and a payoff plan", () => {
  const big: LoanTerms = { amount: 300_000, rate: 14, months: 60, start: "2026-10" };
  const small: LoanTerms = { amount: 50_000, rate: 10, months: 24, start: "2026-10" };
  const interest = (rs: LoanResult[]) => rs.reduce((s, r) => s + r.totalInterest, 0);

  it("without a plan, each loan runs as it would alone", () => {
    const [a, b] = simulatePortfolio([big, small]);
    expect(a.rows).toEqual(simulateLoan(big).rows);
    expect(b.rows).toEqual(simulateLoan(small).rows);
  });
  it("highest rate first saves more interest; smallest balance first closes a loan sooner", () => {
    const base = simulatePortfolio([big, small]);
    const avalanche = simulatePortfolio([big, small], { extra: 5000, strategy: "avalanche", rollover: true });
    const snowball = simulatePortfolio([big, small], { extra: 5000, strategy: "snowball", rollover: true });
    expect(interest(avalanche)).toBeLessThan(interest(base));
    expect(interest(avalanche)).toBeLessThan(interest(snowball));
    expect(snowball[1].rows.length).toBeLessThan(avalanche[1].rows.length);
    expect(avalanche[0].planPrepaid).toBeGreaterThan(0);
    for (const r of avalanche) expect(r.rows.at(-1)!.balance).toBe(0);
  });
  it("a no-cost EMI is paid last by highest-rate-first, whatever its nominal rate", () => {
    const card: LoanTerms = { amount: 60_000, rate: 15, months: 12, start: "2026-10", planRate: 0 };
    const [, c] = simulatePortfolio([big, card], { extra: 2000, strategy: "avalanche", rollover: false });
    expect(c.planPrepaid).toBe(0);
  });
  it("rollover sends a closed loan's EMI to the next one", () => {
    const base = simulatePortfolio([big, small]);
    const rolled = simulatePortfolio([big, small], { extra: 0, strategy: "avalanche", rollover: true });
    expect(rolled[1].rows).toEqual(base[1].rows);
    expect(rolled[0].rows.length).toBeLessThan(base[0].rows.length);
    // The first rolled month gets exactly the small loan's EMI.
    const firstExtra = rolled[0].rows.find((x) => x.planExtra > 0)!;
    expect(firstExtra.month).toBe(addMonths("2026-10", 24));
    expect(firstExtra.planExtra).toBeCloseTo(base[1].emi, 6);
  });
  it("a plan starting today leaves the past alone and rolls over only loans it sees close", () => {
    // The small loan closed in 2028; the plan starts in 2030. Its EMI is long gone from the
    // budget, so it is not extra money now, and the months before 2030 are as they were paid.
    const base = simulatePortfolio([big, small]);
    const later = simulatePortfolio([big, small], { extra: 0, strategy: "avalanche", rollover: true, from: "2030-01" });
    expect(later[0].rows).toEqual(base[0].rows);
    const withExtra = simulatePortfolio([big, small], { extra: 5000, strategy: "avalanche", rollover: true, from: "2030-01" });
    expect(withExtra[0].rows.filter((x) => x.month < "2030-01")).toEqual(base[0].rows.filter((x) => x.month < "2030-01"));
    expect(withExtra[0].rows.find((x) => x.planExtra > 0)!.month).toBe("2030-01");
  });
});

describe("tax deductions (old regime)", () => {
  it("caps a home loan's interest at Rs 2 lakh a year", () => {
    const r = simulateLoan({ amount: 3_000_000, rate: 9, months: 240, start: "2026-04" });
    const fy = taxDeductions(r.rows, "home", "2026-04").get(fyLabel(2026))!;
    expect(fy.interest).toBe(200_000);
    const principal = r.rows.filter((x) => x.month <= "2027-03").reduce((s, x) => s + x.principal, 0);
    expect(fy.principal).toBeCloseTo(principal, 6);
  });
  it("spreads pre-construction interest over five years from possession", () => {
    const r = simulateLoan({ amount: 1_000_000, rate: 9, months: 240, start: "2026-07", tranches: [{ month: "2024-06", amount: 1_000_000 }], beforeEmi: "pay-interest" });
    const tax = taxDeductions(r.rows, "home", "2026-07");
    // Pre-EMI interest of 7,500 a month: Jul 2024-Mar 2025 and Apr 2025-Mar 2026.
    const pool = 21 * 7500;
    expect(tax.get(fyLabel(2024))!.interest).toBe(0);
    expect(tax.get(fyLabel(2025))!.interest).toBe(0);
    const paid2026 = r.rows.filter((x) => x.month >= "2026-04" && x.month <= "2027-03").reduce((s, x) => s + x.interest, 0);
    expect(tax.get(fyLabel(2026))!.interest).toBeCloseTo(paid2026 + pool / 5, 6);
    expect(tax.get(fyLabel(2031))!.interest).toBeLessThan(paid2026); // the share has run out
  });
  it("allows an education loan's interest for eight years from the first payment", () => {
    const r = simulateLoan({ amount: 1_000_000, rate: 10, months: 180, start: "2026-04" });
    const tax = taxDeductions(r.rows, "education", "2026-04");
    expect(tax.get(fyLabel(2026))!.interest).toBeCloseTo(sum({ ...r, rows: r.rows.filter((x) => x.month <= "2027-03") }, (x) => x.interest), 6);
    expect(tax.get(fyLabel(2033))!.interest).toBeGreaterThan(0);
    expect(tax.get(fyLabel(2034))!.interest).toBe(0);
  });
});
