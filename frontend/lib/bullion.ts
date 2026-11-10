/**
 * Pure helpers for the Calculator page's Gold 999 and Silver 999 tiles (see lib/api/bullion.ts
 * for the data and components/calculator/BullionTile.tsx for the tile).
 */

import type { MetalReading } from "@/lib/api/bullion";
import { formatInr, formatInrWhole } from "@/lib/format";

/** Grams in each of IBJA's quoting units, for a per-gram price. */
const GRAMS: Record<string, number> = { "10 g": 10, "1 kg": 1000 };

/** The shown rate's change from the previous trading day's close. */
export function changeOf(m: MetalReading): { abs: number; pct: number } | null {
  if (m.prev_close == null || m.prev_close <= 0) return null;
  const abs = m.rate - m.prev_close;
  return { abs, pct: (abs / m.prev_close) * 100 };
}

/** "2026-10-29" -> "29 Oct" (`year`: "29 Oct 2026"). Read as a calendar date, so no time
 *  zone can move it to the 28th. */
export function shortDate(iso: string, year = false): string {
  const [y, mo, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, mo - 1, d)).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    ...(year ? { year: "numeric" } : {}),
    timeZone: "UTC",
  });
}

/** Sparkline coordinates for `values` in a width x height box with `pad` px kept clear on
 *  every side: highest value at the top, lowest at the bottom, a flat series across the middle. */
export function sparkPoints(values: number[], width: number, height: number, pad: number): [number, number][] {
  if (values.length === 0) return [];
  const lo = Math.min(...values);
  const span = Math.max(...values) - lo;
  const step = values.length > 1 ? (width - 2 * pad) / (values.length - 1) : 0;
  return values.map((v, i) => [pad + i * step, span > 0 ? height - pad - ((v - lo) / span) * (height - 2 * pad) : height / 2]);
}

/** The point nearest to `x` px across a sparkline `width` px wide holding `n` points. */
export function nearestIndex(x: number, width: number, n: number): number {
  if (n <= 1 || width <= 0) return 0;
  return Math.min(n - 1, Math.max(0, Math.round((x / width) * (n - 1))));
}

const SESSION = { AM: "AM (opening)", PM: "PM (closing)" } as const;

/** The tile's hover text: every figure behind the tile, one per line. */
export function metalTooltip(name: string, m: MetalReading, stale: boolean): string {
  const lines = [
    // "per 10 g", but "per kg", not "per 1 kg".
    `${name}, IBJA ${SESSION[m.session]} rate${m.date ? ` for ${shortDate(m.date, true)}` : ""}: ${formatInrWhole(m.rate)} per ${m.unit.replace(/^1 /, "")}`,
  ];
  if (m.am != null || m.pm != null) {
    lines.push(`AM ${m.am != null ? formatInrWhole(m.am) : "not yet published"} · PM ${m.pm != null ? formatInrWhole(m.pm) : "not yet published"}`);
  }
  const ch = changeOf(m);
  if (ch && m.prev_close != null) {
    const sign = ch.abs > 0 ? "+" : ch.abs < 0 ? "−" : "";
    lines.push(
      `Previous close${m.prev_date ? ` (${shortDate(m.prev_date)})` : ""} ${formatInrWhole(m.prev_close)}: ` +
        `${sign}${formatInrWhole(Math.abs(ch.abs))} (${sign}${Math.abs(ch.pct).toFixed(2)}%)`,
    );
  }
  const grams = GRAMS[m.unit];
  if (grams) lines.push(`${formatInr(m.rate / grams)} per gram`);
  if (m.history.length > 1) {
    const closes = m.history.map((h) => h.close);
    lines.push(
      `Last ${m.history.length} closes (from ${shortDate(m.history[0].date)}): ` +
        `low ${formatInrWhole(Math.min(...closes))}, high ${formatInrWhole(Math.max(...closes))}`,
    );
  }
  lines.push("Excludes 3% GST and making charges. Source: ibjarates.com");
  if (stale) lines.push("IBJA could not be reached just now, so a newer rate may exist.");
  return lines.join("\n");
}
