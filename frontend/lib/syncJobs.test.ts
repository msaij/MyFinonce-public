import { describe, expect, it } from "vitest";

import type { SyncJobKind, SyncJobRecord } from "@/lib/api/admin";

import { clockSkewText, durationText, lateText, newerRun, nextScheduledRun, serverClockOffsetMs, stalledText, stepTimesText, refreshSteps, runLabel, runningForText, triggerText, untilText, whenText } from "./syncJobs";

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
  it("is the morning NAV sync before 10:30", () => {
    const next = nextScheduledRun(ist(2026, 9, 30, 9, 0) * 1000);
    expect(next.kind).toBe("nav");
    expect(next.at).toBe(ist(2026, 9, 30, 10, 30));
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
    splits: { ok: false, reason: "canceling statement due to statement timeout", applied: 0, review: 0 },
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

  it("says when the AUM snapshot was kept rather than replaced", () => {
    const [rv] = refreshSteps({
      resolve: { ok: true, funds_in_feed: 1200, resolved: 4000, plan_changed: 0, option_changed: 0, riskometer_changed: 0,
                 snapshot_refused: "the new fund snapshot has 1,200 funds against 2,100 stored" },
    });
    expect(rv.text).toContain("AUM snapshot not replaced: the new fund snapshot has 1,200 funds against 2,100 stored");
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

  it("name the scope the split scan covered, and any split left for review", () => {
    const steps = refreshSteps({ splits: { ok: true, applied: 0, review: 0, scope: "since 2026-09-10" } });
    expect(steps[0].text).toBe("0 recorded (scanned since 2026-09-10)");
    const withReview = refreshSteps({ splits: { ok: true, applied: 1, review: 2, scope: "full history" } });
    expect(withReview[0].text).toBe("1 recorded, 2 for review (scanned full history)");
  });

  it("show the asset-class index's rebuild, and a failed one as failed", () => {
    const ok = refreshSteps({ index: { ok: true, rows: 5134, seconds: 4.4, scope: "from 2026-09-01" } });
    expect(ok.map((s) => [s.key, s.ok, s.text])).toEqual([["index", true, "5,134 daily levels rebuilt, from 2026-09-01"]]);
    const failed = refreshSteps({ index: { ok: false, reason: "statement timeout" } });
    expect(failed.map((s) => [s.key, s.ok, s.text])).toEqual([["index", false, "statement timeout"]]);
  });
});

describe("where a job's time went", () => {
  it("lists each step with its duration, in order", () => {
    expect(
      stepTimesText([
        { step: "Syncing today's NAVs", seconds: 3.2 },
        { step: "Syncing official TER", seconds: 1010 },
      ]),
    ).toBe("Syncing today's NAVs 3 s · Syncing official TER 16 min 50 s");
  });

  it("says nothing for a record kept before step times were", () => {
    expect(stepTimesText(undefined)).toBe("");
  });
});

describe("TER after the chain", () => {
  // Since 21 Nov 2026 a full refresh holds no TER step: TER runs as its own job straight after.
  const at = (h: number, m: number) => ist(2026, 11, 22, h, m);
  const job = (kind: SyncJobKind, finishedAt: number, message: string, ok = true): SyncJobRecord => ({
    kind, trigger: "scheduled_00:05", ok, message,
    started_at: finishedAt - 60, finished_at: finishedAt, elapsed_seconds: 60, result: null,
  });
  const result = { ok: true, nav: { ok: true, message: "Stored 812 NAVs" }, audit: { ok: true, summary: { errors: 0, error_rows: 0, warnings: 2 } } };

  it("lists the TER sync that followed, last", () => {
    const steps = refreshSteps(result, { full: job("full", at(0, 7), "chain"), ter: job("ter", at(0, 24), "Matched 8,947 schemes") });
    const last = steps[steps.length - 1];
    expect([last.key, last.text, last.followed]).toEqual(["ter", "Matched 8,947 schemes", true]);
    expect(last.own).toBeUndefined();
  });

  it("lists no TER step while it has not run since the refresh", () => {
    const steps = refreshSteps(result, { full: job("full", at(0, 7), "chain"), ter: job("ter", at(0, 2), "yesterday's") });
    expect(steps.some((s) => s.key === "ter")).toBe(false);
  });
});

describe("durations", () => {
  it("states hours for long runs instead of hundreds of minutes", () => {
    expect(durationText(312 * 60 + 5)).toBe("5 h 12 min");
    expect(durationText(59 * 60 + 5)).toBe("59 min 5 s");
  });
});
