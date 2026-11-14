/** The Quant page's tabs and the wording of its verdict. The page was ten tabs until Nov
 *  2026; old tab ids in links and bookmarks open the tab their content moved to. */

import type { CrisisReplay, PeerStanding } from "@/lib/api/quant";

export const QUANT_TABS = ["summary", "risk", "benchmark", "costs"] as const;
export type QuantTab = (typeof QUANT_TABS)[number];

export const QUANT_TAB_LABELS: Record<QuantTab, string> = {
  summary: "Summary",
  risk: "Risk",
  benchmark: "Versus benchmark",
  costs: "Costs",
};

const LEGACY_TABS: Record<string, QuantTab> = {
  intel: "summary",
  drawdown: "risk",
  tail: "risk",
  rolling: "risk",
  stress: "risk",
  montecarlo: "risk", // removed; Risk is the nearest thing to "what could happen"
  capm: "benchmark",
  factors: "benchmark",
  fees: "costs",
};

export function resolveQuantTab(tab: string | null | undefined): QuantTab {
  if (tab && (QUANT_TABS as readonly string[]).includes(tab)) return tab as QuantTab;
  return (tab && LEGACY_TABS[tab]) || "summary";
}

const pct = (v: number, d = 2) => `${v.toFixed(d)}%`;

/** The verdict in one line and one sentence: where the fund stands among its peers, in the
 *  Overview's own words and from the same ranking. Never a recommendation. */
export function peerVerdict(standing: PeerStanding | null | undefined, isIdcw: boolean): { headline: string; detail: string } {
  if (isIdcw) {
    return {
      headline: "Not ranked: IDCW plan",
      detail: "An IDCW plan's NAV falls by every payout, so its returns cannot be compared with other funds'. Its Growth plan is the one that is ranked.",
    };
  }
  if (!standing) {
    return { headline: "Not ranked for this window", detail: "The fund has no NAV on both ends of this window, so it has no place among its peers." };
  }
  const group = standing.peer_group ?? "its category";
  const { return_vs_peers_pp: gap, vol_vs_peers_pct: vol, period_return_pct: ret, peer_median_return_pct: med, peer_count: n } = standing;
  if (!standing.quadrant || gap == null || vol == null || ret == null || med == null) {
    return {
      headline: "Too few peers to rank",
      detail: `${n ?? "Fewer than five"} ${n === 1 ? "fund" : "funds"} in ${group} over this window: not enough for a median to compare against.`,
    };
  }
  const returnPart = `Returned ${pct(ret)} against ${pct(med)} for the median of ${n} ${group} peers (${Math.abs(gap).toFixed(2)} pp ${gap >= 0 ? "ahead" : "behind"})`;
  const volPart = Math.abs(vol) < 0.5 ? "with about the same volatility as theirs" : `with ${Math.abs(vol).toFixed(0)}% ${vol < 0 ? "less" : "more"} volatility than theirs`;
  const rank = standing.peer_percentile != null ? ` It did better than ${standing.peer_percentile.toFixed(0)}% of them.` : "";
  return { headline: standing.quadrant, detail: `${returnPart}, ${volPart}.${rank}` };
}

/** The crisis replays as a list, whichever shape the API sent, leaving out crises the fund
 *  was not around for. */
export function crisisRows(scenarios: CrisisReplay[] | Record<string, CrisisReplay> | null | undefined): CrisisReplay[] {
  const list = Array.isArray(scenarios) ? scenarios : Object.values(scenarios ?? {});
  return list.filter((s) => s.available !== false && s.max_drawdown_pct != null);
}
