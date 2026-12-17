import React from "react";
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminStatus, AuditRun, NavHistoryStatus, SyncJobRecord, TerHistoryStatus } from "@/lib/api/admin";

(globalThis as { React?: typeof React }).React = React;

vi.mock("@/components/layout/AppShell", () => ({ AppShell: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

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
  setScheduleOwner: vi.fn(),
  getNavHistory: vi.fn(),
  fillMissingNavHistory: vi.fn(),
  getTerHistory: vi.fn(),
  fillMissingTerHistory: vi.fn(),
  getNavSplits: vi.fn(),
  decideNavSplit: vi.fn(),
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

// Synthetic figures shaped like /api/admin/status. The full refresh is the 18 Nov one:
// due 00:05, started 10:00 when the PC woke.
const status = (): AdminStatus =>
  ({
    stats: { schemes_count: 25525, nav_count: 27349465, amc_count: 66, category_count: 40, min_date: "2008-10-02", max_date: "2026-11-17", file_size_mb: 4203.87, db_path: "postgresql://app:***@db/test" },
    staleness: { is_stale: false, current_max_date: "2026-11-17", expected_date: "2026-11-17" },
    cost_coverage: { total_schemes: 25525, ter_official: 9850, ter_auto_synced: 9850, ter_legacy: 0, ter_unknown: 15675 },
    live_coverage: { live_schemes: 8849, listed_schemes: 25525, ter_official: 8788, riskometer: 8567, riskometer_as_of: "2026-11-16", riskometer_older: 20, unknown_plan: 90, unknown_option: 113, plan_confirmed: 8342, plan_unsourced: 417, plan_inferred: 0, option_confirmed: 8269, option_unsourced: 457, option_inferred: 10, nav_current: 8777, nav_expected_date: "2026-11-17" },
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
    ter_portal_url: "https://www.amfiindia.com/ter-of-mf-schemes",
    enable_sync_daemon: true,
    server_time: Date.now() / 1000,
  }) as unknown as AdminStatus;

const emptyAudit: AuditRun = { empty: true, run_id: null, run_at: null, trigger: null, elapsed_ms: null, summary: null, checks: [] };

const DAGSTER = "http://localhost:3001";

/** Shaped like /api/admin/nav-history: everything settled is stored, nothing running. */
const navHistory = (over: Partial<Extract<NavHistoryStatus, { available: true }>> = {}): NavHistoryStatus => ({
  available: true,
  first_day: "2006-04-01",
  settled_through: "2026-11-20",
  total_days: 7539,
  stored: 7539,
  fetching: 0,
  failed: 0,
  missing: 0,
  failed_ranges: [],
  missing_ranges: [],
  backfill: null,
  last_backfill: null,
  links: {
    partitions: `${DAGSTER}/assets/nav_history?view=partitions`,
    job: `${DAGSTER}/locations/myfinonce/jobs/nav_history_day`,
    backfills: `${DAGSTER}/overview/backfills`,
    runs: `${DAGSTER}/runs`,
  },
  ...over,
});

/** Shaped like /api/admin/ter-history: every settled month since Jun 2018 stored. */
const terHistory = (over: Partial<Extract<TerHistoryStatus, { available: true }>> = {}): TerHistoryStatus => ({
  available: true,
  first_month: "2018-06-01",
  settled_through: "2026-10-01",
  total_months: 101,
  stored: 101,
  fetching: 0,
  failed: 0,
  missing: 0,
  failed_ranges: [],
  missing_ranges: [],
  backfill: null,
  last_backfill: null,
  links: { partitions: `${DAGSTER}/assets/ter_history?view=partitions`, job: `${DAGSTER}/locations/myfinonce/jobs/ter_history_month` },
  ...over,
});

const runningBackfill = {
  id: "bkxmdqed",
  title: "NAV history: every missing day",
  status: "REQUESTED",
  started_at: ist(2026, 11, 23, 0, 52),
  finished_at: null,
  days: 4187,
  done: 300,
  running: 75,
  queued: 3812,
  failed: 0,
  url: `${DAGSTER}/runs/b/bkxmdqed`,
};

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
    admin.getNavHistory.mockResolvedValue(navHistory());
    admin.getTerHistory.mockResolvedValue(terHistory());
    admin.getNavSplits.mockResolvedValue({ events: [], counts: { applied: 0, review: 0, rejected: 0 } });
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
  const button = (label: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === label);
  const link = (label: string) => [...container.querySelectorAll("a")].find((a) => a.textContent === label || a.getAttribute("aria-label") === label);
  const fold = (id: string) => container.querySelector(`details#${id}`) as HTMLDetailsElement;
  const text = () => container.textContent ?? "";
  const dagsterOwns = () => {
    const moved = status();
    (moved as unknown as { schedule_owner: string; dagster_ui_url: string }).schedule_owner = "dagster";
    (moved as unknown as { dagster_ui_url: string }).dagster_ui_url = DAGSTER;
    return moved;
  };

  it("is one page, health first, with no tabs and no activity log", async () => {
    await render();
    expect(container.querySelector('[role="tab"]')).toBeNull();
    expect(text()).not.toContain("Activity Log");
    expect([...container.querySelectorAll("h2")].map((h) => h.textContent)).toEqual(["Jobs", "NAV history", "Unit splits", "Coverage of live schemes", "Data audit", "Settings"]);
    expect(text()).toContain("25,525 schemes from 66 fund houses");
  });

  it("lists every job once, with when it runs", async () => {
    await render();
    const rows = [...container.querySelectorAll("tbody tr")].map((r) => r.querySelector("td .font-semibold")?.textContent);
    expect(rows).toEqual(["Full refresh", "NAV sync", "TER sync", "Catch-up", "Performance table"]);
    expect(text()).toContain("10:30 and 23:30 daily");
    // A TER job at 00:20 no longer exists.
    expect(text()).not.toContain("00:20");
  });

  it("says when a scheduled run started late", async () => {
    await render();
    expect(text()).toContain("nightly, 00:05, started 9 h 55 min late");
  });

  it("folds the refresh's steps away until one needs a look, and the card opens them", async () => {
    await render();
    expect(fold("dm-steps").open).toBe(false);
    expect(fold("dm-steps").querySelector("summary")!.textContent).toContain("All 2 OK");
    const card = [...container.querySelectorAll("a")].find((a) => a.textContent?.includes("Last full refresh"))!;
    await act(async () => card.click());
    expect(fold("dm-steps").open).toBe(true);
  });

  it("opens the steps by itself when one failed", async () => {
    const failed = status();
    failed.sync_job.last.full = { ...failed.sync_job.last.full!, result: { nav: { ok: true, message: "Stored 56 new NAVs." }, ter: { ok: false, message: "Portal timed out." } } };
    failed.sync_job.last.ter = null;
    admin.getAdminStatus.mockResolvedValue(failed);
    await render();
    expect(fold("dm-steps").open).toBe(true);
    expect(text()).toContain("needs attention");
  });

  it("puts the audit after coverage, and folds the checks that pass", async () => {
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
    expect(text()).toContain("1 check failing");
    expect(text()).toContain("Zero NAV");
    expect(text()).not.toContain("Duplicate rows");
    await act(async () => button("Show the 2 checks that pass")!.click());
    expect(text()).toContain("Duplicate rows");
  });

  it("counts a plan or option as confirmed only with evidence, and says what the rest is", async () => {
    await render();
    expect(text()).toContain("94.3%"); // 8,342 of 8,849 plans with evidence
    expect(text()).toContain("Rest: 417 of unknown origin · 90 with no Direct/Regular");
    expect(text()).toContain("Rest: 457 of unknown origin · 10 from the name · 113 with no Growth/IDCW");
    expect(text()).toContain("(20 older)");
    expect(text()).not.toContain("99.0%");
  });

  it("says No errors, not All clear, while warnings are flagged", async () => {
    admin.getLatestAudit.mockResolvedValue({
      ...emptyAudit,
      empty: false,
      run_at: "2026-11-22T07:12:50+00:00",
      trigger: "manual",
      elapsed_ms: 3200,
      summary: { errors: 0, error_rows: 0, warnings: 3, infos: 4, check_failures: 0 },
      checks: [],
    });
    await render();
    expect(text()).toContain("No errors");
    expect(text()).toContain("3 warnings to look at");
    expect(text()).not.toContain("All clear");
  });

  it("keeps the settings folded until one needs a look", async () => {
    await render();
    expect(fold("dm-scheduler").open).toBe(false);
    expect(fold("dm-ter-history").open).toBe(false);
    expect(fold("dm-factor-proxies").open).toBe(false);
    // Each status line is readable while closed.
    expect(fold("dm-scheduler").querySelector("summary")!.textContent).toContain("The backend runs the scheduled syncs");
    expect(fold("dm-factor-proxies").querySelector("summary")!.textContent).toContain("Last NAVs: market fund 17 Nov 2026");
    expect(fold("dm-ter-history").querySelector("summary")!.textContent).toContain("101 of 101 months stored");
  });

  it("keeps the TER history in Dagster: months stored, and no backfill form of its own", async () => {
    await render();
    expect(text()).toContain("101 of 101 months stored, Jun 2018 to Oct 2026");
    expect((button("Fetch missing months") as HTMLButtonElement).disabled).toBe(true);
    expect(text()).not.toContain("Backfill since");
    expect(button("Stop backfill")).toBeUndefined();
    expect(link("Every month in Dagster ↗")!.getAttribute("href")).toBe(`${DAGSTER}/assets/ter_history?view=partitions`);
  });

  it("opens the TER history on a failed month, lists it, and fetches the missing months in Dagster", async () => {
    admin.getTerHistory.mockResolvedValue(
      terHistory({
        stored: 98,
        failed: 1,
        missing: 2,
        failed_ranges: [{ start: "2019-03-01", end: "2019-03-01", months: 1 }],
        missing_ranges: [{ start: "2025-11-01", end: "2025-12-01", months: 2 }],
      }),
    );
    admin.fillMissingTerHistory.mockResolvedValue({ success: true, months: 3, url: `${DAGSTER}/runs/b/terone`, message: "Fetching 3 months of TER history in Dagster." });
    token.value = "stored-earlier";
    await render();
    expect(fold("dm-ter-history").open).toBe(true);
    expect(fold("dm-ter-history").querySelector("summary")!.textContent).toContain("98 of 101 months stored, 1 failed, 2 missing");
    expect(text()).toContain("Mar 2019");
    expect(text()).toContain("Nov 2025 to Dec 2025 (2 months)");
    await act(async () => (button("Fetch the 3 missing months") as HTMLButtonElement).click());
    await settle();
    expect(admin.fillMissingTerHistory).toHaveBeenCalledTimes(1);
    expect(text()).toContain("Fetching 3 months of TER history in Dagster.");
  });

  it("shows a running TER-history backfill and does not start a second", async () => {
    admin.getTerHistory.mockResolvedValue(
      terHistory({ stored: 97, missing: 4, backfill: { ...runningBackfill, title: "TER history: 4 missing months", months: 4, done: 1, running: 1, queued: 2 } }),
    );
    token.value = "stored-earlier";
    await render();
    expect(fold("dm-ter-history").open).toBe(true);
    expect(fold("dm-ter-history").querySelector("summary")!.textContent).toContain("Backfill running: 1 of 4 months fetched");
    const fill = button("Fetch the 4 missing months") as HTMLButtonElement;
    expect(fill.disabled).toBe(true);
    expect(fill.title).toContain("already running");
  });

  it("says the NAV history is complete when every settled day is stored", async () => {
    await render();
    expect(text()).toContain("Complete");
    expect(text()).toContain("7,539 of 7,539 days stored, 1 Apr 2006 to 20 Nov 2026");
    expect((button("Fetch missing days") as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows the NAV history's running backfill from Dagster, and does not start a second", async () => {
    admin.getNavHistory.mockResolvedValue(navHistory({ stored: 3354, fetching: 4187, missing: 0, backfill: runningBackfill }));
    token.value = "stored-earlier";
    await render();
    expect(text()).toContain("Backfill: 300 of 4,187 days fetched");
    expect(text()).toContain("300 of 4,187 days fetched, 75 being fetched now, 3,812 queued");
    expect(link("Open it in Dagster")!.getAttribute("href")).toBe(`${DAGSTER}/runs/b/bkxmdqed`);
    const fill = button("Fetch missing days") as HTMLButtonElement;
    expect(fill.disabled).toBe(true);
    expect(fill.title).toContain("already running");
  });

  it("lists the days still missing and fetches them in Dagster", async () => {
    admin.getNavHistory.mockResolvedValue(
      navHistory({
        stored: 7536,
        failed: 1,
        missing: 2,
        failed_ranges: [{ start: "2018-10-06", end: "2018-10-06", days: 1 }],
        missing_ranges: [{ start: "2010-07-29", end: "2010-07-30", days: 2 }],
      }),
    );
    admin.fillMissingNavHistory.mockResolvedValue({ success: true, days: 3, url: `${DAGSTER}/runs/b/newone`, message: "Fetching 3 days in Dagster." });
    token.value = "stored-earlier";
    await render();
    expect(text()).toContain("6 Oct 2018");
    expect(text()).toContain("29 Jul 2010 to 30 Jul 2010 (2 days)");
    await act(async () => (button("Fetch the 3 missing days") as HTMLButtonElement).click());
    await settle();
    expect(admin.fillMissingNavHistory).toHaveBeenCalledTimes(1);
    expect(text()).toContain("Fetching 3 days in Dagster.");
    expect(link("Open the backfill in Dagster")!.getAttribute("href")).toBe(`${DAGSTER}/runs/b/newone`);
  });

  it("says so when Dagster does not answer, and still shows the rest", async () => {
    admin.getNavHistory.mockResolvedValue({ available: false, reason: "Dagster did not answer (connection refused)." });
    await render();
    expect(text()).toContain("Dagster down");
    expect(text()).toContain("Dagster did not answer, so which days are stored cannot be shown here");
    expect(text()).toContain("Full refresh");
  });

  it("starts a sync in Dagster once it owns the schedule, and links each job's runs", async () => {
    admin.getAdminStatus.mockResolvedValue(dagsterOwns());
    admin.triggerDailySync.mockResolvedValue({ success: true, message: "NAV sync started.", run_url: `${DAGSTER}/runs/abc` });
    token.value = "stored-earlier";
    await render();
    expect(text()).toContain("Scheduled by Dagster");
    expect(link("NAV sync: its runs in Dagster")!.getAttribute("href")).toBe(`${DAGSTER}/locations/myfinonce/jobs/nav_sync/runs`);
    await act(async () => (button("Sync NAVs") as HTMLButtonElement).click());
    await settle();
    expect(admin.triggerDailySync).toHaveBeenCalledTimes(1);
    expect(link("open the run")!.getAttribute("href")).toBe(`${DAGSTER}/runs/abc`);
  });

  it("links no Dagster runs while the backend runs the schedule, and moves it to Dagster", async () => {
    token.value = "stored-earlier";
    admin.setScheduleOwner.mockResolvedValue({ success: true, owner: "dagster" });
    await render();
    expect(text()).toContain("Scheduled by the backend");
    expect(link("NAV sync: its runs in Dagster")).toBeUndefined();
    await act(async () => (button("Move to Dagster") as HTMLButtonElement).click());
    await settle();
    expect(admin.setScheduleOwner).toHaveBeenLastCalledWith("dagster");
  });

  it("moves the schedule back to the backend", async () => {
    admin.getAdminStatus.mockResolvedValue(dagsterOwns());
    admin.setScheduleOwner.mockResolvedValue({ success: true, owner: "api" });
    token.value = "stored-earlier";
    await render();
    await act(async () => (button("Move back to the backend") as HTMLButtonElement).click());
    await settle();
    expect(admin.setScheduleOwner).toHaveBeenLastCalledWith("api");
  });

  it("names Dagster as where a running job runs", async () => {
    const running = dagsterOwns();
    running.sync_job = { ...running.sync_job, is_running: true, kind: "full", label: "Full refresh", trigger: "scheduled_00:05",
                         step: "Syncing today's NAVs", where: "dagster" };
    admin.getAdminStatus.mockResolvedValue(running);
    token.value = "stored-earlier";
    await render();
    expect(text()).toContain("is running (nightly, 00:05, in Dagster)");
    expect((button("Sync NAVs") as HTMLButtonElement).title).toContain("is running in Dagster");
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

  it("lists a split that needs a look first, with AMFI's NAVs either side, and records a decision", async () => {
    token.value = "stored-earlier";
    admin.getNavSplits.mockResolvedValue({
      events: [
        {
          scheme_code: 109515, scheme_name: "Escorts Fixed Maturity Plan - Institutional Growth", plan_type: "Regular", option_type: "Growth",
          split_date: "2015-06-17", prev_nav_date: "2009-08-12", prev_nav: 11.0627, nav: 22.1146, ratio: 1.999, nominal_factor: 2,
          status: "review", source: "auto", reason: "2135 days since the previous NAV: not one continuous series.", detected_at: null, decided_at: null,
        },
        {
          scheme_code: 103159, scheme_name: "Tata Ultra Short to Short Term Fund", plan_type: "Regular", option_type: "Growth",
          split_date: "2012-07-03", prev_nav_date: "2012-06-29", prev_nav: 16.461, nav: 1647.7584, ratio: 100.1007, nominal_factor: 100,
          status: "applied", source: "auto", reason: null, detected_at: null, decided_at: null,
        },
      ],
      counts: { applied: 1, review: 1, rejected: 0 },
    });
    admin.decideNavSplit.mockResolvedValue({ success: true, message: "Split for 109515 on 2015-06-17 marked rejected." });
    await render();
    expect(text()).toContain("1 need a look");
    expect(text()).toContain("2135 days since the previous NAV");
    expect(text()).toContain("×100.101");
    expect(text()).toContain("Decided: 1 applied, 0 rejected");
    await act(async () => button("Reject")!.click());
    await settle();
    expect(admin.decideNavSplit.mock.calls[0][0]).toEqual({ scheme_code: 109515, split_date: "2015-06-17", status: "rejected" });
    expect(text()).toContain("marked rejected");
  });
});
