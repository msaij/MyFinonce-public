/**
 * Pure helpers for the Overview page (Market Pulse and Alpha Leaders), kept out of the
 * component so the rules they encode are unit-tested.
 */

/** A URL parameter, kept only if it is one of `allowed`: `?horizon=constructor` used to look
 *  up Object.prototype.constructor (a function) and blank the chart, and `?subTab=foo` left
 *  an empty panel. Matched against the list, never by property lookup. */
export function pickOption<T extends string>(value: string | null | undefined, allowed: readonly T[], fallback: T): T {
  return value != null && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}

/** The volatility lookbacks the backend accepts (routers/leaders.py's VolLookback). */
export const VOL_LOOKBACKS = ["1Y", "6M", "3Y", "Full Window"] as const;
export type VolLookback = (typeof VOL_LOOKBACKS)[number];

/** Labels the backend puts on rows, which the page counts its tiles by -- exact strings, so
 *  they are pinned here and in backend/tests/test_leaders_service.py. A reworded label on
 *  one side left every tile reading 0 with every test still green. */
export const QUADRANT_LABELS = {
  aheadCalmer: "Ahead of peers, calmer",
  aheadBumpier: "Ahead of peers, bumpier",
  behindCalmer: "Behind peers, calmer",
  behindBumpier: "Behind peers, bumpier",
} as const;

/** services/leaders.diagnose_laggard's labels. */
export const LAGGARD_LABELS = {
  bottomDecile: "Bottom 10% of its peers",
  bottomQuarter: "Bottom quarter of its peers",
  withCategory: "Falling with its category",
  slightlyBehind: "Slightly behind its peers",
  notALaggard: "Not a laggard",
} as const;

/** db.queries' ROTATION_* labels. */
export const ROTATION_LABELS = {
  leading: "Leading",
  weakening: "Weakening",
  lagging: "Lagging",
  improving: "Improving",
} as const;

/** A gap between two returns is a difference in percentage points, not a percentage:
 *  "+2.40 pp", "−0.35 pp". Unicode minus so the sign never reads as a hyphen. */
export function formatPp(value: number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "-";
  const mag = Math.abs(value).toFixed(decimals);
  if (Number(mag) === 0) return `${(0).toFixed(decimals)} pp`;
  return `${value > 0 ? "+" : "−"}${mag} pp`;
}

/** AMFI reports assets in Rs crore. A lakh crore is 1,00,000 crore, the unit the industry
 *  itself quotes its size in: "₹89.37 lakh cr", "₹1,741 cr". */
export function formatCrore(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "-";
  if (Math.abs(value) >= 100_000) return `₹${(value / 100_000).toFixed(2)} lakh cr`;
  return `₹${Math.round(value).toLocaleString("en-IN")} cr`;
}

/** "Liquid Fund (Cash & Liquid)" only where the category alone is ambiguous: "Index Funds"
 *  holds equity, debt, gold and overseas trackers, which rank as separate peer groups.
 *  `group` is the finer group the backend ranked the fund in (classification.peer_group):
 *  "Tracks Nifty 50", "Thematic: Healthcare & Pharma". It names its own peers, so it is shown
 *  as it is wherever it differs from the category. */
export function peerGroupLabel(
  category: string | null | undefined,
  assetClass: string | null | undefined,
  ambiguous: Set<string>,
  group?: string | null,
): string {
  const cat = category || "Uncategorised";
  if (group && group !== cat) return group;
  return ambiguous.has(cat) && assetClass ? `${cat} (${assetClass})` : cat;
}

/** The Overview's tabs, in order, and the Funds tab's sub-tabs. */
export const OVERVIEW_TABS = ["market", "categories", "leaders", "funds", "compare"] as const;
export type OverviewTab = (typeof OVERVIEW_TABS)[number];
export const FUNDS_SUB_TABS = ["alpha", "laggard", "quadrant", "abs", "houses"] as const;
export type FundsSubTab = (typeof FUNDS_SUB_TABS)[number];
/** Compare & Simulate's two views. It was the /compare page, whose `tab=backtest` is this
 *  tab's `subTab=backtest` now. */
export const COMPARE_SUB_TABS = ["compare", "backtest"] as const;
export type CompareSubTab = (typeof COMPARE_SUB_TABS)[number];

export function resolveCompareSubTab(subTab: string | null | undefined): CompareSubTab {
  return pickOption(subTab, COMPARE_SUB_TABS, "compare");
}

/** Tab ids from before the Overview was regrouped into Market, Categories and Funds (Nov
 *  2026), so old links and bookmarks still open the same panels. The quadrant was its own
 *  tab; it is a sub-tab of Funds now. */
const LEGACY_TABS: Record<string, { tab: OverviewTab; subTab?: FundsSubTab }> = {
  pulse: { tab: "market" },
  rotation: { tab: "categories" },
  quadrant: { tab: "leaders", subTab: "quadrant" },
};

/** The tab and Funds sub-tab a URL asks for. An old tab id wins over a stale `subTab`: the
 *  old page wrote `subTab` whichever tab was open, so "?tab=quadrant&subTab=laggard" meant
 *  the quadrant. Anything unknown falls back to Market / Beat their peers. */
export function resolveOverviewTab(tab: string | null | undefined, subTab: string | null | undefined): { tab: OverviewTab; subTab: FundsSubTab } {
  const legacy = tab ? LEGACY_TABS[tab] : undefined;
  return {
    tab: legacy?.tab ?? pickOption(tab, OVERVIEW_TABS, "market"),
    subTab: legacy?.subTab ?? pickOption(subTab, FUNDS_SUB_TABS, "alpha"),
  };
}

/** Share of funds whose NAV rose, or null when nothing was ranked: 0 of 0 is not 0% breadth. */
export function breadthPct(b: { funds: number; advancers: number } | null | undefined): number | null {
  return b && b.funds > 0 ? (b.advancers / b.funds) * 100 : null;
}

/** "Hybrid 64% · Debt 97% · Cash & Liquid 100%": the share of funds up in each class but
 *  `skip` (the class a tile already shows), in the order given. */
export function classBreadthSummary(
  rows: { asset_class: string | null; funds: number; advancers: number }[] | null | undefined,
  skip?: string,
): string {
  return (rows ?? [])
    .filter((r) => r.asset_class && r.asset_class !== skip && r.funds > 0)
    .map((r) => `${r.asset_class} ${Math.round(breadthPct(r) ?? 0)}%`)
    .join(" · ");
}

/** Categories that appear under more than one asset class. */
export function ambiguousCategories(rows: { peer_category?: string | null; asset_class?: string | null }[]): Set<string> {
  const classes = new Map<string, Set<string>>();
  for (const r of rows) {
    if (!r.peer_category || !r.asset_class) continue;
    if (!classes.has(r.peer_category)) classes.set(r.peer_category, new Set());
    classes.get(r.peer_category)!.add(r.asset_class);
  }
  return new Set([...classes].filter(([, s]) => s.size > 1).map(([c]) => c));
}

/** A scheme name with its plan taken out, so a fund's Direct and Regular plans share one key:
 *  "Alpha Fund - Direct Plan - Growth" and "Alpha Fund - Regular Plan - Growth" both give
 *  "alpha fund - growth". Only a plan phrase, or a hyphen-separated segment that is nothing
 *  but "Direct"/"Regular", is removed: "Regular Savings Fund" keeps its name. Mirrors
 *  fund_name_key in backend/app/db/queries.py. */
export function fundNameKey(name: string | null | undefined): string {
  const text = (name ?? "").replace(/\b(direct|regular)\s+plan\b/gi, "").toLowerCase();
  return text
    .split(/\s+-\s+|\s+-$|^-\s+/)
    .map((p) => p.trim().replace(/\s+/g, " "))
    .filter((p) => p && !/^(direct|regular)$/.test(p))
    .join(" - ");
}

/**
 * One row per fund: a fund's Direct and Regular plans are the same portfolio, and listing
 * both let one fund take two of the "top 10" slots. Keeps the Direct plan (the lower-cost
 * version), else the first seen. Rows are matched on the scheme name without its plan
 * (fundNameKey) + option.
 */
export function onePerFund<T extends { scheme_name?: string | null; option_type?: string | null; plan_type?: string | null }>(rows: T[]): T[] {
  const kept = new Map<string, T>();
  const order: string[] = [];
  for (const r of rows) {
    const key = `${fundNameKey(r.scheme_name)}||${(r.option_type ?? "").toLowerCase()}`;
    const have = kept.get(key);
    if (!have) {
      kept.set(key, r);
      order.push(key);
    } else if (have.plan_type !== "Direct" && r.plan_type === "Direct") {
      kept.set(key, r);
    }
  }
  return order.map((k) => kept.get(k)!);
}

/** Calendar days covered by the window, from the NAV dates actually used. */
export function windowDays(first: string | null | undefined, last: string | null | undefined): number | null {
  if (!first || !last) return null;
  const a = Date.parse(`${first.slice(0, 10)}T00:00:00Z`);
  const b = Date.parse(`${last.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(a) || Number.isNaN(b)) return null;
  return Math.round((b - a) / 86_400_000);
}

/**
 * An axis range spanning the 1st to 99th percentile (padded), so one fund 25 points ahead of
 * its peers does not squash four thousand others into a line. Also says how many points fall
 * outside it, so the chart can say so -- a double-click in Plotly still shows everything.
 */
export function robustRange(values: number[], pad = 0.12): { range: [number, number]; outside: number } | null {
  const v = values.filter((x) => Number.isFinite(x)).sort((a, b) => a - b);
  if (v.length === 0) return null;
  const at = (q: number) => v[Math.min(v.length - 1, Math.max(0, Math.round(q * (v.length - 1))))];
  let lo = Math.min(at(0.01), 0);
  let hi = Math.max(at(0.99), 0);
  if (hi === lo) {
    lo -= 1;
    hi += 1;
  }
  const span = hi - lo;
  const range: [number, number] = [lo - span * pad, hi + span * pad];
  return { range, outside: v.filter((x) => x < range[0] || x > range[1]).length };
}

/** "29 Jun" for a week starting then, "Jul 2026" for a month, "Q3 2026" for a quarter, "2026" for a year. */
export function periodLabel(iso: string, unit: "week" | "month" | "quarter" | "year" | null | undefined): string {
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return iso;
  if (unit === "year") return String(d.getUTCFullYear());
  if (unit === "quarter") return `Q${Math.floor(d.getUTCMonth() / 3) + 1} ${d.getUTCFullYear()}`;
  return unit === "month"
    ? d.toLocaleDateString("en-GB", { month: "short", year: "numeric", timeZone: "UTC" })
    : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
}

/** Fixed colour per asset class across every chart on the page, so "Debt" is never green
 *  in one chart and orange in the next. Hex because Plotly does not resolve CSS variables. */
export const ASSET_CLASS_COLORS: Record<string, string> = {
  Equity: "#2a78d6",
  "International Equity": "#7c3aed",
  Hybrid: "#d97706",
  Debt: "#0f766e",
  "Cash & Liquid": "#64748b",
  "Gold & Commodities": "#b45309",
  Other: "#94a3b8",
};
