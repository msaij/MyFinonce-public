"use client";

import { Suspense, useEffect, useState } from "react";
import { usePathname } from "next/navigation";

import { DateRangePicker } from "./DateRangePicker";
import { HolidayTile } from "./HolidayTile";
import { KeyboardShortcuts } from "./KeyboardShortcuts";
import { Sidebar } from "./Sidebar";

/**
 * Every page's frame: the left menu, the top bar (the market holiday tile on every page, and
 * the mutual-fund controls -- Plan / Option / Window -- where a page uses them), and the page
 * itself. Pages show no title of their own: the menu already says where you are, so each
 * page's h1 is for screen readers only. At laptop width and above the menu is fixed
 * on the left; below that it becomes a drawer behind a menu button, so the page gets the
 * full width of a small screen.
 */
export function AppShell({
  children,
  hideDateRange = false,
  topBarEnd,
}: {
  children: React.ReactNode;
  /** More tiles for the right end of the top bar, before the controls (the Calculator page's
   *  rate tiles), so a page's small tiles share one row with the holiday tile. */
  topBarEnd?: React.ReactNode;
  /** For pages outside the mutual-fund analytics (NSE IPO, Calculator), where the NAV date window
   *  means nothing: hides the controls, and with them the NAV freshness line. The top bar and
   *  its holiday tile stay. */
  hideDateRange?: boolean;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const pathname = usePathname();

  // A drawer left open would cover the next page.
  useEffect(() => setMenuOpen(false), [pathname]);
  useEffect(() => {
    if (!menuOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setMenuOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [menuOpen]);

  return (
    <div className="flex min-h-screen" style={{ background: "var(--mf-bg)", color: "var(--mf-fg)" }}>
      <Sidebar open={menuOpen} onClose={() => setMenuOpen(false)} />
      <KeyboardShortcuts />
      {menuOpen && <div className="fixed inset-0 z-30 bg-black/40 lg:hidden" onClick={() => setMenuOpen(false)} aria-hidden />}

      <div className="min-w-0 flex-1 overflow-x-hidden lg:ml-64">
        <div className="sticky top-0 z-20 flex items-center gap-3 border-b px-4 py-2 lg:hidden" style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)" }}>
          <button
            type="button"
            onClick={() => setMenuOpen(true)}
            className="rounded-lg border px-2.5 py-1 text-sm"
            style={{ borderColor: "var(--mf-border)" }}
            aria-label="Open menu"
            aria-expanded={menuOpen}
          >
            ☰
          </button>
          <span className="font-bold tracking-tight">myFinonce</span>
        </div>
        <div className="flex flex-wrap items-center gap-3 border-b px-4 py-2.5 sm:px-6" style={{ borderColor: "var(--mf-border)" }}>
          <HolidayTile />
          {(topBarEnd || !hideDateRange) && (
            <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
              {topBarEnd}
              {!hideDateRange && (
                <Suspense fallback={<div className="text-xs" style={{ color: "var(--mf-muted)" }}>Loading controls...</div>}>
                  <DateRangePicker />
                </Suspense>
              )}
            </div>
          )}
        </div>
        <main className="p-4 sm:p-6">{children}</main>
      </div>
    </div>
  );
}
