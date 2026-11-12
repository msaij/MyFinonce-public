/**
 * Pure helpers for the market holiday tile at the top of every page (see
 * lib/api/marketCalendar.ts for the data and components/layout/HolidayTile.tsx for the tile).
 * Everything is worked out in IST, whatever the browser's own time zone.
 */

import type { MarketDay } from "@/lib/api/marketCalendar";

/** The tile's dot. */
export type DotState = "open" | "closed" | "holiday" | "banks_closed";

/** NSE's normal equity session, in minutes after midnight IST. */
const OPEN_MIN = 9 * 60 + 15;
const CLOSE_MIN = 15 * 60 + 30;
const DAY_MS = 86_400_000;

/** IST's calendar date, weekday (0 = Sunday) and minutes past midnight at `nowMs`. India has
 *  no daylight saving, so IST is always UTC+5:30. */
export function istParts(nowMs: number): { date: string; weekday: number; minutes: number } {
  const t = new Date(nowMs + 330 * 60_000);
  return { date: t.toISOString().slice(0, 10), weekday: t.getUTCDay(), minutes: t.getUTCHours() * 60 + t.getUTCMinutes() };
}

/** The dot right now, and today's entry in the calendar if it has one.
 *  - holiday: a weekday on NSE's trading holiday list.
 *  - banks_closed: a weekday the market trades but banks and settlement are shut, all day.
 *  - open: an ordinary weekday between 9:15 am and 3:30 pm.
 *  - closed: any other time, weekends included. */
export function marketState(nowMs: number, days: MarketDay[]): { dot: DotState; today: MarketDay | null } {
  const { date, weekday, minutes } = istParts(nowMs);
  const today = days.find((d) => d.date === date) ?? null;
  if (weekday === 0 || weekday === 6) return { dot: "closed", today };
  if (today?.trading_closed) return { dot: "holiday", today };
  if (today?.settlement_closed) return { dot: "banks_closed", today };
  return { dot: minutes >= OPEN_MIN && minutes < CLOSE_MIN ? "open" : "closed", today };
}

/** The days after today worth listing: weekday closures, plus a weekend Muhurat session. */
export function upcomingDays(nowMs: number, days: MarketDay[], limit = 5): MarketDay[] {
  const { date } = istParts(nowMs);
  return days
    .filter((d) => d.date > date && ((!d.weekend && (d.trading_closed || d.settlement_closed)) || d.muhurat))
    .sort((a, b) => a.date.localeCompare(b.date))
    .slice(0, limit);
}

/** The next weekday after today that the market or the banks are closed; null when NSE's
 *  list has none left (late in the year, before it publishes the next one). */
export function nextClosure(nowMs: number, days: MarketDay[]): MarketDay | null {
  return upcomingDays(nowMs, days, days.length).find((d) => !d.weekend) ?? null;
}

/** Whole days from today (IST) to `iso`. */
export function daysUntil(nowMs: number, iso: string): number {
  const [ty, tm, td] = istParts(nowMs).date.split("-").map(Number);
  const [y, m, d] = iso.split("-").map(Number);
  return Math.round((Date.UTC(y, m - 1, d) - Date.UTC(ty, tm - 1, td)) / DAY_MS);
}

/** 0 -> "today", 1 -> "tomorrow", 12 -> "in 12 days". */
export function inDays(n: number): string {
  return n <= 0 ? "today" : n === 1 ? "tomorrow" : `in ${n} days`;
}

/** "2026-11-24" -> "Tue 24 Nov". Read as a calendar date, so no time zone can move it. */
export function dayLabel(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  const t = new Date(Date.UTC(y, m - 1, d));
  const weekday = t.toLocaleDateString("en-GB", { weekday: "short", timeZone: "UTC" });
  const date = t.toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
  return `${weekday} ${date}`;
}

/** What a day closes, in words: "market and banks closed", "banks closed, market open"... */
export function closesWhat(d: MarketDay): string {
  if (d.muhurat && d.weekend) return "special Muhurat trading session (hours in NSE's circular)";
  const what =
    d.trading_closed && d.settlement_closed
      ? "market and banks closed"
      : d.trading_closed
        ? "market closed, banks open"
        : "banks closed, market open: not a mutual-fund business day";
  const c = d.commodity;
  const commodity =
    c?.morning === "closed" && c.evening === "open" ? "; commodity evening session open" : "";
  return what + commodity;
}

const DOT_TEXT: Record<DotState, string> = {
  open: "Green: the stock market is trading now.",
  closed: "Grey: the stock market is closed now (outside trading hours, or a weekend).",
  holiday: "Red: market holiday today.",
  banks_closed:
    "Amber: the market is trading today but banks and settlement are closed, so it is not a mutual-fund business day; orders placed today get the next business day's NAV.",
};

/** Short words for the dot, for screen readers. */
export const DOT_LABEL: Record<DotState, string> = {
  open: "Market open now",
  closed: "Market closed now",
  holiday: "Market holiday today",
  banks_closed: "Banks closed today",
};

/** The tile's hover text: what the dot means, then what is coming up. */
export function holidayTooltip(nowMs: number, days: MarketDay[], stale: boolean): string {
  const { dot, today } = marketState(nowMs, days);
  const lines = [DOT_TEXT[dot] + (today && dot !== "open" && dot !== "closed" ? ` ${today.name}: ${closesWhat(today)}.` : "")];
  const coming = upcomingDays(nowMs, days);
  if (coming.length) {
    lines.push("", "Coming up:");
    for (const d of coming) lines.push(`${dayLabel(d.date)} (${inDays(daysUntil(nowMs, d.date))}) · ${d.name} — ${closesWhat(d)}`);
  } else {
    lines.push("", "No more holidays on NSE's list this year. NSE usually publishes next year's list in December.");
  }
  lines.push("", "Source: NSE's holiday calendar.");
  if (stale) lines.push("NSE could not be reached just now, so this is the last list it gave.");
  return lines.join("\n");
}
