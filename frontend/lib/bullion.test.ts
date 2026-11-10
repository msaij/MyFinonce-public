import { describe, expect, it } from "vitest";

import type { MetalReading } from "./api/bullion";
import { changeOf, metalTooltip, nearestIndex, shortDate, sparkPoints } from "./bullion";

// IBJA's Gold 999 on 29 Oct 2026, as the backend returns it.
const gold: MetalReading = {
  unit: "10 g",
  date: "2026-10-29",
  session: "PM",
  rate: 142255,
  am: 142144,
  pm: 142255,
  prev_close: 142707,
  prev_date: "2026-10-28",
  history: [
    { date: "2026-10-27", close: 141431 },
    { date: "2026-10-28", close: 142707 },
    { date: "2026-10-29", close: 142255 },
  ],
};

describe("IBJA bullion tiles", () => {
  it("measures the change from the previous close", () => {
    const ch = changeOf(gold)!;
    expect(ch.abs).toBe(-452);
    expect(ch.pct).toBeCloseTo(-0.3167, 4);
    expect(changeOf({ ...gold, prev_close: null })).toBeNull();
  });

  it("reads a date as a calendar day in any time zone", () => {
    expect(shortDate("2026-10-29")).toBe("29 Oct");
    expect(shortDate("2026-01-01", true)).toBe("1 Jan 2026");
  });

  it("puts the highest close at the top and the lowest at the bottom", () => {
    const pts = sparkPoints([141431, 142707, 142255], 64, 26, 3);
    expect(pts[0]).toEqual([3, 23]);
    expect(pts[1]).toEqual([32, 3]);
    expect(pts[2][0]).toBe(61);
    expect(pts[2][1]).toBeGreaterThan(3);
    expect(pts[2][1]).toBeLessThan(23);
  });

  it("draws a flat series across the middle, and nothing for no data", () => {
    expect(sparkPoints([5, 5, 5], 64, 26, 3).map(([, y]) => y)).toEqual([13, 13, 13]);
    expect(sparkPoints([], 64, 26, 3)).toEqual([]);
  });

  it("picks the nearest point under the pointer, clamped to the line", () => {
    expect(nearestIndex(0, 64, 30)).toBe(0);
    expect(nearestIndex(64, 64, 30)).toBe(29);
    expect(nearestIndex(33, 64, 30)).toBe(15);
    expect(nearestIndex(-5, 64, 30)).toBe(0);
    expect(nearestIndex(90, 64, 30)).toBe(29);
    expect(nearestIndex(10, 64, 1)).toBe(0);
  });

  it("lists every figure behind the tile in its hover text", () => {
    const t = metalTooltip("Gold 999", gold, false).split("\n");
    expect(t[0]).toBe("Gold 999, IBJA PM (closing) rate for 29 Oct 2026: ₹1,42,255 per 10 g");
    expect(t[1]).toBe("AM ₹1,42,144 · PM ₹1,42,255");
    expect(t[2]).toBe("Previous close (28 Oct) ₹1,42,707: −₹452 (−0.32%)");
    expect(t[3]).toBe("₹14,225.50 per gram");
    expect(t[4]).toBe("Last 3 closes (from 27 Oct): low ₹1,41,431, high ₹1,42,707");
    expect(t[5]).toContain("Excludes 3% GST");
    expect(t).toHaveLength(6);
  });

  it("says when the closing rate is not out yet, and when IBJA could not be reached", () => {
    const am: MetalReading = { ...gold, session: "AM", rate: 143000, pm: null, am: 143000, prev_close: 142255, history: gold.history };
    const t = metalTooltip("Gold 999", am, true);
    expect(t).toContain("IBJA AM (opening) rate for 29 Oct 2026: ₹1,43,000");
    expect(t).toContain("PM not yet published");
    expect(t).toContain("a newer rate may exist");
  });

  it("gives silver a per-gram price from its per-kg rate", () => {
    const silver: MetalReading = { ...gold, unit: "1 kg", rate: 190478, am: 190497, pm: 190478, prev_close: 193442 };
    const t = metalTooltip("Silver 999", silver, false);
    expect(t).toContain("₹1,90,478 per kg");
    expect(t).toContain("₹190.48 per gram");
  });
});
