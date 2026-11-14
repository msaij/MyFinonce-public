"use client";

/** Small pieces the Quant tabs share. */

import { PlotlyChart } from "@/components/shared/PlotlyChart";
import type { PlotlyFigure } from "@/lib/api/quant";

export const cardStyle = { background: "var(--mf-card-bg)", borderColor: "var(--mf-border)" } as const;

/** A number to `decimals` places, or "N/A" when there is none. */
export function num(v: number | null | undefined, decimals = 2): string {
  return v === null || v === undefined || Number.isNaN(v) ? "N/A" : v.toFixed(decimals);
}

export function pctText(v: number | null | undefined, decimals = 2): string {
  return v === null || v === undefined || Number.isNaN(v) ? "N/A" : `${v.toFixed(decimals)}%`;
}

/** A titled card holding one server-built chart; renders nothing when there is no chart. */
export function ChartCard({ title, figure, note }: { title: string; figure: PlotlyFigure | null | undefined; note?: string }) {
  if (!figure) return null;
  return (
    <div className="rounded-xl border p-5 shadow-sm" style={cardStyle}>
      <h3 className="text-base font-bold" style={{ color: "var(--mf-fg)" }}>{title}</h3>
      {note && <p className="mt-0.5 text-xs" style={{ color: "var(--mf-muted)" }}>{note}</p>}
      <div className="mt-3">
        <PlotlyChart figure={figure} />
      </div>
    </div>
  );
}
