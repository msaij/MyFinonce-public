/**
 * Loans: one loan's month-by-month schedule, and several loans run side by side.
 *
 * Interest is charged each month on what is still owed (the reducing-balance method Indian
 * lenders use), and the equated monthly instalment repays a balance B over n months:
 *
 *   EMI = B · r · (1 + r)^n / ((1 + r)^n − 1),   r = annual rate / 12 / 100
 *
 * On top of a plain loan, a schedule can carry:
 *  - disbursement in stages (an under-construction home, an education loan paid per year),
 *    with either interest-only "pre-EMI" payments or a moratorium before the first EMI;
 *  - a flat rate (interest on the original amount for the whole tenure), converted to the
 *    reducing rate that gives the same EMI;
 *  - interest-only repayment with the principal at the end (common for gold loans);
 *  - floating-rate changes, absorbed by the tenure or by the EMI;
 *  - prepayments (monthly, yearly, one-time, an EMI step-up), which reduce the tenure or EMI;
 *  - GST on the interest part (credit-card and consumer EMIs).
 *
 * A disbursement in month M is first charged interest in month M + 1, the month its first
 * payment falls in. That is how a plain loan works too: disbursed the month before its first
 * EMI, with one month's interest in that EMI.
 */

export interface Prepayments {
  /** "YYYY-MM" from which the recurring prepayments (monthly, yearly, EMI step-up) begin,
   *  e.g. once a lender's lock-in ends. Unset: from the first EMI. One-time prepayments
   *  carry their own month and are not affected. */
  startMonth?: string;
  /** Extra paid every month, from `startMonth`. */
  monthly?: number;
  /** Extra paid once a year, in `yearlyMonth` (1-12), e.g. from an annual bonus. */
  yearly?: number;
  yearlyMonth?: number;
  /** EMI raised by this % on each loan anniversary (only with the "tenure" effect). */
  stepUpPct?: number;
  /** One-off payments. */
  oneTime?: { month: string; amount: number }[];
  /** What the lender does after a prepayment. */
  effect?: "tenure" | "emi";
}

export interface Tranche {
  month: string;
  amount: number;
}

export interface RateChange {
  /** The first month charged at the new rate. */
  month: string;
  rate: number;
}

export interface LoanTerms {
  /** The amount lent. With `tranches`, they say how much and when instead. */
  amount: number;
  /** Annual %, as quoted: reducing, or flat with `method: "flat"`. */
  rate: number;
  /** Number of EMIs, counted from `start`. */
  months: number;
  /** "YYYY-MM" of the first EMI (of the principal, for interest-only). */
  start: string;
  method?: "reducing" | "flat";
  repayment?: "emi" | "interest-only";
  /** Disbursements. Unset or empty: all of `amount` the month before the first EMI. */
  tranches?: Tranche[];
  /** Before the first EMI: pay each month's interest ("pre-EMI"), or let it accrue as simple
   *  interest and join the loan when EMIs start (a moratorium, as education loans do). */
  beforeEmi?: "pay-interest" | "capitalise";
  /** Floating-rate resets. Ignored for a flat-rate loan. */
  rateChanges?: RateChange[];
  /** After a rate change: keep the EMI and move the end date (the lender default), or keep
   *  the end date and change the EMI. */
  onRateChange?: "tenure" | "emi";
  prepay?: Prepayments;
  /** GST charged on each month's interest, in % (18 for card EMIs). */
  gstOnInterestPct?: number;
  /** The rate a payoff plan ranks this loan by, when it is not the rate charged: 0 for a
   *  no-cost EMI, whose interest comes back as a discount that closing it early forfeits. */
  planRate?: number;
}

export interface LoanRow {
  /** 1-based instalment number; 0 before the first EMI. */
  n: number;
  /** "YYYY-MM". */
  month: string;
  /** "pre": before the first EMI (pre-EMI interest or a moratorium). */
  phase: "pre" | "emi";
  /** The instalment paid this month: the EMI, or the interest alone before EMIs start and
   *  on an interest-only loan. The last one absorbs rounding. */
  emi: number;
  principal: number;
  /** Interest charged this month, paid or accrued. */
  interest: number;
  /** Of `interest`, the part accrued rather than paid (a moratorium). */
  capitalised: number;
  /** Extra paid towards principal this month, beyond the EMI. */
  prepayment: number;
  /** Of `prepayment`, the part from a portfolio payoff plan. */
  planExtra: number;
  /** Lent this month. */
  disbursed: number;
  /** GST on this month's interest. */
  gst: number;
  /** The annual rate this month was charged at. */
  rate: number;
  /** Still owed after this month, accrued moratorium interest included. */
  balance: number;
}

export interface LoanResult {
  /** The first EMI. */
  emi: number;
  /** The EMI once everything is disbursed: the one most of the loan is paid at. */
  fullEmi: number;
  fullEmiMonth: string;
  /** The EMI in force when the loan ends (differs with a step-up, prepayments that reduce
   *  the EMI, staged disbursement or a rate change). */
  finalEmi: number;
  rows: LoanRow[];
  /** All interest charged, paid or accrued. */
  totalInterest: number;
  /** Interest paid before the first EMI. */
  preEmiInterest: number;
  /** Interest accrued during a moratorium and added to the loan. */
  capitalised: number;
  totalPrepaid: number;
  /** Of `totalPrepaid`, the part from a portfolio payoff plan. */
  planPrepaid: number;
  totalGst: number;
  /** Everything lent. */
  disbursed: number;
  /** Everything paid: instalments, prepayments and GST. */
  totalPayment: number;
  /** The reducing rate the loan starts at: the quoted rate, or a flat rate converted. */
  effectiveRate: number;
  /** A rate rise outgrew the EMI under "keep EMI", so the EMI had to rise anyway. */
  rateRaisedEmi: boolean;
  disbursements: Tranche[];
}

export function monthlyEmi(principal: number, annualRatePct: number, months: number): number {
  if (principal <= 0 || months <= 0) return 0;
  const r = annualRatePct / 1200;
  if (r === 0) return principal / months;
  const f = Math.pow(1 + r, months);
  return (principal * r * f) / (f - 1);
}

/** What a run of `months` equal payments of `emi` is worth today: the loan they repay. */
export function presentValue(emi: number, annualRatePct: number, months: number): number {
  const r = annualRatePct / 1200;
  if (r === 0) return emi * months;
  return (emi * (1 - Math.pow(1 + r, -months))) / r;
}

/** Whole months for `emi` to repay `balance` (the last one smaller); Infinity when the EMI
 *  does not even cover the interest. */
export function monthsToRepay(balance: number, annualRatePct: number, emi: number): number {
  if (balance <= EPS) return 0;
  if (emi <= 0) return Infinity;
  const r = annualRatePct / 1200;
  if (r === 0) return Math.ceil(balance / emi - 1e-9);
  if (emi <= balance * r + 1e-9) return Infinity;
  return Math.ceil(-Math.log(1 - (balance * r) / emi) / Math.log(1 + r) - 1e-9);
}

/**
 * A flat rate charges interest on the original amount for the whole tenure:
 * EMI = P · (1 + flat · years) / months. This is the reducing rate with the same EMI,
 * the one that says what the loan really costs: a 9% flat car loan over 5 years is
 * about 15.7% on a reducing balance.
 */
export function flatToReducing(flatRatePct: number, months: number): number {
  if (!(flatRatePct > 0) || !(months > 0)) return 0;
  const target = (1 + (flatRatePct / 100) * (months / 12)) / months;
  let lo = 0;
  let hi = 1000;
  for (let i = 0; i < 200; i++) {
    const mid = (lo + hi) / 2;
    if (monthlyEmi(1, mid, months) < target) lo = mid;
    else hi = mid;
  }
  return (lo + hi) / 2;
}

export function addMonths(ym: string, k: number): string {
  const [y, m] = ym.split("-").map(Number);
  const idx = y * 12 + (m - 1) + k;
  return `${Math.floor(idx / 12)}-${String((idx % 12) + 1).padStart(2, "0")}`;
}

/** A tenure in months as years, to 2 decimals: enough that every whole number of months
 *  from 1 to 600 converts back to itself (15 -> 1.25 -> 15; one decimal made it 16). */
export const monthsToYears = (n: number) => Math.round((n / 12) * 100) / 100;
export const yearsToMonths = (y: number) => Math.round(y * 12);

/** Months from `a` to `b` ("YYYY-MM"); negative when b is earlier. */
export function monthsBetween(a: string, b: string): number {
  const [ay, am] = a.split("-").map(Number);
  const [by, bm] = b.split("-").map(Number);
  return by * 12 + bm - (ay * 12 + am);
}

export const YM = /^\d{4}-\d{2}$/;
const EPS = 0.005; // half a paisa: anything smaller is rounding, not debt
/** No schedule runs longer than this many months, whatever the inputs. */
const MAX_MONTHS = 1300;

/**
 * One loan, advanced a month at a time. `simulateLoan` runs it alone; `simulatePortfolio`
 * runs several in step, so a payoff plan can move money between them as they go.
 */
export class LoanRun {
  readonly start: string;
  readonly firstMonth: string;
  readonly lastTranche: string;
  readonly disbursements: Tranche[];
  /** The reducing rate in force. */
  rate: number;
  /** Principal still owed. */
  balance = 0;
  /** Moratorium interest not yet added to the loan. */
  accrued = 0;
  /** The scheduled EMI (unused for interest-only). */
  emi = 0;
  closed = false;
  closedMonth?: string;
  /** The row of the month just stepped, while a plan may still add to it. */
  row: LoanRow | null = null;

  private readonly t: LoanTerms;
  private readonly custom: boolean;
  private readonly baseRate: number;
  private readonly repayment: "emi" | "interest-only";
  private readonly effect: "tenure" | "emi";
  private readonly tranches = new Map<string, number>();
  private readonly rates = new Map<string, number>();
  private readonly oneTime = new Map<string, number>();
  private n = 0;
  /** The instalment number of the last scheduled EMI; moves with a rate change. */
  private endN: number;
  private firstEmi = 0;
  private fullEmi?: number;
  private fullEmiMonth?: string;
  private rateRaisedEmi = false;

  constructor(t: LoanTerms) {
    this.t = t;
    this.start = t.start;
    this.repayment = t.repayment ?? "emi";
    this.effect = t.prepay?.effect ?? "tenure";
    const flat = t.method === "flat";
    this.baseRate = flat ? flatToReducing(t.rate, t.months) : t.rate;
    this.rate = this.baseRate;
    this.endN = t.months;

    const given = (t.tranches ?? []).filter((x) => x.amount > 0 && YM.test(x.month));
    this.custom = given.length > 0;
    this.disbursements = this.custom ? [...given].sort((a, b) => (a.month < b.month ? -1 : a.month > b.month ? 1 : 0)) : [{ month: addMonths(t.start, -1), amount: t.amount }];
    for (const d of this.disbursements) this.tranches.set(d.month, (this.tranches.get(d.month) ?? 0) + d.amount);
    this.firstMonth = this.disbursements[0].month;
    this.lastTranche = this.disbursements[this.disbursements.length - 1].month;

    if (!flat) for (const c of t.rateChanges ?? []) if (YM.test(c.month) && c.rate >= 0) this.rates.set(c.month, c.rate);
    for (const p of t.prepay?.oneTime ?? []) if (p.amount > 0) this.oneTime.set(p.month, (this.oneTime.get(p.month) ?? 0) + p.amount);
  }

  /** What a payoff plan ranks this loan by under "highest rate first". */
  get planRate(): number {
    return this.t.planRate ?? this.rate;
  }

  /** The EMI a payoff plan frees up once this loan is closed. */
  get freedEmi(): number {
    return this.repayment === "emi" ? this.emi : this.firstEmi;
  }

  /** Months left as the loan stands, counting instalment `n`. */
  private remaining(n: number, rate: number): number {
    if (this.effect === "emi") return Math.max(1, this.endN - n + 1);
    const p = monthsToRepay(this.balance, rate, this.emi);
    return Math.max(1, Number.isFinite(p) ? p : this.endN - n + 1);
  }

  step(month: string): LoanRow | null {
    this.row = null;
    if (this.closed || month < this.firstMonth) return null;
    const t = this.t;
    const pre = month < this.start;
    const prevRate = this.rate;
    const newRate = this.rates.get(month);
    const changed = newRate !== undefined && newRate !== this.rate;
    if (changed) this.rate = newRate;
    const r = this.rate / 1200;

    let interest = this.balance * r;
    let pay = 0;
    let principal = 0;
    let capitalised = 0;
    let extra = 0;

    if (pre) {
      if (t.beforeEmi === "capitalise") {
        capitalised = interest;
        this.accrued += interest;
      } else pay = interest;
    } else {
      this.n = monthsBetween(this.start, month) + 1;
      const n = this.n;
      if (n === 1) {
        // The moratorium's interest joins the loan, and the EMI is set on what is owed now.
        this.balance += this.accrued;
        this.accrued = 0;
        interest = this.balance * r;
        this.emi = this.repayment === "emi" ? monthlyEmi(this.balance, this.rate, t.months) : 0;
        this.firstEmi = this.repayment === "emi" ? this.emi : interest;
      } else if (changed && this.repayment === "emi") {
        const left = this.remaining(n, prevRate);
        if (t.onRateChange === "emi") this.emi = monthlyEmi(this.balance, this.rate, left);
        else {
          const need = monthsToRepay(this.balance, this.rate, this.emi);
          if (Number.isFinite(need)) this.endN = n - 1 + need;
          else {
            // The new rate's interest alone exceeds the EMI: the loan would never end.
            this.emi = monthlyEmi(this.balance, this.rate, left);
            this.rateRaisedEmi = true;
          }
        }
      }

      const prepay = t.prepay ?? {};
      // "YYYY-MM" strings compare correctly as text.
      const recurring = !prepay.startMonth || month >= prepay.startMonth;
      if (this.repayment === "emi") {
        // A step-up still lands on a loan anniversary, the first one on or after the start month.
        if (this.effect === "tenure" && prepay.stepUpPct && recurring && n > 1 && (n - 1) % 12 === 0) this.emi *= 1 + prepay.stepUpPct / 100;
        pay = this.emi;
        principal = this.emi - interest;
        // The last scheduled month, or an EMI that would overpay: settle exactly what is owed.
        if ((this.effect === "emi" && n >= this.endN) || principal >= this.balance - EPS) {
          principal = this.balance;
          pay = this.balance + interest;
        }
      } else {
        pay = interest;
        if (n >= this.endN) {
          principal = this.balance;
          pay += principal;
        }
      }
      this.balance -= principal;
      if (this.fullEmi === undefined && month > this.lastTranche) {
        this.fullEmi = this.repayment === "emi" ? this.emi : interest;
        this.fullEmiMonth = month;
      }

      if (this.balance > EPS) {
        extra = (recurring ? prepay.monthly ?? 0 : 0) + (this.oneTime.get(month) ?? 0);
        if (recurring && prepay.yearly && Number(month.slice(5)) === (prepay.yearlyMonth ?? 3)) extra += prepay.yearly;
        extra = Math.min(Math.max(0, extra), this.balance);
        this.balance -= extra;
        // Same end date, smaller EMI: re-spread what is left over the months that remain.
        if (extra > 0 && this.effect === "emi" && this.repayment === "emi" && this.balance > EPS) this.emi = monthlyEmi(this.balance, this.rate, Math.max(1, this.endN - n));
      }
    }

    const disbursed = this.tranches.get(month) ?? 0;
    if (disbursed > 0) {
      if (!pre && this.repayment === "emi") {
        // A tranche after EMIs began raises the EMI, keeping the end date.
        const left = this.balance > EPS ? this.remaining(this.n + 1, this.rate) : Math.max(1, this.endN - this.n);
        this.balance += disbursed;
        this.emi = monthlyEmi(this.balance, this.rate, left);
      } else this.balance += disbursed;
    }

    if (this.balance < EPS) this.balance = 0;
    const row: LoanRow = {
      n: pre ? 0 : this.n,
      month,
      phase: pre ? "pre" : "emi",
      emi: pay,
      principal,
      interest,
      capitalised,
      prepayment: extra,
      planExtra: 0,
      disbursed,
      gst: ((interest - capitalised) * (t.gstOnInterestPct ?? 0)) / 100,
      rate: this.rate,
      balance: this.balance + this.accrued,
    };
    if (!pre && ((this.balance === 0 && month >= this.lastTranche) || this.n >= MAX_MONTHS)) {
      this.closed = true;
      this.closedMonth = month;
    }
    this.row = row;
    // A plain loan's disbursement month has nothing to show; a staged one lists every tranche.
    if (pre && (!this.custom || (interest === 0 && disbursed === 0))) return null;
    return row;
  }

  /** Pays `amount` off the principal in the month just stepped, after its EMI; returns how
   *  much was used (no more than is owed). For a payoff plan: the EMI stays, the loan ends sooner. */
  prepay(amount: number): number {
    const row = this.row;
    if (!row || row.phase !== "emi" || this.closed || !(amount > 0)) return 0;
    const used = Math.min(amount, this.balance);
    this.balance -= used;
    if (this.balance < EPS) this.balance = 0;
    row.prepayment += used;
    row.planExtra += used;
    row.balance = this.balance + this.accrued;
    if (this.balance === 0 && row.month >= this.lastTranche) {
      this.closed = true;
      this.closedMonth = row.month;
    }
    return used;
  }

  result(rows: LoanRow[]): LoanResult {
    let totalInterest = 0, preEmiInterest = 0, capitalised = 0, totalPrepaid = 0, planPrepaid = 0, totalGst = 0, totalPayment = 0, disbursed = 0;
    for (const x of rows) {
      totalInterest += x.interest;
      if (x.phase === "pre") preEmiInterest += x.interest - x.capitalised;
      capitalised += x.capitalised;
      totalPrepaid += x.prepayment;
      planPrepaid += x.planExtra;
      totalGst += x.gst;
      totalPayment += x.emi + x.prepayment + x.gst;
    }
    for (const d of this.disbursements) disbursed += d.amount;
    return {
      emi: this.firstEmi,
      fullEmi: this.fullEmi ?? this.firstEmi,
      fullEmiMonth: this.fullEmiMonth ?? this.start,
      finalEmi: this.repayment === "emi" ? this.emi : this.firstEmi,
      rows,
      totalInterest,
      preEmiInterest,
      capitalised,
      totalPrepaid,
      planPrepaid,
      totalGst,
      disbursed,
      totalPayment,
      effectiveRate: this.baseRate,
      rateRaisedEmi: this.rateRaisedEmi,
      disbursements: this.disbursements,
    };
  }
}

/** One loan's full schedule. The balance always ends at exactly zero. */
export function simulateLoan(t: LoanTerms): LoanResult {
  const run = new LoanRun(t);
  const rows: LoanRow[] = [];
  for (let k = 0; k < MAX_MONTHS && !run.closed; k++) {
    const row = run.step(addMonths(run.firstMonth, k));
    if (row) rows.push(row);
  }
  return run.result(rows);
}

export interface PayoffPlan {
  /** Extra paid each month towards the loans, beyond their own EMIs and prepayments. */
  extra: number;
  /** "avalanche": the highest rate first, which saves the most interest. "snowball": the
   *  smallest balance first, which closes loans (and frees their EMIs) soonest. */
  strategy: "avalanche" | "snowball";
  /** When a loan closes, add its EMI to the extra. */
  rollover: boolean;
  /** "YYYY-MM" the extra starts from; unset: at once. */
  from?: string;
}

/**
 * Several loans run month by month together. With a plan, each month's extra (and, with
 * rollover, the EMIs of loans already closed) goes to the loan the strategy picks, then to
 * the next once that one is paid off. Each loan keeps its own prepayments too.
 */
export function simulatePortfolio(terms: LoanTerms[], plan?: PayoffPlan): LoanResult[] {
  const runs = terms.map((t) => new LoanRun(t));
  const rows: LoanRow[][] = runs.map(() => []);
  if (!runs.length) return [];
  const first = runs.map((r) => r.firstMonth).sort()[0];
  const from = plan?.from ?? first;
  for (let k = 0; k < MAX_MONTHS && runs.some((r) => !r.closed); k++) {
    const month = addMonths(first, k);
    runs.forEach((run, i) => {
      const row = run.step(month);
      if (row) rows[i].push(row);
    });
    // Nothing changes before the plan starts: the past stays as it was paid.
    if (!plan || month < from) continue;
    let pool = Math.max(0, Number.isFinite(plan.extra) ? plan.extra : 0);
    // Only an EMI the plan frees: a loan that closed before it started was already out of
    // the budget, so its EMI is not new money.
    if (plan.rollover) for (const run of runs) if (run.closed && run.closedMonth! >= from && run.closedMonth! < month) pool += run.freedEmi;
    if (pool <= EPS) continue;
    const open = runs.filter((r) => !r.closed && r.row?.phase === "emi");
    open.sort(plan.strategy === "avalanche" ? (a, b) => b.planRate - a.planRate || a.balance - b.balance : (a, b) => a.balance - b.balance || b.planRate - a.planRate);
    for (const run of open) {
      if (pool <= EPS) break;
      pool -= run.prepay(pool);
    }
  }
  return runs.map((run, i) => run.result(rows[i]));
}

/**
 * The rate at which what was received equals what was paid, month by month: an internal
 * rate of return, given as monthly rate × 12 so it compares directly with a quoted rate.
 * Fees taken off the disbursement and GST on interest push it above the quoted rate.
 * Null when nothing was paid or received.
 */
export function allInRate(inflows: Tranche[], rows: LoanRow[]): number | null {
  const flows = new Map<string, number>();
  for (const x of inflows) flows.set(x.month, (flows.get(x.month) ?? 0) + x.amount);
  for (const x of rows) flows.set(x.month, (flows.get(x.month) ?? 0) - (x.emi + x.prepayment + x.gst));
  const months = [...flows.keys()].sort();
  if (months.length < 2) return null;
  const cf = months.map((m) => [monthsBetween(months[0], m), flows.get(m)!] as const);
  const npv = (i: number) => cf.reduce((s, [k, v]) => s + v / Math.pow(1 + i, k), 0);
  if (npv(0) >= -0.01) return 0; // paid back no more than was received
  let lo = 0;
  let hi = 0.05;
  while (npv(hi) < 0 && hi < 10) hi *= 2;
  for (let i = 0; i < 200; i++) {
    const mid = (lo + hi) / 2;
    if (npv(mid) < 0) lo = mid;
    else hi = mid;
  }
  return ((lo + hi) / 2) * 1200;
}

/** The financial year (April to March) a month falls in, by its starting calendar year. */
export const fyStart = (ym: string) => {
  const [y, m] = ym.split("-").map(Number);
  return m >= 4 ? y : y - 1;
};
export const fyLabel = (start: number) => `FY ${start}-${String((start + 1) % 100).padStart(2, "0")}`;

export interface LoanYear {
  /** "2026" (calendar) or "FY 2026-27" (April to March). */
  label: string;
  /** Instalments paid: EMIs and pre-EMI interest. */
  paid: number;
  principal: number;
  interest: number;
  capitalised: number;
  prepayment: number;
  gst: number;
  disbursed: number;
  /** Owed at the end of the year. */
  balance: number;
  rows: LoanRow[];
}

/** Groups the schedule by calendar year, or by Indian financial year (April to March) --
 *  the one tax deductions are claimed in. */
export function groupByYear(rows: LoanRow[], basis: "calendar" | "financial"): LoanYear[] {
  const out: LoanYear[] = [];
  for (const row of rows) {
    const label = basis === "calendar" ? row.month.slice(0, 4) : fyLabel(fyStart(row.month));
    let g = out[out.length - 1];
    if (!g || g.label !== label) {
      g = { label, paid: 0, principal: 0, interest: 0, capitalised: 0, prepayment: 0, gst: 0, disbursed: 0, balance: 0, rows: [] };
      out.push(g);
    }
    g.paid += row.emi;
    g.principal += row.principal;
    g.interest += row.interest;
    g.capitalised += row.capitalised;
    g.prepayment += row.prepayment;
    g.gst += row.gst;
    g.disbursed += row.disbursed;
    g.balance = row.balance;
    g.rows.push(row);
  }
  return out;
}

export interface TaxYear {
  /** Interest deductible this FY: section 24(b) for a home loan, 80E for an education loan. */
  interest: number;
  /** Principal deductible under 80C (home loans only). */
  principal: number;
}

/** Section 24(b) cap on a self-occupied home's interest, and the 80C cap, per FY. */
export const HOME_INTEREST_CAP = 200_000;
export const SECTION_80C_CAP = 150_000;

/**
 * The deductions this loan's payments allow per financial year, under the old tax regime
 * (the new regime allows none for these loans), keyed by FY label.
 *
 * Home loan, self-occupied: interest paid, up to Rs 2 lakh a year (24(b)); principal repaid,
 * prepayments included, up to Rs 1.5 lakh under 80C, which is shared with other 80C items.
 * Interest paid before the FY of the first full EMI (taken as the year of possession) is
 * pre-construction interest: claimed in five equal parts from that year, inside the same cap.
 *
 * Education loan: all interest paid (80E, no cap), for the FY repayment begins and the
 * seven after it.
 */
export function taxDeductions(rows: LoanRow[], kind: "home" | "education", start: string): Map<string, TaxYear> {
  const paid = new Map<number, { interest: number; principal: number }>();
  for (const x of rows) {
    const fy = fyStart(x.month);
    const p = paid.get(fy) ?? { interest: 0, principal: 0 };
    p.interest += x.interest - x.capitalised;
    p.principal += x.principal + x.prepayment;
    paid.set(fy, p);
  }
  const out = new Map<string, TaxYear>();
  const years = [...paid.keys()].sort((a, b) => a - b);
  if (kind === "home") {
    const possession = fyStart(start);
    let preConstruction = 0;
    for (const fy of years) if (fy < possession) preConstruction += paid.get(fy)!.interest;
    for (const fy of years) {
      const p = paid.get(fy)!;
      if (fy < possession) out.set(fyLabel(fy), { interest: 0, principal: 0 });
      else {
        const share = fy - possession < 5 ? preConstruction / 5 : 0;
        out.set(fyLabel(fy), { interest: Math.min(HOME_INTEREST_CAP, p.interest + share), principal: Math.min(SECTION_80C_CAP, p.principal) });
      }
    }
  } else {
    const first = years.find((fy) => paid.get(fy)!.interest > 0);
    for (const fy of years) out.set(fyLabel(fy), { interest: first !== undefined && fy >= first && fy < first + 8 ? paid.get(fy)!.interest : 0, principal: 0 });
  }
  return out;
}

/** "4 yr 3 mo" */
export function durationLabel(months: number): string {
  const y = Math.floor(months / 12);
  const m = months % 12;
  return [y ? `${y} yr` : "", m ? `${m} mo` : ""].filter(Boolean).join(" ") || "0 mo";
}

// ---- The single-loan interface the original EMI calculator used, kept for its tests ----

export type EmiRow = LoanRow;

export interface EmiResult {
  emi: number;
  finalEmi: number;
  totalInterest: number;
  totalPrepaid: number;
  totalPayment: number;
  rows: LoanRow[];
}

/** A plain loan's schedule, with or without prepayments. */
export function emiSchedule(principal: number, annualRatePct: number, months: number, startMonth: string, prepay: Prepayments = {}): EmiResult {
  if (principal <= 0 || months <= 0) return { emi: 0, finalEmi: 0, totalInterest: 0, totalPrepaid: 0, totalPayment: 0, rows: [] };
  const r = simulateLoan({ amount: principal, rate: annualRatePct, months, start: startMonth, prepay });
  return { emi: r.emi, finalEmi: r.finalEmi, totalInterest: r.totalInterest, totalPrepaid: r.totalPrepaid, totalPayment: principal + r.totalInterest, rows: r.rows };
}
