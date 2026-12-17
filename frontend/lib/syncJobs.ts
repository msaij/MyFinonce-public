/** Wording for the AMFI sync jobs, shared by the top bar and Data Management. */

import type { SyncJobKind, SyncJobRecord } from "@/lib/api/admin";

const TRIGGERS: Record<string, string> = {
  manual: "started by you",
  "scheduled_00:05": "nightly, 00:05",
  "scheduled_10:30": "morning, 10:30",
  "scheduled_23:30": "evening, 23:30",
  heartbeat: "hourly catch-up",
  startup: "on startup",
  catchup: "catch-up",
};

/** "scheduled_00:05" -> "nightly, 00:05"; unknown triggers are shown as they are. */
export function triggerText(trigger: string | null | undefined): string {
  if (!trigger) return "";
  return TRIGGERS[trigger] ?? trigger;
}

/** "3 min 20 s" / "45 s". */
export function durationText(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "";
  const s = Math.max(0, Math.round(seconds));
  const m = Math.floor(s / 60);
  // A backfill runs for hours: "5 h 12 min", not "312 min 5 s".
  if (m >= 60) return `${Math.floor(m / 60)} h ${m % 60} min`;
  return m ? `${m} min ${s % 60} s` : `${s} s`;
}

/** The TER sync's download step, as the backend names it (TER_STEP in backend/app/sync/jobs.py). Pages take up
 *  data that landed before it while a TER sync is still on this step; should the two names
 *  ever drift apart, they only go back to waiting for the job's end. */
export const TER_DOWNLOAD_STEP = "Syncing official TER";

/** "Syncing today's NAVs 3 s · Syncing official TER 16 min 50 s": where a job's time went. */
export function stepTimesText(steps: { step: string; seconds: number }[] | null | undefined): string {
  return (steps ?? []).map((s) => `${s.step} ${durationText(s.seconds)}`).join(" · ");
}

const IST_OFFSET_MS = 330 * 60_000;

/** The daemon's fixed runs, in IST: the full refresh at 00:05 and the NAV sync at 10:30 and
 *  23:30. The hourly catch-up is not listed; it only acts when one of these was missed. */
const SCHEDULE: { hour: number; minute: number; kind: "full" | "nav"; label: string }[] = [
  { hour: 0, minute: 5, kind: "full", label: "Full refresh" },
  { hour: 10, minute: 30, kind: "nav", label: "NAV sync" },
  { hour: 23, minute: 30, kind: "nav", label: "NAV sync" },
];

/** The next scheduled run after `nowMs`, computed in IST whatever the browser's zone. */
export function nextScheduledRun(nowMs: number): { kind: "full" | "nav"; label: string; at: number } {
  const ist = new Date(nowMs + IST_OFFSET_MS);
  const dayStartUtc = Date.UTC(ist.getUTCFullYear(), ist.getUTCMonth(), ist.getUTCDate()) - IST_OFFSET_MS;
  const candidates = [0, 1].flatMap((d) =>
    SCHEDULE.map((s) => ({ kind: s.kind, label: s.label, at: dayStartUtc + d * 86_400_000 + (s.hour * 60 + s.minute) * 60_000 })),
  );
  const next = candidates.filter((c) => c.at > nowMs).sort((a, b) => a.at - b.at)[0];
  return { ...next, at: next.at / 1000 };
}

/** How long after its slot a scheduled run may start and still count as on time: the
 *  daemon checks every 30 s, and a run can queue briefly behind another job. */
const LATE_AFTER_MIN = 10;

/** "started 9 h 55 min late" for a scheduled run that began well after its slot, or "".
 *  A run is late when the PC was asleep or off at that time: the daemon runs the missed
 *  job as soon as it wakes, still labelled "nightly, 00:05" -- the 18 Nov refresh started
 *  at 10:00 IST, and nothing on the page said so. */
export function lateText(r: Pick<SyncJobRecord, "trigger" | "started_at"> | null | undefined): string {
  const m = /^scheduled_(\d{2}):(\d{2})$/.exec(r?.trigger ?? "");
  if (!m || r?.started_at == null || !Number.isFinite(r.started_at)) return "";
  const startedIst = r.started_at * 1000 + IST_OFFSET_MS;
  // The latest occurrence of the slot at or before the start, so a 23:30 run that began
  // just after midnight is measured from the evening before.
  let slot = startedIst - (startedIst % 86_400_000) + (Number(m[1]) * 60 + Number(m[2])) * 60_000;
  if (slot > startedIst) slot -= 86_400_000;
  const mins = Math.round((startedIst - slot) / 60_000);
  if (mins < LATE_AFTER_MIN) return "";
  const h = Math.floor(mins / 60);
  return `started ${h ? `${h} h ${mins % 60} min` : `${mins} min`} late`;
}

/** "in 3 h 20 min" / "in 12 min". */
export function untilText(epochSeconds: number, nowMs: number): string {
  const mins = Math.max(0, Math.round((epochSeconds * 1000 - nowMs) / 60_000));
  const h = Math.floor(mins / 60);
  return h ? `in ${h} h ${mins % 60} min` : `in ${mins} min`;
}

export type RefreshStepKey = "nav" | "restatement" | "splits" | "resolve" | "ter" | "rebuild" | "index" | "audit";

export interface RefreshStep {
  key: RefreshStepKey;
  name: string;
  ok: boolean;
  text: string;
  /** Set when a later single-source run replaced this step's figures; `text` and `ok`
   *  are then that run's, and `own` is what the full refresh itself reported. */
  newer?: SyncJobRecord;
  own?: string;
  /** The step ran as its own job after the refresh (TER, since it left the chain), so
   *  `newer` is that run rather than one that replaced the refresh's own figures. */
  followed?: boolean;
}

type Step = Record<string, unknown> | undefined;
type LastRuns = Partial<Record<SyncJobKind, SyncJobRecord | null>> | null | undefined;
/** A count, or "-" when the record has none: records written by older code lack newer
 *  fields, and showing those as "0 funds in AMFI's feed" stated a fact nobody measured. */
const n = (v: unknown) => (typeof v === "number" ? v.toLocaleString("en-IN") : "-");

/** The jobs that redo one step of the full refresh on their own: the 23:30 NAV sync and a
 *  catch-up both download the day's NAVs, and a TER sync runs on every backend start. */
const SAME_STEP: Record<"nav" | "ter", SyncJobKind[]> = { nav: ["nav", "catchup"], ter: ["ter"] };

const JOB_NAMES: Record<SyncJobKind, string> = { full: "full refresh", nav: "NAV sync", ter: "TER sync", catchup: "catch-up" };

/** The latest single-source run of `step` that finished after the last full refresh, if any.
 *  Without this the page kept showing a refresh's "9 of 124 TER pages missing" hours after a
 *  startup TER sync had fetched every page. */
export function newerRun(last: LastRuns, step: "nav" | "ter"): SyncJobRecord | null {
  const after = last?.full?.finished_at ?? 0;
  let best: SyncJobRecord | null = null;
  for (const kind of SAME_STEP[step]) {
    const r = last?.[kind];
    if (r && r.finished_at > after && (!best || r.finished_at > best.finished_at)) best = r;
  }
  return best;
}

/** "TER sync, 09 Nov, 08:41 IST, on startup" -- which run a superseding figure came from. */
export function runLabel(r: SyncJobRecord): string {
  const why = triggerText(r.trigger);
  return `${JOB_NAMES[r.kind] ?? r.kind}, ${whenText(r.finished_at)}${why ? `, ${why}` : ""}`;
}

/** A full refresh's result, step by step. The run itself counts as ok when its NAVs landed,
 *  so a failed enrichment (plan/option, riskometer, AUM) only shows up here. Pass `last`
 *  (every job's last run) and the NAV and TER steps show a later NAV/TER sync's outcome
 *  instead of the refresh's own, which that sync has replaced. */
export function refreshSteps(result: Record<string, unknown> | null | undefined, last?: LastRuns): RefreshStep[] {
  if (!result) return [];
  const step = (key: string) => result[key] as Step;
  const reason = (s: Step) => String(s?.reason ?? s?.message ?? "failed");
  const out: RefreshStep[] = [];
  const withNewer = (s: RefreshStep, kind: "nav" | "ter"): RefreshStep => {
    const newer = newerRun(last, kind);
    return newer ? { ...s, ok: newer.ok, text: newer.message || (newer.ok ? "done" : "failed"), newer, own: s.text } : s;
  };
  const nav = step("nav");
  if (nav) out.push(withNewer({ key: "nav", name: "NAV download", ok: !!nav.ok, text: String(nav.message ?? "") }, "nav"));
  const rs = step("restatement");
  if (rs) {
    // The re-check reports ok once any week of the window arrived; the weeks that did not
    // were not checked at all, so they are a problem to show, not a footnote to drop.
    const missed = Array.isArray(rs.failed_ranges) ? (rs.failed_ranges as string[]) : [];
    out.push({
      key: "restatement",
      name: "Restated-NAV check",
      ok: !!rs.ok && missed.length === 0,
      text: rs.ok
        ? `${n(rs.checked)} NAVs over ${n(rs.window_days)} days re-checked: ${n(rs.restated)} restated, ${n(rs.gap_filled)} gaps filled` +
          (missed.length ? `; could not fetch ${missed.join(", ")}` : "")
        : reason(rs),
    });
  }
  const sp = step("splits");
  if (sp)
    out.push({
      key: "splits",
      name: "Unit splits",
      ok: !!sp.ok,
      text: sp.ok
        ? `${n(sp.applied)} recorded${sp.review ? `, ${n(sp.review)} for review` : ""}${sp.scope ? ` (scanned ${String(sp.scope)})` : ""}`
        : reason(sp),
    });
  const rv = step("resolve");
  if (rv)
    out.push({
      key: "resolve",
      name: "Plan/option, riskometer & AUM",
      ok: !!rv.ok,
      text: rv.ok
        ? `${n(rv.funds_in_feed)} funds in AMFI's feed · ${n(rv.resolved)} schemes matched · ${n(rv.plan_changed)} plan and ${n(rv.option_changed)} option labels corrected · ${n(rv.riskometer_changed)} riskometers changed` +
          (typeof rv.plan_conflicts === "number" && rv.plan_conflicts > 0
            ? ` · ${n(rv.plan_conflicts)} plan${rv.plan_conflicts === 1 ? "" : "s"} left as AMFI states them though the NAVs disagree`
            : "") +
          (rv.snapshot_refused ? ` · AUM snapshot not replaced: ${String(rv.snapshot_refused)}` : "")
        : reason(rv),
    });
  const ter = step("ter");
  if (ter) out.push(withNewer({ key: "ter", name: "Official TER", ok: !!ter.ok, text: String(ter.message ?? "") }, "ter"));
  const rb = step("rebuild");
  if (rb && !rb.ok) out.push({ key: "rebuild", name: "Performance-table rebuild", ok: false, text: reason(rb) });
  const ix = step("index");
  if (ix)
    out.push({
      key: "index",
      name: "Asset-class index",
      ok: !!ix.ok,
      text: ix.ok ? `${n(ix.rows)} daily levels rebuilt, ${String(ix.scope ?? "")}` : reason(ix),
    });
  const audit = step("audit");
  if (audit) {
    const s = audit.summary as Record<string, number> | undefined;
    out.push({
      key: "audit",
      name: "Data audit",
      ok: !!audit.ok && !(s?.errors ?? 0),
      text: audit.ok
        ? `${n(s?.errors)} error check${s?.errors === 1 ? "" : "s"} failing (${n(s?.error_rows)} rows) · ${n(s?.warnings)} warning${s?.warnings === 1 ? "" : "s"}`
        : reason(audit),
    });
  }
  if (!ter) {
    // A refresh since TER left the chain: it runs as its own job straight after.
    const followed = newerRun(last, "ter");
    if (followed)
      out.push({ key: "ter", name: "Official TER", ok: followed.ok, text: followed.message || (followed.ok ? "done" : "failed"), newer: followed, followed: true });
  }
  return out;
}

/** Epoch seconds -> "28 Sep, 00:09 IST". Always IST, and labelled: the schedule is stated in
 *  IST, and a job time read in some other zone without saying so is an audit-trail error. */
export function whenText(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return "-";
  const text = new Date(epochSeconds * 1000).toLocaleString("en-GB", {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata",
  });
  return `${text} IST`;
}

/** Minutes without progress after which a running job or backfill is shown as stalled.
 *  A healthy step moves far sooner; the slowest legitimate wait is a 15-minute full split
 *  scan by another writer, which this surfaces rather than hides. */
export const STALL_MINUTES = 10;

/** "no progress for 23 min", or "" while the work is still moving. A download that trickled
 *  in, or a write waiting behind another writer, used to show only as "running" for good. */
export function stalledText(sinceEpoch: number | null | undefined, nowMs: number, minutes = STALL_MINUTES): string {
  if (!sinceEpoch) return "";
  const idle = Math.floor((nowMs / 1000 - sinceEpoch) / 60);
  return idle >= minutes ? `no progress for ${idle} min` : "";
}

/** The server clock's lead over the browser's, from one /status answer: the server's time
 *  when it answered, against the browser's time when the answer arrived. */
export function serverClockOffsetMs(serverTime: number | null | undefined, receivedAtMs: number): number {
  return serverTime && receivedAtMs ? serverTime * 1000 - receivedAtMs : 0;
}

/** A warning when the server's clock is off from this browser's by more than `toleranceMin`.
 *  Docker Desktop's VM clock can drift while the computer sleeps, and the schedule (00:05,
 *  23:30) follows the server's clock, so a drift moves the real time those runs happen. */
export function clockSkewText(offsetMs: number, toleranceMin = 2): string {
  // Compared before rounding: 90 s rounds to "2 min" and must not cross a 2-minute tolerance.
  if (Math.abs(offsetMs) < toleranceMin * 60_000) return "";
  const minutes = Math.round(Math.abs(offsetMs) / 60_000);
  const which = offsetMs < 0 ? "behind" : "ahead of";
  return (
    `The server's clock is ${minutes} min ${which} this browser's. Times on this page follow the server, ` +
    `and so do the scheduled runs. Docker Desktop's clock can drift while the computer sleeps; restarting Docker Desktop usually resets it.`
  );
}

/** "running 3 min 20 s", for a job still in progress. */
export function runningForText(startedAt: number | null | undefined, nowMs: number): string {
  if (!startedAt) return "";
  return `running ${durationText(nowMs / 1000 - startedAt)}`;
}
