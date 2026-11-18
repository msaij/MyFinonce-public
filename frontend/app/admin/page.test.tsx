import React from "react";
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminStatus, AuditRun, SyncJobRecord } from "@/lib/api/admin";

(globalThis as { React?: typeof React }).React = React;

vi.mock("@/components/layout/AppShell", () => ({ AppShell: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));
vi.mock("@/lib/hooks", () => ({ useLogStream: () => ({ entries: [], connected: true }) }));

const token = vi.hoisted(() => ({ value: null as string | null }));
vi.mock("@/lib/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/client")>()),
  getAdminToken: () => token.value,
  setAdminToken: (t: string) => {
    token.value = t;
  },
  clearAdminToken: () => {
    token.value = null;
  },
}));

const admin = vi.hoisted(() => ({
  getAdminStatus: vi.fn(),
  getLatestAudit: vi.fn(),
  runAudit: vi.fn(),
  runFullRefresh: vi.fn(),
  triggerDailySync: vi.fn(),
  triggerTerSync: vi.fn(),
  recomputeSummary: vi.fn(),
  startTerBackfill: vi.fn(),
  stopTerBackfill: vi.fn(),
  startHistoricalBackfill: vi.fn(),
  stopHistoricalBackfill: vi.fn(),
  getBackfillChunkCount: vi.fn(),
  getTerBackfillMonthCount: vi.fn(),
  getFactorProxies: vi.fn(),
  setFactorProxies: vi.fn(),
}));
vi.mock("@/lib/api/admin", () => admin);

const meta = vi.hoisted(() => ({ getMetaStatus: vi.fn(), getDataQuality: vi.fn() }));
vi.mock("@/lib/api/meta", () => meta);

import DataManagementPage from "./page";

/** Epoch seconds of a wall-clock time in IST. */
const ist = (y: number, mo: number, d: number, h: number, mi: number) => (Date.UTC(y, mo - 1, d, h, mi) - 330 * 60_000) / 1000;

const record = (over: Partial<SyncJobRecord>): SyncJobRecord => ({
  kind: "nav",
  trigger: "scheduled_23:30",
  ok: true,
  message: "Stored 8,384 new or corrected NAVs.",
  started_at: ist(2026, 11, 17, 23, 30),
  finished_at: ist(2026, 11, 17, 23, 31),
  elapsed_seconds: 16,
  result: null,
  ...over,
});

const backfill = { is_running: false, should_stop: false, last_error: null, started_at: null, finished_at: null };

// Synthetic figures shaped like /api/admin/status. The full refresh is the 18 Nov one:
// due 00:05, started 10:00 when the PC woke.
const status = (): AdminStatus =>
  ({
    stats: { schemes_count: 25525, nav_count: 27349465, amc_count: 66, category_count: 40, min_date: "2008-10-02", max_date: "2026-11-17", file_size_mb: 4203.87, db_path: "postgresql://app:***@db/test" },
    staleness: { is_stale: false, current_max_date: "2026-11-17", expected_date: "2026-11-17" },
    cost_coverage: { total_schemes: 25525, ter_official: 9850, ter_auto_synced: 9850, ter_legacy: 0, ter_unknown: 15675 },
    live_coverage: { live_schemes: 8849, listed_schemes: 25525, ter_official: 8788, riskometer: 8567, riskometer_as_of: "2026-11-16", unknown_plan: 90, unknown_option: 113, nav_current: 8777, nav_expected_date: "2026-11-17" },
    sync_job: {
      is_running: false,
      kind: null,
      label: null,
      trigger: null,
      step: "",
      started_at: null,
      last: {
        full: record({
          kind: "full",
          trigger: "scheduled_00:05",
          started_at: ist(2026, 11, 18, 10, 0),
          finished_at: ist(2026, 11, 18, 10, 14),
          elapsed_seconds: 840,
          message: "NAV: Stored 56 new NAVs. | TER: Matched 9,123 schemes.",
          result: { nav: { ok: true, message: "Stored 56 new NAVs." }, ter: { ok: true, message: "Matched 9,123 schemes." } },
        }),
        nav: record({}),
        ter: record({ kind: "ter", trigger: "startup", message: "Matched 9,127 schemes." }),
        catchup: null,
      },
    },
    ter_backfill_status: { ...backfill, total_months: 0, current_month_idx: 0, current_month_str: "" },
    backfill_status: { ...backfill, total_chunks: 0, current_chunk_idx: 0, current_chunk_str: "", records_added: 0, schemes_added: 0 },
    backfill_progress: { completed_chunks: 0, completed_units: [] },
    ter_portal_url: "https://www.amfiindia.com/ter-of-mf-schemes",
    enable_sync_daemon: true,
    server_time: Date.now() / 1000,
  }) as unknown as AdminStatus;

const emptyAudit: AuditRun = { empty: true, run_id: null, run_at: null, trigger: null, elapsed_ms: null, summary: null, checks: [] };

describe("Data Management page", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    token.value = null;
    admin.getAdminStatus.mockResolvedValue(status());
    admin.getLatestAudit.mockResolvedValue(emptyAudit);
    admin.getBackfillChunkCount.mockResolvedValue({ start_year: 2015, total_chunks: 50 });
    admin.getTerBackfillMonthCount.mockResolvedValue({ start_year: 2015, total_months: 107, oldest_month: "01-2018", newest_month: "11-2026" });
    admin.getFactorProxies.mockResolvedValue({ proxies: { factor_proxy_market: 118482 }, defaults: { factor_proxy_market: 118482 } });
    meta.getMetaStatus.mockResolvedValue({ flags: { admin_auth_required: true, admin_token_configured: true } });
    meta.getDataQuality.mockResolvedValue({ summary_table_built_at: "2026-11-18T10:14:00", factor_market_last_nav: "2026-11-17", factor_momentum_last_nav: "2026-11-17" });
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const settle = async () => {
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((r) => setTimeout(r, 0));
      });
    }
  };
  const render = async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () => {
      root.render(
        <QueryClientProvider client={client}>
          <DataManagementPage />
        </QueryClientProvider>,
      );
    });
    await settle();
  };
  const tab = (label: string) => [...container.querySelectorAll('[role="tab"]')].find((t) => t.textContent === label) as HTMLButtonElement | undefined;
  const button = (label: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === label);
  const openSyncTab = async () => {
    await act(async () => tab("Sync & Backfill")!.click());
    await settle();
  };
  const text = () => container.textContent ?? "";

  it("has three tabs, with no Reference tab", async () => {
    await render();
    expect([...container.querySelectorAll('[role="tab"]')].map((t) => t.textContent)).toEqual(["Overview", "Sync & Backfill", "Activity Log"]);
  });

  it("states the database figures the Reference tab used to, once, on the Overview", async () => {
    await render();
    expect(text()).toContain("25,525 schemes from 66 fund houses");
    expect(text()).toContain("PostgreSQL 16 (postgresql://app:***@db/test)");
    // The TER legend sits beside the coverage it explains.
    expect(text()).toContain("Legacy TER");
  });

  it("lists every job once, with its schedule, on Sync & Backfill", async () => {
    await render();
    await openSyncTab();
    const rows = [...container.querySelectorAll("tbody tr")].map((r) => r.querySelector("td .font-semibold")?.textContent);
    expect(rows).toEqual(["Full refresh (recommended)", "NAV sync", "TER sync", "Catch-up", "Performance-table rebuild"]);
    // The old Reference tab named a 00:20 TER job the backend no longer has.
    expect(text()).not.toContain("00:20");
  });

  it("says when a scheduled run started late", async () => {
    await render();
    expect(text()).toContain("nightly, 00:05, started 9 h 55 min late");
    await openSyncTab();
    expect(text()).toContain("started 9 h 55 min late");
  });

  it("puts the audit straight under the cards, and folds the checks that pass", async () => {
    const check = (name: string, status: string, severity = "error") =>
      ({ name, title: name, description: "", status, severity, count: status === "pass" ? 0 : 8, detail: null, samples: [] });
    admin.getLatestAudit.mockResolvedValue({
      ...emptyAudit,
      empty: false,
      run_at: "2026-11-18T04:44:49+00:00",
      trigger: "scheduled_00:05",
      elapsed_ms: 1200,
      summary: { errors: 1, error_rows: 8, warnings: 0, infos: 0, check_failures: 0 },
      checks: [check("Zero NAV", "flagged"), check("Duplicate rows", "pass"), check("Future dates", "pass")],
    });
    await render();
    const headings = [...container.querySelectorAll("h3")].map((h) => h.textContent);
    expect(headings.indexOf("Data audit")).toBeGreaterThan(-1);
    expect(headings.indexOf("Data audit")).toBeLessThan(headings.indexOf("Coverage of live schemes"));
    expect(text()).toContain("Zero NAV");
    expect(text()).not.toContain("Duplicate rows");
    await act(async () => button("Show the 2 checks that pass")!.click());
    expect(text()).toContain("Duplicate rows");
  });

  it("opens the Sync tab from the NAV data card", async () => {
    await render();
    const card = [...container.querySelectorAll("a")].find((a) => a.textContent?.includes("NAV data"))!;
    await act(async () => card.click());
    await settle();
    expect(tab("Sync & Backfill")!.getAttribute("aria-selected")).toBe("true");
  });

  it("keeps the backfills and proxies closed until one needs a look", async () => {
    await render();
    await openSyncTab();
    const fold = (id: string) => container.querySelector(`details#${id}`) as HTMLDetailsElement;
    expect(fold("dm-nav-backfill").open).toBe(false);
    expect(fold("dm-ter-backfill").open).toBe(false);
    expect(fold("dm-factor-proxies").open).toBe(false);
    // Its status line is readable while closed.
    expect(fold("dm-factor-proxies").querySelector("summary")!.textContent).toContain("Last NAVs: market fund 17 Nov 2026");
  });

  it("opens a backfill's section while it runs", async () => {
    const running = status();
    running.backfill_status = { ...running.backfill_status, is_running: true, current_chunk_idx: 3, total_chunks: 50, current_chunk_str: "2025-01-01 to 2025-03-30" };
    admin.getAdminStatus.mockResolvedValue(running);
    await render();
    await openSyncTab();
    const nav = container.querySelector("details#dm-nav-backfill") as HTMLDetailsElement;
    expect(nav.open).toBe(true);
    expect(nav.querySelector("summary")!.textContent).toContain("Running: chunk 3 of 50");
  });

  it("swaps the token box for a small tag once a token is stored", async () => {
    token.value = "stored-earlier";
    await render();
    expect(container.querySelector('input[type="password"]')).toBeNull();
    expect(text()).toContain("Admin token stored");
    await act(async () => button("Forget")!.click());
    expect(container.querySelector('input[type="password"]')).not.toBeNull();
  });

  it("greys out the write buttons until the admin token is stored", async () => {
    await render();
    expect((button("Run audit now") as HTMLButtonElement).disabled).toBe(true);
    await openSyncTab();
    const run = button("Run full refresh") as HTMLButtonElement;
    expect(run.disabled).toBe(true);
    expect(run.title).toContain("admin token");

    const input = container.querySelector('input[type="password"]') as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "secret");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => button("Store token")!.click());
    expect((button("Run full refresh") as HTMLButtonElement).disabled).toBe(false);
  });
});
