import { apiGet } from "./client";

/** NSE's market holidays for the current year, read by the backend from nseindia.com
 *  (app/nse_holiday_client.py) and held there for 12 hours. */

export interface MarketDay {
  /** ISO date. */
  date: string;
  name: string;
  /** On NSE's trading list: no stock trading (equity and F&O). */
  trading_closed: boolean;
  /** On NSE's clearing list: banks and settlement shut, so not a mutual-fund business day. */
  settlement_closed: boolean;
  /** A special Muhurat session (Diwali); its hours are in an NSE circular, not here. */
  muhurat: boolean;
  /** A Saturday or Sunday: closes nothing that was open. */
  weekend: boolean;
  commodity: { morning: "open" | "closed" | null; evening: "open" | "closed" | null } | null;
}

export interface HolidayCalendar {
  source: "NSE";
  url: string;
  fetched_at: string;
  /** NSE could not be reached on the last try; this is the last list it gave. */
  stale: boolean;
  days: MarketDay[];
}

export async function getHolidayCalendar(signal?: AbortSignal): Promise<HolidayCalendar> {
  return apiGet<HolidayCalendar>("/api/market-calendar/holidays", undefined, signal);
}
