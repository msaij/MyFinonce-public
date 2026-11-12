import { describe, expect, it } from "vitest";

import type { Transaction } from "./api/holdings";
import {
  MC_MAX_DAYS,
  MC_MIN_DAYS,
  buildDraft,
  clampHorizonDays,
  daysToMonths,
  emptyForm,
  excessText,
  horizonAxis,
  horizonLabel,
  monthsToDays,
  excessTone,
  formFromTransaction,
  EARNING_NOW_REFERENCE_PCT,
  earningNowBasis,
  earningNowShade,
  formatMovePct,
  formatSignedInr,
  formatTer,
  goalSpanText,
  medianOutcomeText,
  windowPendingText,
  monthName,
  xirrPendingText,
  groupTransactionsByFund,
  heldDays,
  heldForText,
  holdingsTotals,
  investedForText,
  parseNumber,
  parsePortfolioKey,
  positionBadges,
  sellNowBreakdown,
  xirrReason,
  canSaveDraft,
  dayMoveSpan,
  dayTotals,
  needsNavConfirmation,
  sameAmount,
  thresholdFromInput,
  type TxnFormState,
} from "./holdings";

const base = (over: Partial<TxnFormState> = {}): TxnFormState => ({
  ...emptyForm(1, "2024-05-02"),
  schemeCode: 1001,
  value: "10000",
  ...over,
});

describe("goal median outcome", () => {
  it("states the time left in months, then years and months", () => {
    expect(goalSpanText(4.76)).toBe("4.8 months");
    expect(goalSpanText(1)).toBe("1.0 month");
    expect(goalSpanText(27.2)).toBe("2 yrs 3 months");
    expect(goalSpanText(12.1)).toBe("1 yr");
    expect(goalSpanText(23.8)).toBe("2 yrs");
  });

  it("reads as a gain from today, a yearly rate and the gap to the target", () => {
    const t = medianOutcomeText(
      { money_in: 5490031, still_to_invest: 0, gain: 147323, gain_pct: 2.683, rate_pct: 6.9, vs_target: -1554544 },
      4.76,
    );
    expect(t.gain).toBe("+₹1,47,323 (+2.7%) in 4.8 months");
    expect(t.rate).toBe("≈ 6.9% a year");
    expect(t.target).toBe("₹15.5L short");
    expect([t.gainTone, t.targetTone]).toEqual(["pos", "neg"]);
  });

  it("shows the gain on everything invested when SIPs are still to come", () => {
    const t = medianOutcomeText(
      { money_in: 6290031, still_to_invest: 800000, gain: 412800, gain_pct: 6.56, rate_pct: 7.1, vs_target: 230000 },
      27.2,
    );
    expect(t.gain).toBe("+₹4,12,800 on ₹62.9L invested (+6.6%) in 2 yrs 3 months");
    expect(t.target).toBe("₹2.3L above");
    expect(t.targetTone).toBe("pos");
  });
});

describe("if sold now", () => {
  const base = { current_value: 654503.77, latest_date: "05 Oct 2026", total_invested: 651500 };
  it("spells out STT, what you get and the profit for an equity-oriented fund", () => {
    const text = sellNowBreakdown({ ...base, sell_now_stt: 6.55, sell_now_value: 654497.22, sell_now_profit: 2997.22 })!;
    expect(text).toContain("STT 0.001%: ₹6.55");
    expect(text).toContain("you get ₹6,54,497.22");
    expect(text).toContain("You paid ₹6,51,500");
    expect(text).toContain("profit if sold: +₹2,997.22");
  });
  it("says why there is no STT for other funds", () => {
    expect(sellNowBreakdown({ ...base, sell_now_stt: 0, sell_now_value: 654503.77, sell_now_profit: 3003.77 })).toContain("no STT: not an equity-oriented fund");
  });
  it("gives nothing for a fund with no estimate (exchange-traded)", () => {
    expect(sellNowBreakdown({ ...base, sell_now_stt: null, sell_now_value: null, sell_now_profit: null })).toBeNull();
  });
});

describe("earning now shaded around the 7% reference", () => {
  const rgb = (s: string | null) => (s ?? "").match(/\d+/g)!.map(Number);
  it("is grey at 7% and reaches full red at 4% and full green at 10%", () => {
    expect(EARNING_NOW_REFERENCE_PCT).toBe(7);
    expect(earningNowShade(7)).toBe("rgb(240, 239, 236)");
    expect(earningNowShade(4)).toBe("rgb(240, 145, 137)");
    expect(earningNowShade(2)).toBe(earningNowShade(4)); // capped beyond 3 points
    expect(earningNowShade(10)).toBe("rgb(134, 209, 162)");
    expect(earningNowShade(14)).toBe(earningNowShade(10));
    expect(earningNowShade(null)).toBeNull();
  });
  it("deepens steadily with distance on each side", () => {
    // Red arm: green and blue channels fall as the rate drops further below 7%.
    const [r1, g1] = rgb(earningNowShade(6.5)), [r2, g2] = rgb(earningNowShade(5.5)), [, g3] = rgb(earningNowShade(4.5));
    expect(g1).toBeGreaterThan(g2);
    expect(g2).toBeGreaterThan(g3);
    expect(r1).toBe(240);
    expect(r2).toBe(240);
    // Green arm: red channel falls as the rate rises further above 7%.
    const [ra] = rgb(earningNowShade(7.5)), [rb] = rgb(earningNowShade(9));
    expect(ra).toBeGreaterThan(rb);
  });
});

describe("where an earning-now rate was read from", () => {
  it("names the span and the way it was measured", () => {
    const basis = (earning_now_method: "accrual" | "trend" | "trailing") =>
      earningNowBasis({ earning_now_method, earning_now_from: "2026-10-31", earning_now_to: "2026-11-08" });
    expect(basis("accrual")).toMatch(/^The interest in its weekend NAVs, 31 Oct 2026 to 08 Nov 2026, annualised\./);
    expect(basis("trend")).toMatch(/^The trend of its NAV from 31 Oct 2026 to 08 Nov 2026, annualised/);
    expect(basis("trailing")).toBe("NAV growth from 31 Oct 2026 to 08 Nov 2026, annualised.");
  });
  it("says nothing without a rate", () => {
    expect(earningNowBasis({ earning_now_method: null, earning_now_from: null, earning_now_to: null })).toBeUndefined();
  });
});

describe("day and window percentages", () => {
  it("never prints a signed zero, and keeps a liquid portfolio's small moves visible", () => {
    // Portfolio S on 29 Sep 2026: -0.0013% and peers +0.0007% read "-0.00% · peers +0.00%".
    expect(formatMovePct(-0.001344)).toBe("-0.001%");
    expect(formatMovePct(0.000692)).toBe("+0.001%");
    expect(formatMovePct(-0.0003)).toBe("0.000%");
    expect(formatMovePct(0.05729)).toBe("+0.057%");
    expect(formatMovePct(0.10141)).toBe("+0.10%");
    expect(formatMovePct(-0.24)).toBe("-0.24%");
    expect(formatMovePct(null)).toBe("-");
  });
});

describe("buildDraft", () => {
  it("sends amount for an amount-mode purchase, units null, NAV omitted when blank", () => {
    const { draft, missing } = buildDraft(base());
    expect(missing).toBeNull();
    expect(draft).toMatchObject({ amount: 10000, units: null, nav: null, apply_stamp_duty: true, txn_type: "BUY" });
  });

  it("sends units in units mode and accepts Indian digit grouping and a rupee sign", () => {
    const { draft } = buildDraft(base({ mode: "units", value: "1,25,000.5" }));
    expect(draft).toMatchObject({ units: 125000.5, amount: null });
    expect(parseNumber("₹ 1,000")).toBe(1000);
  });

  it("explains what is missing instead of producing a half draft", () => {
    expect(buildDraft(base({ schemeCode: null })).missing).toBe("Choose a fund.");
    expect(buildDraft(base({ value: "" })).missing).toMatch(/amount or units/);
    expect(buildDraft(base({ txnType: "SWITCH" })).missing).toMatch(/switch into/);
    expect(buildDraft(base({ nav: "-3" })).missing).toMatch(/NAV must be/);
  });

  it("redeem-all needs no value and never sends one", () => {
    const { draft } = buildDraft(base({ txnType: "REDEEM", redeemAll: true, value: "" }));
    expect(draft).toMatchObject({ redeem_all: true, amount: null, units: null, apply_stamp_duty: false });
  });

  it("dividends are always an amount, whatever the mode toggle says", () => {
    const { draft } = buildDraft(base({ txnType: "DIVIDEND_PAYOUT", mode: "units", value: "250" }));
    expect(draft).toMatchObject({ amount: 250, units: null });
  });

  it("a switch carries its target and stamp duty (the switch-in leg is a purchase)", () => {
    const { draft } = buildDraft(base({ txnType: "SWITCH", switchTo: 2002, mode: "units", value: "10" }));
    expect(draft).toMatchObject({ switch_to_scheme_code: 2002, units: 10, apply_stamp_duty: true });
  });
});

const txn = (over: Partial<Transaction>): Transaction =>
  ({
    id: 7, portfolio_id: 1, scheme_code: 1001, txn_type: "BUY", trade_date: "2024-01-02",
    amount: "10000.00", units: "250.123000", nav: "39.9800", nav_source: "amfi_auto",
    stamp_duty: "0.50", switch_group: null, notes: null, deleted_at: null, ...over,
  }) as Transaction;

describe("formFromTransaction", () => {
  it("re-enters a purchase by amount with AMFI NAV left blank", () => {
    const f = formFromTransaction(txn({}));
    expect(f).toMatchObject({ mode: "amount", value: "10000.00", nav: "", applyStampDuty: true });
  });

  it("re-enters a redemption by units and keeps a user NAV", () => {
    const f = formFromTransaction(txn({ txn_type: "REDEEM", nav_source: "user", stamp_duty: "0.00" }));
    expect(f).toMatchObject({ mode: "units", value: "250.123000", nav: "39.9800", applyStampDuty: false });
  });
});

describe("labels", () => {
  it("parses deep-link portfolio keys strictly", () => {
    expect(parsePortfolioKey("all")).toBe("all");
    expect(parsePortfolioKey("12")).toBe(12);
    expect(parsePortfolioKey("0")).toBeNull();
    expect(parsePortfolioKey("abc")).toBeNull();
    expect(parsePortfolioKey(null)).toBeNull();
  });

  it("signs rupee amounts so gains never rely on colour alone", () => {
    expect(formatSignedInr(1234.5)).toMatch(/^\+₹1,234\.5/);
    expect(formatSignedInr(-56.1)).toMatch(/^−₹56\.1/);
    expect(formatSignedInr(null)).toBe("-");
  });

  it("prints every TER at 4 decimals, unsigned, whatever its magnitude", () => {
    expect(formatTer(0.09)).toBe("0.0900");
    expect(formatTer(3.83)).toBe("3.8300");
    // The peer spread is a TER too: it used to print at 2 decimals beside the same
    // number at 4, so one median read as both "1.47%" and "1.4650%".
    expect(formatTer(1.4649999999999999)).toBe("1.4650");
    expect(formatTer("0.2")).toBe("0.2000");
    expect(formatTer(0)).toBe("0.0000");
    expect(formatTer(null)).toBe("-");
    expect(formatTer(undefined)).toBe("-");
    // A fee never wears a "+" -- that would read as a gain.
    expect(formatTer(1.5).startsWith("+")).toBe(false);
  });

  it("badges and XIRR reasons are human-readable", () => {
    expect(positionBadges({ is_closed: false, flags: { regular_plan: true, stale_nav: true, split_adjusted: false } })).toEqual([
      "Regular plan",
      "Stale NAV",
    ]);
    expect(xirrReason("too_short")).toMatch(/30 days/);
    expect(xirrReason(null)).toBe("");
  });
});

describe("fund names and grouping", () => {
  it("groups by fund, newest first, with money in and out per fund", () => {
    const groups = groupTransactionsByFund([
      txn({ id: 1, scheme_code: 1, display_name: "A Fund (Direct - Growth) [1]", trade_date: "2024-01-01", amount: "100.00" }),
      txn({ id: 2, scheme_code: 2, scheme_name: "B Fund", trade_date: "2024-03-01", amount: "50.00" }),
      txn({ id: 3, scheme_code: 1, scheme_name: "A Fund", trade_date: "2024-02-01", txn_type: "SIP", amount: "20.00" }),
      txn({ id: 4, scheme_code: 1, scheme_name: "A Fund", trade_date: "2024-02-15", txn_type: "REDEEM", amount: "30.00" }),
    ]);
    expect(groups.map((g) => g.scheme_code)).toEqual([2, 1]);
    expect(groups[1].name).toBe("A Fund (Direct - Growth) [1]");
    expect(groupTransactionsByFund([txn({ scheme_code: 9 })])[0].name).toBe("Scheme 9");
    expect(groups[1].transactions.map((t) => t.id)).toEqual([4, 3, 1]);
    expect(groups[1]).toMatchObject({ paid_in: 120, taken_out: 30, last_date: "2024-02-15" });
  });

  it("counts money paid in the way If sold now does: a reinvested dividend never left the fund", () => {
    const [g] = groupTransactionsByFund([
      txn({ id: 1, amount: "1000.00" }),
      txn({ id: 2, txn_type: "DIVIDEND_REINVEST", amount: "50.00", trade_date: "2024-03-01" }),
    ]);
    expect(g.paid_in).toBe(1000);
  });

  it("lists deleted rows when asked but never counts them", () => {
    const [g] = groupTransactionsByFund([txn({ id: 1, amount: "1000.00" }), txn({ id: 2, amount: "500.00", deleted_at: "2024-05-01T10:00:00" })]);
    expect(g.transactions).toHaveLength(2);
    expect(g.paid_in).toBe(1000);
  });
});

describe("the 1-day total", () => {
  const pos = (day_change: number, day_base: number, is_closed = false) => ({ day_change, day_base, is_closed });

  it("counts a fund closed on the latest NAV date even while closed rows are hidden, so it equals the tile", () => {
    // A full switch-out allotted at the latest NAV: the units were held through the move.
    const all = [pos(120, 100000), pos(-30, 50000, true)];
    expect(dayTotals(all, false)).toEqual({ day: 90, base: 150000, closedMoving: 1 });
    expect(dayTotals(all, true).closedMoving).toBe(0);
  });

  it("names the dates its moves span when they are more than one day's", () => {
    const p = (prev_nav_date: string, latest_date: string, day_base = 1000) => ({ prev_nav_date, latest_date, day_base });
    // A Saturday: an arbitrage fund's Thu-Fri move beside liquid funds' Fri-Sun.
    expect(dayMoveSpan([p("2026-11-05", "2026-11-06"), p("2026-11-06", "2026-11-08")])).toBe("5–8 Nov");
    expect(dayMoveSpan([p("2026-10-30", "2026-11-02")])).toBe("30 Oct – 2 Nov");
    // An ordinary day says nothing; a fund with no base (bought at the latest NAV) is not in the tile.
    expect(dayMoveSpan([p("2026-11-04", "2026-11-05"), p("2026-11-01", "2026-11-05", 0)])).toBeNull();
    expect(dayMoveSpan([])).toBeNull();
  });
});

describe("the save gate and confirmations", () => {
  const draft = { portfolio_id: 1, scheme_code: 1001, txn_type: "BUY" as const, trade_date: "2024-05-02", amount: 100 };

  it("saves only the exact draft the last preview passed", () => {
    expect(canSaveDraft({ draft, previewedDraft: draft, preview: { ok: true }, saving: false })).toBe(true);
    expect(canSaveDraft({ draft, previewedDraft: { ...draft }, preview: { ok: true }, saving: false })).toBe(false); // a newer draft
    expect(canSaveDraft({ draft, previewedDraft: draft, preview: { ok: false }, saving: false })).toBe(false);
    expect(canSaveDraft({ draft, previewedDraft: draft, preview: undefined, saving: false })).toBe(false);
    expect(canSaveDraft({ draft, previewedDraft: draft, preview: { ok: true }, saving: true })).toBe(false);
    expect(canSaveDraft({ draft: null, previewedDraft: null, preview: { ok: true }, saving: false })).toBe(false);
  });

  it("asks to confirm a typed NAV only when the ledger refused it for that reason", () => {
    const err = { txn_id: null, scheme_code: 1001, trade_date: "2024-05-02", message: "far from AMFI's" };
    expect(needsNavConfirmation({ ok: false, errors: [{ ...err, code: "nav_unconfirmed" }] })).toBe(true);
    expect(needsNavConfirmation({ ok: false, errors: [err] })).toBe(false);
    expect(needsNavConfirmation({ ok: true, errors: [] })).toBe(false);
    expect(needsNavConfirmation(undefined)).toBe(false);
  });

  it("sends the confirmation only with a typed NAV, and a changed NAV must be confirmed again", () => {
    expect(buildDraft(base({ value: "100", nav: "45.10", navConfirmed: true })).draft?.nav_confirmed).toBe(true);
    expect(buildDraft(base({ value: "100", nav: "", navConfirmed: true })).draft?.nav_confirmed).toBe(false);
  });

  it("an empty alert threshold means the default, never 0", () => {
    expect(thresholdFromInput("")).toBeNull();
    expect(thresholdFromInput("0")).toBeNull();
    expect(thresholdFromInput("15")).toBe(15);
  });

  it("a goal amount is unchanged within half a paisa, as the server judges it", () => {
    expect(sameAmount(100000.004, 100000)).toBe(true);
    expect(sameAmount(100000.01, 100000)).toBe(false);
    expect(sameAmount(null, 100000)).toBe(false);
  });
});
describe("Monte Carlo horizon", () => {
  it("spans exactly one month to five years, in calendar days", () => {
    expect(monthsToDays(1)).toBe(MC_MIN_DAYS);
    expect(monthsToDays(60)).toBe(MC_MAX_DAYS);
    expect(monthsToDays(12)).toBe(365);
  });

  it("clamps anything typed outside the range instead of sending it", () => {
    expect(clampHorizonDays(5)).toBe(30);
    expect(clampHorizonDays(99999)).toBe(1826);
    expect(clampHorizonDays(Number.NaN)).toBe(365);
    expect(clampHorizonDays(45.6)).toBe(46);
  });

  it("keeps the months slider in step with a typed day count", () => {
    expect(daysToMonths(45)).toBe(1);
    expect(daysToMonths(183)).toBe(6);
    expect(daysToMonths(1826)).toBe(60);
  });

  it("labels the horizon in a natural unit but always states the exact days", () => {
    expect(horizonLabel(45)).toBe("45 days");
    expect(horizonLabel(183)).toBe("6 months (183 days)");
    expect(horizonLabel(913)).toBe("2.5 years (913 days)");
    expect(horizonLabel(1826)).toBe("5 years (1826 days)");
  });

  it("picks an axis unit that reads naturally at any horizon", () => {
    expect(horizonAxis(45).unit).toBe("Day");
    expect(horizonAxis(365).unit).toBe("Month");
    expect(horizonAxis(1826).unit).toBe("Year");
  });
});

describe("Holdings table", () => {
  const row = (over: Partial<Record<string, number | null>>) => ({
    cost_basis: 1000, current_value: 1100, unrealised_gain: 100, day_change: 5, realised_gain: 0, weight_pct: 50, annual_fee: 1.1, ...over,
  }) as Parameters<typeof holdingsTotals>[0][number];

  it("totals exactly the rows shown, with the % on the cost of what is still held", () => {
    const t = holdingsTotals([row({}), row({ cost_basis: 3000, current_value: 2700, unrealised_gain: -300, day_change: -2, realised_gain: 40, annual_fee: 5.4 })]);
    expect(t).toMatchObject({ invested: 4000, value: 3800, unrealised: -200, day: 3, realised: 40, weight: 100 });
    expect(t.unrealisedPct).toBeCloseTo(-5);
    expect(t.annualFee).toBeCloseTo(6.5);
  });

  it("has no fee total when no fund has a TER, rather than a false zero", () => {
    expect(holdingsTotals([row({ annual_fee: null })]).annualFee).toBeNull();
    expect(holdingsTotals([]).unrealisedPct).toBeNull();
  });

  it("leaves a fund with no NAV out of Invested, as the tiles do, instead of showing its cost as a loss", () => {
    const unpriced = { ...row({ cost_basis: 5000, current_value: 0, unrealised_gain: null }), flags: { unpriced: true } };
    expect(holdingsTotals([row({}), unpriced])).toMatchObject({ invested: 1000, unrealised: 100 });
    expect(positionBadges({ is_closed: false, flags: { regular_plan: false, stale_nav: false, split_adjusted: false, unpriced: true } })).toEqual(["No NAV"]);
  });

  it("states the holding period as calendar years, months and days", () => {
    expect(heldDays("2026-09-15", "2026-09-24")).toBe(9);
    expect(heldDays(null, "2026-09-24")).toBeNull();
    const asOf = "2026-11-11";
    expect(heldForText("2026-11-11", asOf)).toBe("0d");
    expect(heldForText("2026-11-04", asOf)).toBe("7d");
    expect(heldForText("2026-10-11", asOf)).toBe("1m");
    expect(heldForText("2026-09-12", asOf)).toBe("1m 30d"); // 60 days: the old "1 months"
    expect(heldForText("2026-08-26", asOf)).toBe("2m 16d");
    expect(heldForText("2025-11-11", asOf)).toBe("1y");
    expect(heldForText("2025-09-03", asOf)).toBe("1y 2m 8d");
    expect(heldForText("2024-03-15", asOf)).toBe("2y 7m 27d");
    expect(heldForText("2021-11-01", asOf)).toBe("5y 10d");
    expect(heldForText("2026-03-15T00:00:00", "2026-10-15")).toBe("7m");
  });

  it("counts held-for months across month ends and leap days", () => {
    expect(heldForText("2026-01-31", "2026-02-27")).toBe("27d");
    expect(heldForText("2026-01-31", "2026-02-28")).toBe("1m");
    expect(heldForText("2026-01-31", "2026-03-01")).toBe("1m 1d");
    expect(heldForText("2024-02-29", "2025-02-28")).toBe("1y");
    expect(heldForText("2023-12-20", "2024-01-05")).toBe("16d");
  });

  it("leaves held-for blank without both dates", () => {
    expect(heldForText(null, "2026-11-11")).toBe("");
    expect(heldForText("2026-11-01", undefined)).toBe("");
    expect(heldForText("2026-11-12", "2026-11-11")).toBe("0d");
  });

  it("says how long the money behind a gain was invested", () => {
    expect(investedForText(330.75)).toBe("~331 days");
    expect(investedForText(1)).toBe("~1 day");
    expect(investedForText(456)).toBe("~1 yr 3 mo");
    expect(investedForText(730)).toBe("~2 yr");
    expect(investedForText(null)).toBe("");
  });
});

describe("KPI comparison wording", () => {
  it("states the gap to the benchmark in percentage points, with a direction", () => {
    expect(excessText(0.0612)).toBe("+0.06 pp ahead of peers");
    expect(excessText(-0.12)).toBe("−0.12 pp behind peers");
  });

  it("calls a sub-rounding gap level rather than reading noise as a lead", () => {
    expect(excessText(0.004)).toBe("level with peers");
    expect(excessTone(0.004)).toBe("neutral");
  });

  it("tones the comparison by the gap, not by the return, and says nothing without a benchmark", () => {
    expect(excessTone(0.2)).toBe("pos");
    expect(excessTone(-0.2)).toBe("neg");
    expect(excessText(null)).toBe("");
    expect(excessTone(undefined)).toBe("neutral");
  });

  it("promises a date for a withheld XIRR instead of repeating the reason", () => {
    expect(xirrPendingText("too_short", "2026-10-15")).toBe("Shows from 15 Oct 2026");
    expect(xirrPendingText("no_solution", null)).not.toMatch(/Shows from/);
  });

  it("counts down business days for a window that is not available yet", () => {
    expect(windowPendingText(2)).toBe("Needs 2 more business days");
    expect(windowPendingText(1)).toBe("Needs 1 more business day");
  });

  it("names a month the same in every browser, September included", () => {
    expect(monthName("2026-09")).toBe("Sep");
    expect(monthName("2026-10", true)).toBe("October");
  });
});
