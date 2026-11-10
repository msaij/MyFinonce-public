"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { getIbjaRates, type MetalReading } from "@/lib/api/bullion";
import { changeOf, metalTooltip, nearestIndex, shortDate, sparkPoints } from "@/lib/bullion";
import { formatInrWhole, toneOfShown } from "@/lib/format";

const NAMES = { gold: "Gold 999", silver: "Silver 999" } as const;
const TONE_COLOR = { pos: "var(--mf-success)", neg: "var(--mf-danger)", neutral: "var(--mf-muted)" } as const;
const ARROW = { pos: "▲", neg: "▼", neutral: "–" } as const;

const W = 64;
const H = 26;
const PAD = 3;

/** IBJA's benchmark Gold 999 or Silver 999 rate for the Calculator page header, beside the
 *  USD -> INR tile: the latest rate, its change from the previous close, and the last 30
 *  closes. IBJA publishes twice on trading days, so this is a dated AM or PM rate, never a
 *  live one. Both tiles share one query, so one request serves the pair. */
export function BullionTile({ metal }: { metal: keyof typeof NAMES }) {
  const { data, isError } = useQuery({
    queryKey: ["bullion", "ibja"],
    queryFn: ({ signal }) => getIbjaRates(signal),
    refetchInterval: 5 * 60_000,
    staleTime: 5 * 60_000,
  });
  // The sparkline point under the pointer, shown in place of the latest rate.
  const [hover, setHover] = useState<number | null>(null);

  const m = data?.[metal] ?? null;
  const name = NAMES[metal];
  // A failed refresh keeps the last rate on screen, but it may no longer be the latest.
  const stale = !!data && (data.stale || isError);
  const ch = m ? changeOf(m) : null;
  const tone = ch ? toneOfShown(ch.pct, 2) : "neutral";
  const hovered = m && hover != null ? m.history[hover] : undefined;

  return (
    <div
      className="flex items-center gap-3 rounded-xl border px-3 py-1.5"
      style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)" }}
      // Not while scrubbing the sparkline, where it would cover the point being read.
      title={m && hover == null ? metalTooltip(name, m, stale) : undefined}
    >
      <div className="leading-tight">
        <div className="text-[0.65rem] font-bold uppercase tracking-wide" style={{ color: "var(--mf-muted)" }}>
          {name} <span className="font-semibold normal-case">· {m?.unit ?? (metal === "gold" ? "10 g" : "1 kg")}</span>
        </div>
        {/* The tile must not resize while the sparkline is scrubbed: the tiles are right-aligned,
            so a resize slid the sparkline under the pointer, which picked another point, which
            resized it again -- a flicker. So each slot whose text changes on hover stacks every
            version in one grid cell, the hidden ones holding their width. */}
        <div className="grid text-base font-bold tabular-nums">
          <span className="col-start-1 row-start-1">
            {hovered ? formatInrWhole(hovered.close) : m ? formatInrWhole(m.rate) : isError ? "—" : "…"}
          </span>
          {m && (
            <span className="invisible col-start-1 row-start-1" aria-hidden>
              {formatInrWhole(Math.max(m.rate, ...m.history.map((h) => h.close)))}
            </span>
          )}
        </div>
      </div>
      {m && m.history.length > 1 && <Sparkline reading={m} hover={hover} onHover={setHover} />}
      <div className="grid text-[0.7rem] leading-tight tabular-nums" style={{ color: "var(--mf-muted)" }}>
        <div className="col-start-1 row-start-1" style={{ visibility: hovered ? "hidden" : undefined }}>
          {m ? (
            <>
              {ch ? (
                <span className="font-semibold" style={{ color: TONE_COLOR[tone] }}>
                  {ARROW[tone]} {Math.abs(ch.pct).toFixed(2)}%
                </span>
              ) : (
                "—"
              )}
              <br />
              {stale ? <span style={{ color: "var(--mf-warning)" }}>Stale · </span> : `${m.session} · `}
              {m.date ? shortDate(m.date) : "date unknown"}
            </>
          ) : isError ? (
            "Rate unavailable"
          ) : (
            "Loading"
          )}
        </div>
        {m && m.history.length > 1 && (
          <div className="col-start-1 row-start-1" style={{ visibility: hovered ? undefined : "hidden" }} aria-hidden={!hovered}>
            Close
            <br />
            {/* Idle, the widest date ("Sept" is the one four-letter month) keeps its room. */}
            {hovered ? shortDate(hovered.date) : "30 Sept"}
          </div>
        )}
      </div>
    </div>
  );
}

function Sparkline({ reading, hover, onHover }: { reading: MetalReading; hover: number | null; onHover: (i: number | null) => void }) {
  const pts = sparkPoints(reading.history.map((h) => h.close), W, H, PAD);
  const path = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join("");
  const [lx, ly] = pts[pts.length - 1];
  const at = hover != null ? pts[hover] : undefined;
  return (
    <svg
      width={W}
      height={H}
      viewBox={`0 0 ${W} ${H}`}
      className="shrink-0 cursor-crosshair"
      aria-hidden
      onMouseMove={(e) => {
        const r = e.currentTarget.getBoundingClientRect();
        onHover(nearestIndex(e.clientX - r.left, r.width, pts.length));
      }}
      onMouseLeave={() => onHover(null)}
    >
      <path d={path} fill="none" stroke="var(--mf-muted)" strokeWidth={1.5} strokeLinejoin="round" strokeLinecap="round" opacity={0.7} />
      {at ? (
        <>
          <line x1={at[0]} x2={at[0]} y1={0} y2={H} stroke="var(--mf-border)" strokeWidth={1} />
          <circle cx={at[0]} cy={at[1]} r={3} fill="var(--mf-fg)" stroke="var(--mf-card-bg)" strokeWidth={1.5} />
        </>
      ) : (
        <circle cx={lx} cy={ly} r={3} fill="var(--mf-accent)" stroke="var(--mf-card-bg)" strokeWidth={1.5} />
      )}
    </svg>
  );
}
