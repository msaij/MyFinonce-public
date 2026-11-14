import { describe, expect, it } from "vitest";

import type { PeerStanding } from "@/lib/api/quant";
import { crisisRows, peerVerdict, resolveQuantTab } from "./quant";

const standing: PeerStanding = {
  peer_group: "Flexi Cap Fund",
  peer_count: 43,
  period_return_pct: 0.8607,
  peer_median_return_pct: 4.5909,
  return_vs_peers_pp: -3.7302,
  vol_vs_peers_pct: -35.14,
  quartile: 3,
  peer_percentile: 26.2,
  quadrant: "Behind peers, calmer",
};

describe("Quant tabs", () => {
  it("opens the four tabs by name and falls back to Summary", () => {
    expect(resolveQuantTab("risk")).toBe("risk");
    expect(resolveQuantTab("costs")).toBe("costs");
    expect(resolveQuantTab(null)).toBe("summary");
    expect(resolveQuantTab("nonsense")).toBe("summary");
  });

  it("sends each of the ten old tabs to where its content went", () => {
    expect(resolveQuantTab("intel")).toBe("summary");
    for (const t of ["drawdown", "tail", "rolling", "stress", "montecarlo"]) expect(resolveQuantTab(t)).toBe("risk");
    for (const t of ["capm", "factors"]) expect(resolveQuantTab(t)).toBe("benchmark");
    expect(resolveQuantTab("fees")).toBe("costs");
  });
});

describe("Peer verdict", () => {
  it("states the Overview's quadrant and the two gaps behind it", () => {
    const v = peerVerdict(standing, false);
    expect(v.headline).toBe("Behind peers, calmer");
    expect(v.detail).toBe(
      "Returned 0.86% against 4.59% for the median of 43 Flexi Cap Fund peers (3.73 pp behind), with 35% less volatility than theirs. It did better than 26% of them.",
    );
  });

  it("says ahead and more volatile when that is the case", () => {
    const v = peerVerdict({ ...standing, return_vs_peers_pp: 2, vol_vs_peers_pct: 12.4, quadrant: "Ahead of peers, bumpier" }, false);
    expect(v.detail).toContain("(2.00 pp ahead), with 12% more volatility than theirs.");
  });

  it("does not rank an IDCW plan, a thin peer group or a fund missing from the window", () => {
    expect(peerVerdict(standing, true).headline).toBe("Not ranked: IDCW plan");
    expect(peerVerdict(null, false).headline).toBe("Not ranked for this window");
    const thin = peerVerdict({ ...standing, peer_count: 3, return_vs_peers_pp: null, vol_vs_peers_pct: null, peer_median_return_pct: null, quadrant: null }, false);
    expect(thin.headline).toBe("Too few peers to rank");
    expect(thin.detail).toContain("3 funds in Flexi Cap Fund");
  });
});

describe("Crisis replays", () => {
  it("lists the crises the fund lived through, from either API shape", () => {
    const covid = { name: "COVID", max_drawdown_pct: -31.2, benchmark_drawdown_pct: -37.6 };
    const missed = { name: "2022", max_drawdown_pct: null, benchmark_drawdown_pct: -15, available: false };
    expect(crisisRows([covid, missed])).toEqual([covid]);
    expect(crisisRows({ a: covid, b: missed })).toEqual([covid]);
    expect(crisisRows(undefined)).toEqual([]);
  });
});
