"use client";

import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";

import { AppShell } from "@/components/layout/AppShell";
import { BullionTile } from "@/components/calculator/BullionTile";
import { CALCULATORS } from "@/components/calculator/registry";
import { UsdInrTile } from "@/components/calculator/UsdInrTile";
import { useUrlSync } from "@/lib/hooks";

/**
 * Tools: a standalone page in the left menu, outside any group. The tools sit in
 * pill tabs like the Overview page's, so each one gets the full page width;
 * the choice is kept in the URL (?tool=loans). Calculators are listed in
 * components/calculator/registry.ts. Nothing entered here leaves the browser; the Loans
 * calculator keeps its inputs in localStorage so a refresh keeps them.
 */
export default function CalculatorPage() {
  return (
    <Suspense fallback={<div className="p-6 text-sm">Loading tools...</div>}>
      <CalculatorContent />
    </Suspense>
  );
}

function CalculatorContent() {
  const searchParams = useSearchParams();
  const [toolId, setToolId] = useState(() => {
    // "emi" is the Loans tab's old name: links and bookmarks to it still land there.
    const raw = searchParams.get("tool");
    const requested = raw === "emi" ? "loans" : raw;
    return CALCULATORS.some((c) => c.id === requested) ? (requested as string) : CALCULATORS[0].id;
  });
  useUrlSync({ tool: toolId !== CALCULATORS[0].id ? toolId : undefined });

  const active = CALCULATORS.find((c) => c.id === toolId) ?? CALCULATORS[0];
  const Active = active.Component;

  return (
    <AppShell
      hideDateRange
      // The rate tiles sit in the top bar beside the holiday tile, so every small tile is on one row.
      topBarEnd={
        <>
          <UsdInrTile />
          <BullionTile metal="gold" />
          <BullionTile metal="silver" />
        </>
      }
    >
      <h1 className="sr-only">Tools</h1>
      {/* The same pill tabs as the Overview page's Market / Categories / ... row. */}
      <nav aria-label="Calculators" className="flex flex-wrap gap-2">
        {CALCULATORS.map((c) => {
          const on = c.id === active.id;
          return (
            <button
              key={c.id}
              type="button"
              onClick={() => setToolId(c.id)}
              aria-current={on ? "page" : undefined}
              title={c.description}
              className="rounded-full px-4 py-2 text-sm font-semibold transition-all"
              style={{
                background: on ? "var(--mf-accent)" : "var(--mf-card-bg)",
                color: on ? "white" : "var(--mf-fg)",
                border: "1px solid var(--mf-border)",
              }}
            >
              <span aria-hidden>{c.icon}</span> {c.label}
            </button>
          );
        })}
      </nav>

      <div className="mt-4">
        <Active key={active.id} />
      </div>
    </AppShell>
  );
}
