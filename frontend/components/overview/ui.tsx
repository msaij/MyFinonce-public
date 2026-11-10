"use client";

/** Building blocks the Overview tabs share: pickers, the card frame, the quadrant tile and
 *  the signed/toned number helpers. Lifted out of app/page.tsx when it was split by tab. */

import type { ReactNode } from "react";

import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { formatSignedPct, toneOfShown } from "@/lib/format";

export function PillRadio({ options, value, onChange }: { options: string[]; value: string; onChange: (v: string) => void }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {options.map((opt) => (
        <button
          key={opt}
          type="button"
          onClick={() => onChange(opt)}
          className="rounded-full border px-3 py-1 text-xs font-medium transition-colors"
          style={{
            borderColor: opt === value ? "var(--mf-accent)" : "var(--mf-border)",
            background: opt === value ? "var(--mf-accent-bg)" : "transparent",
            color: opt === value ? "var(--mf-accent)" : "var(--mf-fg)",
          }}
        >
          {opt}
        </button>
      ))}
    </div>
  );
}

export type Opt = string | { value: string; label: string };

export function Select({ label, value, onChange, options, tip }: { label: string; value: string; onChange: (v: string) => void; options: Opt[]; tip?: string }) {
  return (
    <label className="flex flex-col gap-1 text-xs font-medium" style={{ color: "var(--mf-muted)" }}>
      <span className="flex items-center">
        {label}
        {tip && <FormulaTooltip label={label} description={tip} />}
      </span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="rounded-lg border px-2 py-1.5 text-sm"
        style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)", color: "var(--mf-fg)" }}
      >
        {options.map((opt) => {
          const o = typeof opt === "string" ? { value: opt, label: opt } : opt;
          return (
            <option key={o.value} value={o.value} className="bg-white text-slate-900">
              {o.label}
            </option>
          );
        })}
      </select>
    </label>
  );
}

/** Whether a panel follows the date picker or reads trailing returns as of the latest NAV
 *  date. The page mixes both, and only each card's caption used to say which. */
export type Basis = "window" | "trailing";

export const BASIS_LABELS: Record<Basis, { label: string; about: string }> = {
  window: { label: "Date window", about: "Moves with the date window picked at the top of the page." },
  trailing: { label: "Trailing", about: "Trailing returns as of the latest NAV date: the date window does not move this panel." },
};

export function BasisBadge({ basis }: { basis: Basis }) {
  const b = BASIS_LABELS[basis];
  return (
    <span className="mf-pill mf-pill-neutral ml-2 text-[0.65rem] font-medium normal-case" title={b.about}>
      {b.label}
    </span>
  );
}

export function Card({ title, about, caption, right, basis, children }: {
  title: string; about: string; caption?: ReactNode; right?: ReactNode; basis?: Basis; children: ReactNode;
}) {
  return (
    <div className="rounded-xl border p-5" style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)" }}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="flex items-center text-lg font-bold">
            {title}
            <FormulaTooltip label={title} description={about} />
            {basis && <BasisBadge basis={basis} />}
          </h2>
          {caption && <p className="mf-page-caption">{caption}</p>}
        </div>
        {right}
      </div>
      <div className="mt-3">{children}</div>
    </div>
  );
}

/** A clickable quadrant tile: picks which quadrant's funds (or categories) the list below shows. */
export function QuadrantTile({ label, count, share, color, about, active, onClick, sub }: {
  label: string; count: number; share: number | null; color: string; about: string; active: boolean; onClick: () => void; sub?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className="rounded-lg border border-l-4 p-3 text-left shadow-sm transition-colors"
      style={{ borderLeftColor: color, borderColor: active ? color : "var(--mf-border)", background: active ? "var(--mf-accent-bg)" : "var(--mf-card-bg)" }}
    >
      <span className="flex items-center">
        <b style={{ color }}>{label}</b>
        <FormulaTooltip label={label} description={about} />
      </span>
      <span className="block text-xl font-bold">
        {count.toLocaleString()}
        {share !== null && <span className="ml-1 text-sm font-medium" style={{ color: "var(--mf-muted)" }}>({share.toFixed(0)}%)</span>}
      </span>
      {sub && <small className="block truncate" style={{ color: "var(--mf-muted)" }} title={sub}>{sub}</small>}
    </button>
  );
}

export const signed2 = (v: unknown) => formatSignedPct(v as number | null, 2);

/** Toned by the value as printed (every caller prints 2 decimals): -0.004 is "0.00%", not red. */
export const toned = (v: number | null | undefined, text: string) => {
  const tone = toneOfShown(v ?? null, 2);
  return <span className={tone === "pos" ? "mf-pos" : tone === "neg" ? "mf-neg" : ""}>{text}</span>;
};

export const STATS_NOT_AVAILABLE = "Not available: the market stats did not load (see the message above the tiles).";
