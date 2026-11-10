import { apiGet } from "./client";

/** IBJA's benchmark Gold 999 and Silver 999 rates, read by the backend from ibjarates.com
 *  (app/ibja_client.py) and cached there for 15 minutes. */

export interface BullionClose {
  /** ISO date of a trading day. */
  date: string;
  close: number;
}

export interface MetalReading {
  /** "10 g" for gold, "1 kg" for silver: IBJA's own quoting units. */
  unit: string;
  /** ISO date `rate` applies to; null when the page's rates contradict its own history. */
  date: string | null;
  /** Which of the day's two rates `rate` is: AM (opening) or PM (closing). */
  session: "AM" | "PM";
  rate: number;
  am: number | null;
  pm: number | null;
  /** The closing rate of the trading day before `date`. */
  prev_close: number | null;
  prev_date: string | null;
  /** Up to 30 closing rates, oldest first, ending at `date`. */
  history: BullionClose[];
}

export interface IbjaRates {
  source: "IBJA";
  url: string;
  /** When the backend last read IBJA's page. */
  fetched_at: string;
  /** IBJA could not be reached on the last try; this is the last good reading. */
  stale: boolean;
  gold: MetalReading | null;
  silver: MetalReading | null;
}

export async function getIbjaRates(signal?: AbortSignal): Promise<IbjaRates> {
  return apiGet<IbjaRates>("/api/bullion/ibja", undefined, signal);
}
