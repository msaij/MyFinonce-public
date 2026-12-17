import { addMonths, flatToReducing, monthsBetween, presentValue, yearsToMonths, YM, type LoanTerms, type Prepayments, type Tranche } from "@/lib/calculators/loans";
import { monthLabel } from "./ui";

/**
 * The Loans calculator's data: what each kind of loan starts with, one loan's inputs as the
 * form holds them, what the page saves in this browser, and how inputs become the terms the
 * schedule engine (lib/calculators/loans.ts) runs.
 */

export type LoanKind = "home" | "lap" | "car" | "bike" | "education" | "personal" | "gold" | "card" | "other";

export interface KindDef {
  label: string;
  icon: string;
  rate: number;
  months: number;
  /** Typical processing fee, filled in when "Fees and charges" is turned on. */
  feePct: number;
  feeFlat: number;
  /** What is worth knowing about this kind of loan, shown under the kind picker. */
  hint: string;
}

/** Typical rates as of late 2026; every one is just a starting point to overwrite. */
export const KINDS: Record<LoanKind, KindDef> = {
  home: {
    label: "Home loan",
    icon: "🏠",
    rate: 8.5,
    months: 240,
    feePct: 0.5,
    feeFlat: 0,
    hint: "Under construction? Turn on 'Disbursed in stages'. Pick the financial-year view of the schedule to see the old-regime tax deductions.",
  },
  lap: { label: "Loan against property", icon: "🏢", rate: 9.75, months: 180, feePct: 1, feeFlat: 0, hint: "Usually floating: add the expected rate resets under 'Rate changes'." },
  car: {
    label: "Car loan",
    icon: "🚗",
    rate: 9.25,
    months: 60,
    feePct: 0.5,
    feeFlat: 0,
    hint: "Dealer and NBFC offers are often quoted as a flat rate. Pick 'Flat' to see what it costs on a reducing balance.",
  },
  bike: { label: "Two-wheeler loan", icon: "🛵", rate: 11, months: 36, feePct: 2, feeFlat: 0, hint: "Often quoted as a flat rate. Pick 'Flat' to see what it costs on a reducing balance." },
  education: {
    label: "Education loan",
    icon: "🎓",
    rate: 10,
    months: 120,
    feePct: 0,
    feeFlat: 0,
    hint: "Paid out per year of the course, with EMIs from 6-12 months after it ends. Interest paid is deductible under 80E for 8 years (old regime).",
  },
  personal: {
    label: "Personal loan",
    icon: "👤",
    rate: 12,
    months: 48,
    feePct: 2,
    feeFlat: 0,
    hint: "Check the processing fee and any insurance bundled into the loan: both raise the real rate. Prepayment may carry a fee.",
  },
  gold: { label: "Gold loan", icon: "🪙", rate: 9.5, months: 12, feePct: 0.5, feeFlat: 0, hint: "Often interest-only, with the principal paid at the end." },
  card: {
    label: "Card / consumer EMI",
    icon: "💳",
    rate: 15,
    months: 12,
    feePct: 0,
    feeFlat: 199,
    hint: "GST of 18% is charged on the interest in each EMI. A 'no-cost' EMI gives the interest back as a discount, but the GST and the fee stay.",
  },
  other: { label: "Other loan", icon: "📄", rate: 10, months: 60, feePct: 1, feeFlat: 0, hint: "" },
};
export const KIND_ORDER: LoanKind[] = ["home", "car", "bike", "education", "personal", "gold", "lap", "card", "other"];

/** One loan per categorical colour (validated for colour-vision deficiency, see the
 *  dataviz palette). Colour follows the loan, so deleting one never repaints the others. */
export const LOAN_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"];
export const MAX_LOANS = LOAN_COLORS.length;

export interface MonthAmount {
  id: number;
  month: string;
  amount: number;
}
export interface MonthRate {
  id: number;
  month: string;
  rate: number;
}

export interface LoanInput {
  id: string;
  name: string;
  kind: LoanKind;
  /** Index into LOAN_COLORS. */
  color: number;
  amount: number;
  rate: number;
  tenure: number;
  unit: "years" | "months";
  /** First EMI month. */
  start: string;
  method: "reducing" | "flat";
  repayment: "emi" | "interest-only";

  stagedOn: boolean;
  tranches: MonthAmount[];
  beforeEmi: "pay-interest" | "capitalise";

  ratesOn: boolean;
  rateChanges: MonthRate[];
  onRateChange: "tenure" | "emi";

  prepayOn: boolean;
  /** "" = from the first EMI. Kept separate so moving the first EMI month carries it along. */
  prepayFrom: string;
  monthly: number;
  yearly: number;
  yearlyMonth: number;
  stepUp: number;
  oneTime: MonthAmount[];
  effect: "tenure" | "emi";

  feesOn: boolean;
  feePct: number;
  feeFlat: number;
  feeGst: boolean;
  /** Insurance, legal, stamp duty and the like, paid upfront. */
  otherCharges: number;
  gstOnInterest: boolean;
  /** Card EMIs only: the interest comes back as an upfront discount. */
  noCost: boolean;
}

export interface PlanInput {
  on: boolean;
  extra: number;
  strategy: "avalanche" | "snowball";
  rollover: boolean;
}

export interface Saved {
  loans: LoanInput[];
  /** A loan's id, or "all". */
  selected: string;
  basis: "calendar" | "financial";
  view: "balance" | "yearly";
  portfolioView: "owed" | "outgo";
  income: number;
  plan: PlanInput;
}

export const STORE_KEY = "mf.calculator.loans.v2";
/** The single-loan EMI calculator's key: read once, to carry its loan over. */
export const LEGACY_KEY = "mf.calculator.emi.v1";

export const thisMonth = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }).slice(0, 7);

let nextItem = 1;
export const itemId = () => nextItem++;

export function newLoan(kind: LoanKind, existing: LoanInput[]): LoanInput {
  const k = KINDS[kind];
  const used = new Set(existing.map((l) => l.color));
  const color = Math.max(0, LOAN_COLORS.findIndex((_, i) => !used.has(i)));
  const same = existing.filter((l) => l.kind === kind).length;
  const now = thisMonth();
  const loan: LoanInput = {
    id: `l${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
    name: same ? `${k.label} ${same + 1}` : k.label,
    kind,
    color,
    amount: kind === "home" ? 2_500_000 : kind === "lap" ? 3_000_000 : kind === "car" ? 800_000 : kind === "bike" ? 120_000 : kind === "education" ? 1_000_000 : kind === "gold" ? 200_000 : kind === "card" ? 60_000 : 500_000,
    rate: k.rate,
    tenure: k.months % 12 === 0 ? k.months / 12 : k.months,
    unit: k.months % 12 === 0 ? "years" : "months",
    start: now,
    method: "reducing",
    repayment: kind === "gold" ? "interest-only" : "emi",
    stagedOn: false,
    tranches: [],
    beforeEmi: "pay-interest",
    ratesOn: false,
    rateChanges: [],
    onRateChange: "tenure",
    prepayOn: false,
    prepayFrom: "",
    monthly: 0,
    yearly: 0,
    yearlyMonth: 3,
    stepUp: 0,
    oneTime: [],
    effect: "tenure",
    feesOn: kind === "card",
    feePct: k.feePct,
    feeFlat: k.feeFlat,
    feeGst: true,
    otherCharges: 0,
    gstOnInterest: kind === "card",
    noCost: false,
  };
  if (kind === "education") {
    // A two-year course paid per year, EMIs six months after it ends; interest accrues meanwhile.
    loan.stagedOn = true;
    loan.beforeEmi = "capitalise";
    loan.tranches = [
      { id: itemId(), month: now, amount: 500_000 },
      { id: itemId(), month: addMonths(now, 12), amount: 500_000 },
    ];
    loan.start = addMonths(now, 30);
  }
  return loan;
}

export function defaultSaved(): Saved {
  return {
    loans: [newLoan("home", [])],
    selected: "",
    basis: "calendar",
    view: "balance",
    portfolioView: "owed",
    income: NaN,
    plan: { on: false, extra: 10_000, strategy: "avalanche", rollover: true },
  };
}

// ---- Reading saved data: each field checked, anything malformed falls back to its default ----

type Raw = Record<string, unknown>;
const isObj = (v: unknown): v is Raw => !!v && typeof v === "object" && !Array.isArray(v);
const num = (s: Raw, k: string, d: number) => (typeof s[k] === "number" && Number.isFinite(s[k]) ? (s[k] as number) : d);
const bool = (s: Raw, k: string, d: boolean) => (typeof s[k] === "boolean" ? (s[k] as boolean) : d);
const pick = <T extends string>(s: Raw, k: string, allowed: readonly T[], d: T): T => (allowed.includes(s[k] as T) ? (s[k] as T) : d);
const ym = (s: Raw, k: string, d: string) => (typeof s[k] === "string" && YM.test(s[k] as string) ? (s[k] as string) : d);
const monthAmounts = (v: unknown): MonthAmount[] =>
  Array.isArray(v)
    ? v.flatMap((p) => (isObj(p) && typeof p.month === "string" && YM.test(p.month) && typeof p.amount === "number" && Number.isFinite(p.amount) ? [{ id: itemId(), month: p.month, amount: p.amount }] : []))
    : [];
const monthRates = (v: unknown): MonthRate[] =>
  Array.isArray(v)
    ? v.flatMap((p) => (isObj(p) && typeof p.month === "string" && YM.test(p.month) && typeof p.rate === "number" && Number.isFinite(p.rate) ? [{ id: itemId(), month: p.month, rate: p.rate }] : []))
    : [];

/** The fields the old single-loan EMI calculator and a Loans loan share. */
function readCore(s: Raw, d: LoanInput): LoanInput {
  const yearlyMonth = num(s, "yearlyMonth", d.yearlyMonth);
  return {
    ...d,
    amount: num(s, "amount", d.amount),
    rate: num(s, "rate", d.rate),
    tenure: num(s, "tenure", d.tenure),
    unit: pick(s, "unit", ["years", "months"] as const, d.unit),
    start: ym(s, "start", d.start),
    prepayOn: bool(s, "prepayOn", d.prepayOn),
    prepayFrom: typeof s.prepayFrom === "string" && (s.prepayFrom === "" || YM.test(s.prepayFrom)) ? s.prepayFrom : d.prepayFrom,
    monthly: num(s, "monthly", d.monthly),
    yearly: num(s, "yearly", d.yearly),
    // A whole month only: 3.5 would never match a month, and the yearly extra would never be paid.
    yearlyMonth: Number.isInteger(yearlyMonth) && yearlyMonth >= 1 && yearlyMonth <= 12 ? yearlyMonth : d.yearlyMonth,
    stepUp: num(s, "stepUp", d.stepUp),
    oneTime: Array.isArray(s.oneTime) ? monthAmounts(s.oneTime) : d.oneTime,
    effect: pick(s, "effect", ["tenure", "emi"] as const, d.effect),
  };
}

function readLoan(s: Raw, others: LoanInput[]): LoanInput {
  const kind = pick(s, "kind", KIND_ORDER, "other");
  const d = newLoan(kind, others);
  const core = readCore(s, d);
  const color = num(s, "color", d.color);
  return {
    ...core,
    id: typeof s.id === "string" && s.id && !others.some((o) => o.id === s.id) ? s.id : d.id,
    name: typeof s.name === "string" ? s.name.slice(0, 60) : d.name,
    color: Number.isInteger(color) && color >= 0 && color < LOAN_COLORS.length && !others.some((o) => o.color === color) ? color : d.color,
    method: pick(s, "method", ["reducing", "flat"] as const, d.method),
    repayment: pick(s, "repayment", ["emi", "interest-only"] as const, d.repayment),
    stagedOn: bool(s, "stagedOn", d.stagedOn),
    tranches: Array.isArray(s.tranches) ? monthAmounts(s.tranches) : d.tranches,
    beforeEmi: pick(s, "beforeEmi", ["pay-interest", "capitalise"] as const, d.beforeEmi),
    ratesOn: bool(s, "ratesOn", d.ratesOn),
    rateChanges: monthRates(s.rateChanges),
    onRateChange: pick(s, "onRateChange", ["tenure", "emi"] as const, d.onRateChange),
    feesOn: bool(s, "feesOn", d.feesOn),
    feePct: num(s, "feePct", d.feePct),
    feeFlat: num(s, "feeFlat", d.feeFlat),
    feeGst: bool(s, "feeGst", d.feeGst),
    otherCharges: num(s, "otherCharges", d.otherCharges),
    gstOnInterest: bool(s, "gstOnInterest", d.gstOnInterest),
    noCost: bool(s, "noCost", d.noCost),
  };
}

function parse(key: string): Raw | null {
  try {
    const v = JSON.parse(localStorage.getItem(key) ?? "null");
    return isObj(v) ? v : null;
  } catch {
    return null; // unreadable, or storage blocked
  }
}

/** The saved calculator, or, the first time, the old EMI calculator's loan carried over;
 *  null when there is neither. */
export function loadSaved(): Saved | null {
  const d = defaultSaved();
  const s = parse(STORE_KEY);
  if (s) {
    const loans: LoanInput[] = [];
    for (const raw of Array.isArray(s.loans) ? s.loans : []) if (isObj(raw) && loans.length < MAX_LOANS) loans.push(readLoan(raw, loans));
    const plan = isObj(s.plan) ? s.plan : {};
    return {
      loans: loans.length ? loans : d.loans,
      selected: typeof s.selected === "string" ? s.selected : "",
      basis: pick(s, "basis", ["calendar", "financial"] as const, d.basis),
      view: pick(s, "view", ["balance", "yearly"] as const, d.view),
      portfolioView: pick(s, "portfolioView", ["owed", "outgo"] as const, d.portfolioView),
      income: num(s, "income", NaN),
      plan: {
        on: bool(plan, "on", d.plan.on),
        extra: num(plan, "extra", d.plan.extra),
        strategy: pick(plan, "strategy", ["avalanche", "snowball"] as const, d.plan.strategy),
        rollover: bool(plan, "rollover", d.plan.rollover),
      },
    };
  }
  const legacy = parse(LEGACY_KEY);
  if (legacy) {
    return { ...d, loans: [readCore(legacy, d.loans[0])], basis: pick(legacy, "basis", ["calendar", "financial"] as const, d.basis), view: pick(legacy, "view", ["balance", "yearly"] as const, d.view) };
  }
  return null;
}

export function save(s: Saved) {
  try {
    // The ids of list items are for React only; they are re-made on load.
    const strip = <T extends { id: number }>(xs: T[]) => xs.map(({ id: _id, ...rest }) => rest);
    const loans = s.loans.map((l) => ({ ...l, tranches: strip(l.tranches), rateChanges: strip(l.rateChanges), oneTime: strip(l.oneTime) }));
    localStorage.setItem(STORE_KEY, JSON.stringify({ ...s, loans }));
  } catch {
    // Private window or storage blocked: the calculator still works, it just won't remember.
  }
}

// ---- Inputs to terms ----

export interface Built {
  /** What is wrong with the inputs, in a sentence; null when they make a loan. */
  problem: string | null;
  terms: LoanTerms | null;
  months: number;
  /** The month recurring prepayments start (the first EMI month at the earliest). */
  prepayStart: string;
  hasPrepay: boolean;
  /** Processing fee with its GST, plus other upfront charges. */
  fees: number;
  /** A no-cost EMI's price, paid back in equal EMIs; the loan itself is smaller by the discount. */
  noCost: boolean;
  discount: number;
  /** The flat rate's reducing equivalent, for a flat-rate loan. */
  reducingRate: number | null;
  /** What was received, month by month, for the all-in rate: disbursements less fees. */
  inflows: Tranche[];
  /** The tranches the schedule uses, and how far they are from the loan amount. */
  trancheTotal: number;
}

const validItems = (xs: MonthAmount[]) => xs.filter((p) => p.amount > 0 && YM.test(p.month)).map(({ month, amount }) => ({ month, amount }));

export function buildLoan(l: LoanInput): Built {
  const months = l.unit === "years" ? yearsToMonths(l.tenure) : Math.round(l.tenure);
  const prepayStart = YM.test(l.prepayFrom) && YM.test(l.start) && l.prepayFrom > l.start ? l.prepayFrom : l.start;
  const tranches = l.stagedOn ? validItems(l.tranches) : [];
  const trancheTotal = tranches.reduce((s, t) => s + t.amount, 0);
  const empty: Built = { problem: null, terms: null, months, prepayStart, hasPrepay: false, fees: 0, noCost: false, discount: 0, reducingRate: null, inflows: [], trancheTotal };

  const problem = !(l.amount > 0)
    ? "Enter a loan amount above zero."
    : l.amount > 1e12 // also keeps Infinity (a 309-digit paste) out of the sums
      ? "Enter a loan amount of at most Rs 1 lakh crore."
      : !(l.rate >= 0) || l.rate > 50
        ? "Enter an interest rate between 0% and 50%."
        : !(months >= 1) || months > 600
          ? "Tenure must be between 1 month and 50 years."
          : !YM.test(l.start)
            ? "Pick the first EMI month."
            : l.stagedOn && !tranches.length
              ? "Add at least one disbursement, or turn off 'Disbursed in stages'."
              : // EMIs are worked out on what has been lent, so something must be lent before the first one.
                l.stagedOn && tranches.every((t) => t.month >= l.start)
                ? "The first disbursement must come before the first EMI month."
                : l.stagedOn && tranches.some((t) => t.month > addMonths(l.start, months - 1))
                  ? `A disbursement comes after the last EMI month (${monthLabel(addMonths(l.start, months - 1))}): move it earlier or lengthen the tenure.`
                  : null;
  if (problem) return { ...empty, problem };

  const flat = l.method === "flat";
  const noCost = l.kind === "card" && l.feesOn && l.noCost && !flat && !l.stagedOn && l.repayment === "emi";
  const principal = noCost ? presentValue(l.amount / months, l.rate, months) : l.amount;

  const prepay: Prepayments | undefined = l.prepayOn
    ? {
        startMonth: prepayStart,
        monthly: Number.isFinite(l.monthly) ? l.monthly : 0,
        yearly: Number.isFinite(l.yearly) ? l.yearly : 0,
        yearlyMonth: l.yearlyMonth,
        stepUpPct: l.effect === "tenure" && l.repayment === "emi" && Number.isFinite(l.stepUp) ? l.stepUp : 0,
        oneTime: validItems(l.oneTime),
        effect: l.effect,
      }
    : undefined;
  const hasPrepay = !!prepay && (!!prepay.monthly || !!prepay.yearly || !!prepay.stepUpPct || (prepay.oneTime?.length ?? 0) > 0);

  const n = (v: number) => (Number.isFinite(v) && v > 0 ? v : 0);
  const processing = l.feesOn ? (l.amount * n(l.feePct)) / 100 + n(l.feeFlat) : 0;
  const feesTotal = l.feesOn ? processing * (l.feeGst ? 1.18 : 1) + n(l.otherCharges) : 0;

  const terms: LoanTerms = {
    amount: principal,
    rate: l.rate,
    months,
    start: l.start,
    method: l.method,
    repayment: l.repayment,
    tranches: l.stagedOn ? tranches : undefined,
    beforeEmi: l.beforeEmi,
    rateChanges: l.ratesOn && !flat ? l.rateChanges.filter((c) => YM.test(c.month) && c.rate >= 0 && c.rate <= 50).map(({ month, rate }) => ({ month, rate })) : undefined,
    onRateChange: l.onRateChange,
    prepay: hasPrepay ? prepay : undefined,
    gstOnInterestPct: l.feesOn && l.gstOnInterest ? 18 : 0,
    planRate: noCost ? 0 : undefined,
  };

  // Received: each disbursement, with the fees taken off the first. A no-cost EMI buys
  // something worth its full price.
  const disb = l.stagedOn ? [...tranches].sort((a, b) => (a.month < b.month ? -1 : 1)) : [{ month: addMonths(l.start, -1), amount: noCost ? l.amount : principal }];
  const inflows = disb.map((d, i) => ({ month: d.month, amount: i === 0 ? d.amount - feesTotal : d.amount }));

  return {
    ...empty,
    terms,
    hasPrepay,
    fees: feesTotal,
    noCost,
    discount: noCost ? l.amount - principal : 0,
    reducingRate: flat ? flatToReducing(l.rate, months) : null,
    inflows,
  };
}

/** Where a loan stands in `month`: what is owed going into it, and what is still to come. */
export function standing(rows: { month: string; phase: "pre" | "emi"; emi: number; interest: number; capitalised: number; prepayment: number; gst: number; balance: number }[], disbursements: Tranche[], month: string) {
  let owed = 0;
  let paid = 0;
  let emisPaid = 0;
  let emisLeft = 0;
  let interestLeft = 0;
  let dueNow = 0;
  let lastBefore: number | null = null;
  for (const r of rows) {
    if (r.month < month) {
      lastBefore = r.balance;
      paid += r.emi + r.prepayment + r.gst;
      if (r.phase === "emi") emisPaid++;
    } else {
      if (r.phase === "emi") emisLeft++;
      interestLeft += r.interest;
      if (r.month === month) dueNow = r.emi + r.gst;
    }
  }
  // A plain loan has no row for its disbursement month, so count disbursements too.
  if (lastBefore !== null) owed = lastBefore;
  else for (const d of disbursements) if (d.month < month) owed += d.amount;
  const started = rows.length > 0 && rows[0].month < month;
  const ended = rows.length > 0 && rows[rows.length - 1].month < month;
  return { owed: ended ? 0 : owed, paid, emisPaid, emisLeft, interestLeft, dueNow, started, ended, monthsIn: started ? monthsBetween(rows[0].month, month) : 0 };
}
