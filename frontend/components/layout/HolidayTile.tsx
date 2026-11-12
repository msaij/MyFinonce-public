"use client";

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { getHolidayCalendar } from "@/lib/api/marketCalendar";
import { DOT_LABEL, dayLabel, daysUntil, holidayTooltip, inDays, marketState, nextClosure, type DotState } from "@/lib/marketCalendar";

const DOT_COLOR: Record<DotState, string> = {
  open: "var(--mf-success)",
  closed: "var(--mf-muted)",
  holiday: "var(--mf-danger)",
  banks_closed: "var(--mf-warning)",
};

/** The market holiday tile at the top of every page: a dot for the stock market's state now
 *  (green trading, grey closed, red holiday, amber banks closed), and the next holiday. The
 *  hover text says what the dot means and lists the next few closures. The calendar comes
 *  from NSE via the backend; the dot is worked out here, in IST, and re-checked every 30 s. */
export function HolidayTile() {
  const { data, isError } = useQuery({
    queryKey: ["market-calendar", "holidays"],
    queryFn: ({ signal }) => getHolidayCalendar(signal),
    staleTime: 60 * 60_000,
    refetchInterval: 60 * 60_000,
    retry: 1,
  });
  // Null until mounted: the server's clock must not be baked into the first render.
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(id);
  }, []);

  const ready = data && now != null;
  const state = ready ? marketState(now, data.days) : null;

  let label = "Next holiday";
  let main = isError ? "—" : "…";
  let side: [string, string] | null = null;
  if (ready && state) {
    const next = nextClosure(now, data.days);
    const todayClosed = state.dot === "holiday" || state.dot === "banks_closed" ? state.today : null;
    if (todayClosed) {
      label = state.dot === "holiday" ? "Market holiday" : "Banks closed";
      main = "Today";
      side = [todayClosed.name, next ? `Next: ${dayLabel(next.date)}` : ""];
    } else if (next) {
      main = dayLabel(next.date);
      side = [next.name, inDays(daysUntil(now, next.date))];
    } else {
      main = "Not announced";
    }
  }

  return (
    <div
      className="flex min-w-0 items-center gap-3 rounded-xl border px-3 py-1.5"
      style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)" }}
      title={ready ? holidayTooltip(now, data.days, data.stale) : isError ? "NSE's holiday calendar could not be loaded." : undefined}
    >
      <span className="relative flex h-2.5 w-2.5 shrink-0" role="img" aria-label={state ? DOT_LABEL[state.dot] : "Market status loading"}>
        {state?.dot === "open" && (
          <span className="absolute inline-flex h-full w-full rounded-full opacity-60 motion-safe:animate-ping" style={{ background: DOT_COLOR.open }} />
        )}
        <span
          className="relative inline-flex h-2.5 w-2.5 rounded-full"
          style={{ background: state ? DOT_COLOR[state.dot] : "var(--mf-border)" }}
        />
      </span>
      <div className="shrink-0 leading-tight">
        <div className="text-[0.65rem] font-bold uppercase tracking-wide" style={{ color: "var(--mf-muted)" }}>
          {label}
        </div>
        <div className="text-base font-bold tabular-nums">{main}</div>
      </div>
      {side && (
        <div className="min-w-0 text-[0.7rem] leading-tight" style={{ color: "var(--mf-muted)" }}>
          <div className="max-w-[11rem] truncate font-semibold" style={{ color: "var(--mf-fg)" }}>
            {side[0]}
          </div>
          {side[1] && <div>{side[1]}</div>}
        </div>
      )}
      {!ready && isError && (
        <div className="text-[0.7rem] leading-tight" style={{ color: "var(--mf-muted)" }}>
          Calendar unavailable
        </div>
      )}
    </div>
  );
}
