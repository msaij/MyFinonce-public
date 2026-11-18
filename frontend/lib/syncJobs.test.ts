import { describe, expect, it } from "vitest";

import type { SyncJobKind, SyncJobRecord } from "@/lib/api/admin";

import { backfillEndBanner, clockSkewText, durationText, lateText, newerRun, nextScheduledRun, serverClockOffsetMs, stalledText, refreshSteps, runLabel, runningForText, triggerText, untilText, whenText } from "./syncJobs";

// Uses `ist` (epoch seconds of an IST wall-clock time), declared below; the calls run
// inside `it`, after the module has finished loading.
describe("a scheduled run that started late", () => {
  it("says how late, measured from its slot", () => {
    // The 18 Nov 2026 refresh: due 00:05, started 10:00 when the PC woke.
    expect(lateText({ trigger: "scheduled_00:05", started_at: ist(2026, 11, 18, 10, 0) })).toBe("started 9 h 55 min late");
  });
  it("is quiet for a run that started on time, or within a few minutes", () => {
    expect(lateText({ trigger: "scheduled_00:05", started_at: ist(2026, 11, 18, 0, 5) })).toBe("");
    expect(lateText({ trigger: "scheduled_23:30", started_at: ist(2026, 11, 17, 23, 39) })).toBe("");
  });
  it("measures a 23:30 run that began after midnight from the evening before", () => {
    expect(lateText({ trigger: "scheduled_23:30", started_at: ist(2026, 11, 18, 0, 10) })).toBe("started 40 min late");
  });
  it("says nothing for runs that have no slot", () => {
    expect(lateText({ trigger: "manual", started_at: ist(2026, 11, 18, 10, 0) })).toBe("");
    expect(lateText({ trigger: "heartbeat", started_at: ist(2026, 11, 18, 10, 0) })).toBe("");
    expect(lateText(null)).toBe("");
  });
});

// 2026-09-29 15:00 IST = 09:30 UTC.
const IST_1500 = Date.UTC(2026, 8, 29, 9, 30);
const ist = (y: number, mo: number, d: number, h: number, mi: number) => Date.UTC(y, mo - 1, d, h, mi) / 1000 - 330 * 60;

describe("sync job wording", () => {
  it("names each trigger the way a person would", () => {
    expect(triggerText("scheduled_00:05")).toBe("nightly, 00:05");
    expect(triggerText("heartbeat")).toBe("hourly catch-up");
    expect(triggerText("manual")).toBe("started by you");
    expect(triggerText("something_new")).toBe("something_new");
    expect(triggerText(null)).toBe("");
  });
  it("gives durations in minutes and seconds", () => {
    expect(durationText(218.4)).toBe("3 min 38 s");
    expect(durationText(45)).toBe("45 s");
    expect(durationText(null)).toBe("");
  });
});

describe("next scheduled run, in IST", () => {
  it("is the evening NAV sync during the day", () => {
    const next = nextScheduledRun(IST_1500);
    expect(next.kind).toBe("nav");
    expect(next.at).toBe(ist(2026, 9, 29, 23, 30));
    expect(untilText(next.at, IST_1500)).toBe("in 8 h 30 min");
  });
  it("is the next night's full refresh once the evening sync has passed", () => {
    const next = nextScheduledRun(ist(2026, 9, 29, 23, 45) * 1000);
    expect(next.kind).toBe("full");
    expect(next.at).toBe(ist(2026, 9, 30, 0, 5));
  });
  it("is the full refresh just after midnight IST", () => {
    const next = nextScheduledRun(ist(2026, 9, 30, 0, 1) * 1000);
    expect(next.kind).toBe("full");
    expect(next.at).toBe(ist(2026, 9, 30, 0, 5));
  });
});

describe("full refresh steps", () => {
  it("shows a failed enrichment even when the run as a whole succeeded", () => {
    const steps = refreshSteps({
      ok: true,
      nav: { ok: true, message: "Synced 14,406 NAV records" },
      resolve: { ok: false, reason: "AMFI fund-performance feed returned no rows." },
      audit: { ok: true, summary: { errors: 1, error_rows: 160, warnings: 3 } },
    });
    expect(steps.map((s) => [s.name, s.ok])).toEqual([
      ["NAV download", true],
      ["Plan/option, riskometer & AUM", false],
      ["Data audit", false],
    ]);
    expect(steps[1].text).toBe("AMFI fund-performance feed returned no rows.");
    expect(steps[2].text).toContain("160 rows");
  });
  it("is empty without a result", () => {
    expect(refreshSteps(null)).toEqual([]);
  });
});

describe("a later NAV or TER sync replaces the refresh's own step", () => {
  // The 09 Nov 2026 case: the 00:05 refresh lost 9 TER pages; a startup TER sync at 08:41
  // fetched them all, and the page kept showing the refresh's "incomplete" warning.
  const run = (kind: SyncJobKind, finishedAt: number, message: string, ok = true): SyncJobRecord => ({
    kind, trigger: kind === "ter" ? "startup" : "scheduled_23:30", ok, message,
    started_at: finishedAt - 60, finished_at: finishedAt, elapsed_seconds: 60, result: null,
  });
  const fullAt = ist(2026, 11, 9, 0, 10);
  const result = {
    ok: true,
    nav: { ok: true, message: "No new NAVs" },
    splits: { ok: false, reason: "canceling statement due to statement timeout", rows_adjusted: 0 },
    ter: { ok: true, message: "Matched 7,993 schemes. 9 of 124 pages could not be fetched" },
  };
  const full = run("full", fullAt, "refresh");

  it("shows the newer TER sync's outcome and keeps the refresh's own", () => {
    const ter = run("ter", ist(2026, 11, 9, 8, 41), "Matched 8,501 schemes");
    const steps = refreshSteps(result, { full, ter, nav: run("nav", ist(2026, 11, 8, 23, 30), "evening") });
    const t = steps.find((s) => s.key === "ter")!;
    expect(t.text).toBe("Matched 8,501 schemes");
    expect(t.own).toContain("9 of 124 pages");
    expect(runLabel(t.newer!)).toBe("TER sync, 09 Nov, 08:41 IST, on startup");
    // The 23:30 NAV sync ran before this refresh, so the refresh's NAV step still stands.
    expect(steps.find((s) => s.key === "nav")!.newer).toBeUndefined();
  });

  it("takes a failure from the newer run too", () => {
    const steps = refreshSteps(result, { full, ter: run("ter", fullAt + 3600, "portal down", false) });
    expect(steps.find((s) => s.key === "ter")!.ok).toBe(false);
  });

  it("counts a catch-up as a newer NAV download, picking the latest", () => {
    const last = { full, nav: run("nav", fullAt + 100, "nav"), catchup: run("catchup", fullAt + 200, "catch-up") };
    expect(newerRun(last, "nav")?.kind).toBe("catchup");
    expect(newerRun({ full }, "nav")).toBeNull();
    expect(newerRun(null, "ter")).toBeNull();
  });

  it("shows a re-check that missed part of its window as a problem", () => {
    const [rs] = refreshSteps({
      restatement: { ok: true, checked: 10, window_days: 30, restated: 0, gap_filled: 0, failed_ranges: ["2026-11-07..2026-11-09"] },
    });
    expect(rs.ok).toBe(false);
    expect(rs.text).toContain("could not fetch 2026-11-07..2026-11-09");
  });

  it("says '-' for a count an older record never had, not 0", () => {
    const [rv] = refreshSteps({ resolve: { ok: true, resolved: 4667, plan_changed: 0, option_changed: 0 } });
    expect(rv.text).toContain("- funds in AMFI's feed");
    expect(rv.text).toContain("0 plan and 0 option labels corrected");
  });

  it("names plans left as AMFI states them, and a failed rebuild", () => {
    const steps = refreshSteps({
      resolve: { ok: true, funds_in_feed: 2103, resolved: 4667, plan_changed: 0, option_changed: 0, riskometer_changed: 0, plan_conflicts: 68 },
      rebuild: { ok: false, reason: "disk full" },
    });
    expect(steps[0].text).toContain("68 plans left as AMFI states them");
    expect(steps[1]).toMatchObject({ key: "rebuild", ok: false, text: "disk full" });
  });

  it("keys every step, so a failed split repair can be found", () => {
    const steps = refreshSteps(result);
    expect(steps.map((s) => [s.key, s.ok])).toEqual([["nav", true], ["splits", false], ["ter", true]]);
  });
});

describe("stalled work and clock drift", () => {
  const nowMs = Date.UTC(2026, 10, 9, 5, 0);
  const minsAgo = (m: number) => nowMs / 1000 - m * 60;

  it("calls work stalled only after ten minutes without progress", () => {
    expect(stalledText(minsAgo(9), nowMs)).toBe("");
    expect(stalledText(minsAgo(23), nowMs)).toBe("no progress for 23 min");
    expect(stalledText(null, nowMs)).toBe("");
  });

  it("measures the server's clock against the browser's", () => {
    expect(serverClockOffsetMs(nowMs / 1000 - 300, nowMs)).toBe(-300_000);
    expect(serverClockOffsetMs(undefined, nowMs)).toBe(0);
  });

  it("warns only when the clocks are minutes apart", () => {
    expect(clockSkewText(-90_000)).toBe("");
    expect(clockSkewText(-300_000)).toMatch(/^The server's clock is 5 min behind this browser's\./);
    expect(clockSkewText(180_000)).toContain("3 min ahead of this browser's");
  });
});

describe("how a finished backfill is described", () => {
  const at = ist(2026, 11, 9, 2, 0);

  it("only says completed when it was", () => {
    expect(backfillEndBanner("nav", { outcome: "completed", finished_at: at, records_added: 1200 })).toEqual({
      level: "info", text: "Backfill completed at 09 Nov, 02:00 IST. Stored 1,200 NAVs.",
    });
    expect(backfillEndBanner("nav", { outcome: "stopped", finished_at: at, records_added: 0 })?.level).toBe("warning");
  });

  it("shows what failed and the last error", () => {
    const b = backfillEndBanner("nav", {
      outcome: "failed", finished_at: at, records_added: 5, failed_chunks: 2, last_error: "chunk download failed",
      splits_error: "statement timeout",
    })!;
    expect(b.level).toBe("warning");
    expect(b.text).toContain("2 chunks failed and will be retried");
    expect(b.text).toContain("The closing unit-split repair failed: statement timeout");
    expect(b.text).toContain("Last error: chunk download failed");
    expect(backfillEndBanner("ter", { outcome: "aborted", finished_at: at, last_error: "db down" })).toEqual({
      level: "danger", text: "TER backfill aborted at 09 Nov, 02:00 IST. Stored 0 TER records. Last error: db down",
    });
  });

  it("flags months stored with pages missing", () => {
    const b = backfillEndBanner("ter", { outcome: "completed", finished_at: at, records_added: 10, partial_months: 1 })!;
    expect(b.level).toBe("warning");
    expect(b.text).toContain("1 month was missing a few pages");
  });

  it("reads neutrally for a backend that predates outcomes, and says nothing before any run", () => {
    expect(backfillEndBanner("nav", { finished_at: at, records_added: 3 })?.text).toBe("Backfill ended at 09 Nov, 02:00 IST. Stored 3 NAVs.");
    expect(backfillEndBanner("nav", { finished_at: null })).toBeNull();
  });
});

describe("job times", () => {
  it("are shown in IST and labelled, whatever the browser's zone", () => {
    expect(whenText(Date.UTC(2026, 10, 8, 18, 35) / 1000)).toBe("09 Nov, 00:05 IST");
    expect(whenText(null)).toBe("-");
  });

  it("say how long a running job has been going", () => {
    const started = Date.UTC(2026, 10, 8, 18, 35) / 1000;
    expect(runningForText(started, (started + 200) * 1000)).toBe("running 3 min 20 s");
    expect(runningForText(null, 0)).toBe("");
  });

  it("name the scope the split repair scanned", () => {
    const steps = refreshSteps({ splits: { ok: true, rows_adjusted: 0, scope: "since 2026-09-10" } });
    expect(steps[0].text).toBe("0 rows adjusted (scanned since 2026-09-10)");
  });
});
