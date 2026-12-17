"use client";

import { FormulaTooltip } from "@/components/shared/FormulaTooltip";
import { NumInput, pillStyle } from "../fields";

export const rupees = (v: number) => `Rs ${Math.round(v).toLocaleString("en-IN")}`;

/** "25,00,000" -> "25 lakh"; "1,50,00,000" -> "1.5 crore". */
export function inWords(v: number): string {
  if (v >= 1e7) return `${+(v / 1e7).toFixed(2)} crore`;
  if (v >= 1e5) return `${+(v / 1e5).toFixed(2)} lakh`;
  if (v >= 1e3) return `${+(v / 1e3).toFixed(2)} thousand`;
  return "";
}

export const monthLabel = (ym: string) => new Date(`${ym}-01T00:00:00Z`).toLocaleDateString("en-IN", { month: "short", year: "numeric", timeZone: "UTC" });
export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const pct = (v: number, digits = 2) => `${+v.toFixed(digits)}%`;

export const inputStyle = { borderColor: "var(--mf-border)", background: "var(--mf-bg)", color: "var(--mf-fg)" };
export const muted = { color: "var(--mf-muted)" };
export const labelCls = "text-xs font-semibold";

/** A number with a slider under it. */
export function Field({
  label,
  hint,
  value,
  onChange,
  min,
  max,
  step,
  grouped = true,
  suffix,
}: {
  label: string;
  hint?: React.ReactNode;
  value: number;
  onChange: (v: number) => void;
  min: number;
  max: number;
  step: number;
  grouped?: boolean;
  suffix?: React.ReactNode;
}) {
  return (
    <div>
      <div className="flex items-center justify-between gap-2">
        <span className={labelCls} style={muted}>{label}</span>
        <div className="flex items-center gap-1.5">
          <NumInput label={label} value={value} onChange={onChange} grouped={grouped} />
          {suffix}
        </div>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={Number.isFinite(value) ? Math.min(Math.max(value, min), max) : min}
        onChange={(e) => onChange(Number(e.target.value))}
        className="mt-2 w-full accent-blue-600"
        aria-label={`${label} slider`}
      />
      {hint && <div className="text-[0.72rem]" style={muted}>{hint}</div>}
    </div>
  );
}

/** A label on the left, its control on the right. */
export function Row({ label, tip, children, dim }: { label: string; tip?: string; children: React.ReactNode; dim?: boolean }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className={`flex items-center ${labelCls}`} style={{ color: dim ? "var(--mf-border)" : "var(--mf-muted)" }}>
        {label}
        {tip && <FormulaTooltip label={label} description={tip} />}
      </span>
      {children}
    </div>
  );
}

export function MonthInput({ value, onChange, label, min, small }: { value: string; onChange: (v: string) => void; label: string; min?: string; small?: boolean }) {
  return (
    <input
      type="month"
      value={value}
      min={min}
      onChange={(e) => onChange(e.target.value)}
      className={`rounded-lg border ${small ? "px-1.5 py-1 text-xs" : "px-2 py-1 text-sm"}`}
      style={inputStyle}
      aria-label={label}
    />
  );
}

/** Two or more mutually exclusive choices, each with an optional line under it. */
export function Choice<T extends string>({ value, onChange, options, label }: { value: T; onChange: (v: T) => void; options: readonly (readonly [T, string, string?])[]; label?: string }) {
  return (
    <div>
      {label && <div className={labelCls} style={muted}>{label}</div>}
      <div className={`${label ? "mt-1.5 " : ""}grid gap-1.5`} style={{ gridTemplateColumns: `repeat(${options.length}, minmax(0, 1fr))` }}>
        {options.map(([k, t, s]) => (
          <button key={k} type="button" onClick={() => onChange(k)} className="rounded-lg border px-2 py-1.5 text-left" style={pillStyle(value === k)} aria-pressed={value === k}>
            <div className="text-xs font-bold">{t}</div>
            {s && <div className="text-[0.68rem]" style={muted}>{s}</div>}
          </button>
        ))}
      </div>
    </div>
  );
}

/** A switchable block of the form: its title and a checkbox, then its fields when on. */
export function Section({ title, tip, on, onToggle, summary, children }: { title: string; tip?: string; on: boolean; onToggle: (on: boolean) => void; summary?: string; children: React.ReactNode }) {
  return (
    <div className="border-t pt-4" style={{ borderColor: "var(--mf-border)" }}>
      <label className="flex cursor-pointer items-center justify-between gap-2">
        <span className="flex items-center text-sm font-bold">
          {title}
          {tip && <FormulaTooltip label={title} description={tip} />}
        </span>
        <input type="checkbox" checked={on} onChange={(e) => onToggle(e.target.checked)} className="h-4 w-4 accent-blue-600" aria-label={title} />
      </label>
      {!on && summary && <div className="text-[0.72rem]" style={muted}>{summary}</div>}
      {on && <div className="mt-3 space-y-3 text-sm">{children}</div>}
    </div>
  );
}

export function Tile({ label, value, sub, tone }: { label: string; value: string; sub?: React.ReactNode; tone?: "accent" | "pos" | "warn" }) {
  const fg = tone === "accent" ? "var(--mf-accent)" : tone === "pos" ? "var(--mf-success)" : tone === "warn" ? "var(--mf-warning)" : "var(--mf-fg)";
  const bg = tone === "accent" ? "var(--mf-accent-bg)" : tone === "pos" ? "var(--mf-success-bg)" : tone === "warn" ? "var(--mf-warning-bg)" : "var(--mf-card-bg)";
  const border = tone === "accent" ? "var(--mf-accent)" : tone === "pos" ? "var(--mf-success)" : tone === "warn" ? "var(--mf-warning)" : "var(--mf-border)";
  return (
    <div className="rounded-xl border p-3.5" style={{ borderColor: border, background: bg }}>
      <div className="text-[0.68rem] font-semibold uppercase" style={muted}>{label}</div>
      <div className="text-xl font-bold tabular-nums" style={{ color: fg }}>{value}</div>
      {sub && <div className="text-[0.72rem]" style={muted}>{sub}</div>}
    </div>
  );
}

export function RemoveButton({ onClick, label }: { onClick: () => void; label: string }) {
  return (
    <button type="button" onClick={onClick} className="px-1 text-sm" style={muted} aria-label={label}>
      ✕
    </button>
  );
}

export function AddButton({ onClick, children }: { onClick: () => void; children: React.ReactNode }) {
  return (
    <button type="button" onClick={onClick} className="mt-1.5 text-xs font-semibold" style={{ color: "var(--mf-accent)" }}>
      {children}
    </button>
  );
}

export function Warn({ children }: { children: React.ReactNode }) {
  return <div className="text-[0.68rem]" style={{ color: "var(--mf-warning)" }}>{children}</div>;
}

/** A coloured dot that marks a loan, always next to its name (colour is never the only cue). */
export function Dot({ color }: { color: string }) {
  return <span aria-hidden className="inline-block h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: color }} />;
}

/** Sends a CSV to the browser's downloads. */
export function downloadCsv(name: string, lines: (string | number)[][]) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([lines.map((l) => l.join(",")).join("\n")], { type: "text/csv" }));
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
}
