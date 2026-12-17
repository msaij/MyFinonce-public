"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { FactorProxyEditor } from "@/components/admin/FactorProxyEditor";
import { AppShell } from "@/components/layout/AppShell";
import { StatCard } from "@/components/shared/StatCard";
import { Banner } from "@/components/shared/Banner";
import { StatusPill } from "@/components/layout/StatusPill";
import { formatDate, formatDateTimeIst } from "@/lib/format";
import { ApiError, clearAdminToken, getAdminToken, setAdminToken } from "@/lib/api/client";
import { getMetaStatus, getDataQuality } from "@/lib/api/meta";
import {
  getAdminStatus,
  runFullRefresh,
  triggerDailySync,
  triggerTerSync,
  recomputeSummary,
  setScheduleOwner,
  getNavHistory,
  fillMissingNavHistory,
  getTerHistory,
  fillMissingTerHistory,
  getNavSplits,
  decideNavSplit,
  getLatestAudit,
  runAudit,
  type AdminStatus,
  type NavHistoryStatus,
  type TerHistoryStatus,
  type NavSplits,
  type NavSplitEvent,
  type SyncStarted,
  type ScheduleOwner,
  type AuditCheck,
  type SyncJobKind,
  type SyncJobStatus,
} from "@/lib/api/admin";
import {
  clockSkewText,
  durationText,
  lateText,
  nextScheduledRun,
  refreshSteps,
  serverClockOffsetMs,
  stalledText,
  stepTimesText,
  runLabel,
  runningForText,
  triggerText,
  untilText,
  whenText,
  type RefreshStep,
} from "@/lib/syncJobs";

/*
 * Data Management: is the data healthy, and what keeps it so. One page, top to bottom:
 * health at a glance, the jobs (each with its last run and a Run button), the NAV history,
 * coverage, the data audit, then the settings that are rarely touched.
 *
 * Dagster runs the jobs, so what it already shows well stays there and is linked, not
 * repeated: run logs, the run timeline, each run's ops. This page keeps what only the app
 * knows: whether the data is current and correct, each job's outcome in plain words, and the
 * full refresh's steps (the run counts as a success once its NAVs land, so a failed later
 * step shows only here).
 */

/** "2018-10-06" as "6 Oct 2018". */
const dayText = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

/** A run of days as "6 Oct 2018 to 2 Jan 2019 (89 days)", or one day alone. */
const dayRangeText = (r: { start: string; end: string; days: number }) =>
  r.days === 1 ? dayText(r.start) : `${dayText(r.start)} to ${dayText(r.end)} (${r.days.toLocaleString("en-IN")} days)`;

/** "2018-06-01" as "Jun 2018". */
const monthText = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-GB", { month: "short", year: "numeric", timeZone: "UTC" });

/** A run of months as "Jun 2018 to Dec 2019 (19 months)", or one month alone. */
const monthRangeText = (r: { start: string; end: string; months: number }) =>
  r.months === 1 ? monthText(r.start) : `${monthText(r.start)} to ${monthText(r.end)} (${r.months.toLocaleString("en-IN")} months)`;

const n = (v: number) => v.toLocaleString("en-IN");
const pct = (part: number, whole: number) => `${((part / Math.max(1, whole)) * 100).toFixed(1)}%`;

/** The Dagster run a sync button started, if it did: kept until that run has reported here. */
const startedFrom = (m: { isSuccess: boolean; data?: SyncStarted; submittedAt: number }) =>
  m.isSuccess && m.data?.run_url ? { url: m.data.run_url, at: m.submittedAt } : undefined;

/** "Unauthorized" on its own leaves the reader stuck: the token box is right there at the
 *  top of this page, and the value lives in the .env file beside docker-compose.yml. Say so. */
function adminErrorText(error: unknown): string {
  const err = error as ApiError;
  if (err?.status === 401) {
    return "Unauthorized: paste the admin token in the box at the top of this page and click Store token, then try again. It is ADMIN_TOKEN in the .env file beside docker-compose.yml, and it is remembered for this browser tab only.";
  }
  return err?.message ?? String(error);
}

/** Whether a sync job is writing right now (the NAV and TER histories, which Dagster fetches,
 *  are polled on their own). The page polls fast only then. */
function anythingRunning(s: AdminStatus | undefined): boolean {
  return !!s?.sync_job?.is_running;
}

/** Whole days from one ISO date to another ("2026-11-06" -> "2026-11-09" is 3). */
function daysBetween(fromIso: string, toIso: string): number {
  return Math.round((Date.parse(toIso) - Date.parse(fromIso)) / 86_400_000);
}

const linkStyle = { color: "var(--mf-accent)" };
const muted = { color: "var(--mf-muted)" };
const primaryButton = { background: "var(--mf-accent)", color: "white" };
const secondaryButton = { background: "var(--mf-card-bg)", color: "var(--mf-fg)", border: "1px solid var(--mf-border)" };

/** A link that opens Dagster in a new tab. */
function DagsterLink({ href, children, label }: { href: string; children: React.ReactNode; label?: string }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" aria-label={label} className="whitespace-nowrap text-xs font-semibold" style={linkStyle}>
      {children} <span aria-hidden>↗</span>
    </a>
  );
}

/** One section of the page: a heading, what sits on its right (a button, a link), its body. */
function Section({ id, title, aside, children }: { id: string; title: string; aside?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="mt-8 border-t pt-4" style={{ borderColor: "var(--mf-border)" }}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id={`${id}-title`} className="text-base font-bold">
          {title}
        </h2>
        {aside && <div className="flex flex-wrap items-center gap-3">{aside}</div>}
      </div>
      {children}
    </section>
  );
}

/** One row of the jobs table. */
interface JobRow {
  key: string;
  label: string;
  /** When it runs by itself, and what it does, in one short line. */
  when: string;
  /** The tracked sync job this row reports. Rows without one (the performance-table
   *  rebuild) give their own last-run and result text. */
  kind?: SyncJobKind;
  /** Its job in Dagster, linked from the row once Dagster runs the schedule. */
  dagsterJob: string;
  lastText?: React.ReactNode;
  resultText?: React.ReactNode;
  /** Said in place of a successful run's message, when that message is repeated elsewhere. */
  okSummary?: React.ReactNode;
  action?: {
    label: string;
    runningLabel: string;
    pending: boolean;
    onRun: () => void;
    primary?: boolean;
    error?: unknown;
    /** The Dagster run the button started (when Dagster owns the schedule), and when. */
    started?: { url: string; at: number };
  };
}

/** Every job on one table: its last run (records kept in the database, so a restart does not
 *  wipe them), the outcome in words, its Run button, and its runs in Dagster. */
function JobsTable({ rows, job, now, busy, busyText, dagsterUi }: { rows: JobRow[]; job: SyncJobStatus; now: number; busy: boolean; busyText: string; dagsterUi?: string }) {
  const cell = "px-3 py-2 align-top";
  return (
    <div className="mt-3 overflow-x-auto rounded-xl border" style={{ borderColor: "var(--mf-border)" }}>
      <table className="w-full text-sm">
        <caption className="sr-only">Each sync job: when it runs, its last run with times in IST, its result, and a button to run it now</caption>
        <thead>
          <tr className="text-left text-xs" style={muted}>
            <th scope="col" className={cell}>Job</th>
            <th scope="col" className={cell}>Last run (IST)</th>
            <th scope="col" className={cell}>Took</th>
            <th scope="col" className={cell}>Result</th>
            <th scope="col" className={cell}>
              <span className="sr-only">Run now</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const r = row.kind ? job.last[row.kind] : null;
            const running = !!row.kind && job.is_running && job.kind === row.kind;
            const a = row.action;
            return (
              <tr key={row.key} className="border-t" style={{ borderColor: "var(--mf-border)" }}>
                <td className={cell} style={{ minWidth: 220 }}>
                  <div className="font-semibold">{row.label}</div>
                  <div className="text-xs" style={muted}>{row.when}</div>
                </td>
                <td className={`${cell} whitespace-nowrap`}>
                  {running ? (
                    <StatusPill label="Running now" level="neutral" />
                  ) : r ? (
                    <>
                      {whenText(r.finished_at)}
                      <div className="text-xs" style={muted}>{triggerText(r.trigger)}</div>
                      {/* On its own line: the cell does not wrap. */}
                      {lateText(r) && <div className="text-xs" style={{ color: "var(--mf-warning)" }}>{lateText(r)}</div>}
                    </>
                  ) : row.lastText ? (
                    row.lastText
                  ) : (
                    <span style={muted}>Not run yet</span>
                  )}
                </td>
                {/* Elapsed time while running: this column is a duration. */}
                <td className={`${cell} whitespace-nowrap`} title={!running && r ? stepTimesText(r.steps) || undefined : undefined}>
                  {running ? runningForText(job.started_at, now) : r ? durationText(r.elapsed_seconds) : ""}
                </td>
                <td className={cell} style={{ minWidth: 220 }}>
                  {/* While running, the step only: the banner above says when a step stalls. */}
                  {running ? (
                    <span className="text-xs">{job.step || "Starting"}…</span>
                  ) : r?.ok && row.okSummary ? (
                    row.okSummary
                  ) : r ? (
                    <span className="text-xs" style={{ color: r.ok ? "var(--mf-fg)" : "var(--mf-danger)" }}>
                      {r.ok ? "" : "Failed: "}
                      {r.message || (r.ok ? "Done" : "no detail")}
                    </span>
                  ) : (
                    row.resultText ?? null
                  )}
                  {/* Between the click and the run's container reporting here (a few seconds). */}
                  {a?.started && !running && !(r && r.finished_at * 1000 >= a.started.at) && (
                    <p className="mt-1 text-xs">
                      Started in Dagster;{" "}
                      <a href={a.started.url} target="_blank" rel="noreferrer" style={linkStyle}>
                        open the run
                      </a>
                      .
                    </p>
                  )}
                  {a?.error != null && <p className="mt-1 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(a.error)}</p>}
                </td>
                <td className={`${cell} whitespace-nowrap text-right`}>
                  <div className="flex items-center justify-end gap-3">
                    {dagsterUi && (
                      <DagsterLink href={`${dagsterUi}/locations/myfinonce/jobs/${row.dagsterJob}/runs`} label={`${row.label}: its runs in Dagster`}>
                        Runs
                      </DagsterLink>
                    )}
                    {a ? (
                      <button
                        type="button"
                        disabled={a.pending || busy}
                        title={busy ? busyText : undefined}
                        onClick={a.onRun}
                        className="rounded-lg px-3 py-1.5 text-xs font-semibold disabled:opacity-50"
                        style={a.primary ? primaryButton : secondaryButton}
                      >
                        {running || a.pending ? a.runningLabel : a.label}
                      </button>
                    ) : (
                      <span className="text-xs" style={muted}>Automatic</span>
                    )}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** A part used now and then: closed by default, with one line of status beside its title so
 *  it need not be opened to be read. It opens by itself when `attention` turns true --
 *  running, failed -- and never closes on its own, so a result that has just appeared is not
 *  hidden from the reader. */
function Fold({ id, title, status, statusColor, attention, children }: { id: string; title: string; status?: string; statusColor?: string; attention: boolean; children: React.ReactNode }) {
  const [open, setOpen] = useState(attention);
  useEffect(() => {
    if (attention) setOpen(true);
  }, [attention]);
  return (
    <details id={id} open={open} onToggle={(e) => setOpen(e.currentTarget.open)} className="mt-3 rounded-xl border" style={{ borderColor: "var(--mf-border)" }}>
      {/* A flex summary loses the browser's own disclosure triangle, so it draws one. */}
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline gap-x-3 gap-y-0.5 px-4 py-3 [&::-webkit-details-marker]:hidden">
        <span aria-hidden className="w-3 flex-none text-xs" style={muted}>{open ? "▾" : "▸"}</span>
        <span className="text-sm font-bold">{title}</span>
        {status && <span className="text-xs" style={{ color: statusColor ?? "var(--mf-muted)" }}>{status}</span>}
      </summary>
      <div className="border-t px-4 pb-4 pt-3" style={{ borderColor: "var(--mf-border)" }}>{children}</div>
    </details>
  );
}

/** A health card that jumps to the section behind it, opening it if it is folded. An <a>, not
 *  a <button>, because the card's block content is not allowed inside a button. */
function CardLink({ target, label, children }: { target: string; label: string; children: React.ReactNode }) {
  return (
    <a
      href={`#${target}`}
      onClick={(e) => {
        e.preventDefault();
        const el = document.getElementById(target);
        if (el instanceof HTMLDetailsElement) el.open = true;
        el?.scrollIntoView?.({ behavior: "smooth", block: "start" });
      }}
      className="block rounded-xl"
      style={{ color: "inherit", textDecoration: "none" }}
      title={label}
    >
      {children}
    </a>
  );
}

/** Dagster's backfill status, in words. */
function backfillStatusText(b: { status: string }, unit = "days"): string {
  return { COMPLETED: "completed", COMPLETED_SUCCESS: "completed", COMPLETED_FAILED: `finished with failed ${unit}`, FAILED: "failed", CANCELED: "cancelled", CANCELING: "being cancelled" }[b.status] ?? b.status.toLowerCase();
}

/** The NAV history as Dagster records it: every 15s while a backfill runs, every minute
 *  otherwise. Shared by the health card and the section. */
function useNavHistory() {
  return useQuery<NavHistoryStatus>({
    queryKey: ["nav-history"],
    queryFn: getNavHistory,
    refetchInterval: (q) => (q.state.data?.available && q.state.data.backfill ? 15_000 : 60_000),
  });
}

/** The NAV history since 2006, one day per Dagster partition: how much is stored, a running
 *  backfill's progress, the days still missing, and a button that fetches them. */
function NavHistorySection({ locked }: { locked?: string }) {
  const queryClient = useQueryClient();
  const { data, isError, error } = useNavHistory();
  const fillMut = useMutation({
    mutationFn: fillMissingNavHistory,
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["nav-history"] }),
  });
  const ok = data?.available ? data : null;
  const bf = ok?.backfill ?? null;
  const toFetch = ok ? ok.missing + ok.failed : 0;
  const disabledWhy = locked ?? (bf ? "A backfill is already running; it fetches these days." : !toFetch ? "Every settled day is stored." : undefined);
  const lists = ok
    ? [
        { title: "Failed (AMFI's report failed every try)", ranges: ok.failed_ranges },
        { title: "Not fetched yet", ranges: ok.missing_ranges },
      ].filter((l) => l.ranges.length > 0)
    : [];

  return (
    <Section
      id="dm-nav-history"
      title="NAV history"
      aside={
        <>
          {ok && <DagsterLink href={ok.links.partitions}>Every day in Dagster</DagsterLink>}
          <button
            type="button"
            disabled={!ok || !!disabledWhy || fillMut.isPending}
            title={disabledWhy}
            onClick={() => fillMut.mutate()}
            className="rounded-lg px-3 py-1.5 text-xs font-semibold disabled:opacity-50"
            style={secondaryButton}
          >
            {fillMut.isPending ? "Starting…" : toFetch ? `Fetch the ${n(toFetch)} missing day${toFetch === 1 ? "" : "s"}` : "Fetch missing days"}
          </button>
        </>
      }
    >
      <p className="mt-1 text-xs" style={muted}>
        Every day since 1 Apr 2006, one request per day to AMFI&apos;s history report. Dagster fetches each new day at 06:00 once it is three days old,
        so AMFI&apos;s late corrections are in.
      </p>
      {fillMut.isSuccess && (
        <p className="mt-2 text-xs" role="status">
          {fillMut.data.message}
          {fillMut.data.url && (
            <>
              {" "}
              <a href={fillMut.data.url} target="_blank" rel="noreferrer" style={linkStyle}>
                Open the backfill in Dagster
              </a>
              .
            </>
          )}
        </p>
      )}
      {fillMut.isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(fillMut.error)}</p>}
      {isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(error)}</p>}
      {data && !data.available && (
        <div className="mt-3">
          <Banner level="warning">
            Dagster did not answer, so which days are stored cannot be shown here: {data.reason} Start it with scripts\dev.ps1 dagster.
          </Banner>
        </div>
      )}
      {ok && (
        <>
          {/* The whole range as one bar: stored, then being fetched. */}
          <div
            className="mt-3 flex h-2 overflow-hidden rounded-full"
            style={{ background: "var(--mf-border)" }}
            role="progressbar"
            aria-label="NAV history days stored"
            aria-valuemin={0}
            aria-valuemax={ok.total_days}
            aria-valuenow={ok.stored}
            aria-valuetext={`${ok.stored} of ${ok.total_days} days stored`}
          >
            <div style={{ width: `${(ok.stored / Math.max(1, ok.total_days)) * 100}%`, background: "var(--mf-success)" }} />
            <div style={{ width: `${(ok.fetching / Math.max(1, ok.total_days)) * 100}%`, background: "var(--mf-accent)", opacity: 0.45 }} />
          </div>
          <p className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
            <span>
              <b>{n(ok.stored)}</b> of {n(ok.total_days)} days stored, {dayText(ok.first_day)} to {dayText(ok.settled_through)}
            </span>
            {ok.fetching > 0 && <span>{n(ok.fetching)} being fetched</span>}
            <span style={ok.missing && !bf ? { color: "var(--mf-warning)" } : muted}>{n(ok.missing)} missing</span>
            <span style={ok.failed ? { color: "var(--mf-danger)" } : muted}>{n(ok.failed)} failed</span>
          </p>
          {bf ? (
            <div className="mt-3" role="status" aria-live="polite">
              <Banner level={bf.failed ? "warning" : "info"}>
                <b>Backfill running</b> ({bf.title ?? bf.id}): {n(bf.done)} of {n(bf.days)} days fetched
                {bf.running ? `, ${n(bf.running)} being fetched now` : ""}
                {bf.queued ? `, ${n(bf.queued)} queued` : ""}
                {bf.failed ? `, ${n(bf.failed)} failed` : ""}
                {bf.started_at ? `. Started ${whenText(bf.started_at)}` : ""}.{" "}
                <a href={bf.url} target="_blank" rel="noreferrer" className="font-semibold" style={linkStyle}>
                  Open it in Dagster
                </a>
              </Banner>
            </div>
          ) : (
            ok.last_backfill && (
              <p className="mt-1 text-xs" style={muted}>
                Last backfill: {ok.last_backfill.title ?? ok.last_backfill.id}, {backfillStatusText(ok.last_backfill)}
                {ok.last_backfill.finished_at ? ` ${whenText(ok.last_backfill.finished_at)}` : ""}.{" "}
                <a href={ok.last_backfill.url} target="_blank" rel="noreferrer" style={linkStyle}>
                  Open it in Dagster
                </a>
              </p>
            )
          )}
          {lists.map((l) => (
            <div key={l.title} className="mt-3 text-xs">
              <div className="font-semibold">{l.title}, newest first</div>
              <ul className="mt-1 space-y-0.5" style={muted}>
                {l.ranges.slice(0, 8).map((r) => (
                  <li key={r.start}>{dayRangeText(r)}</li>
                ))}
                {l.ranges.length > 8 && <li>and {n(l.ranges.length - 8)} more stretches</li>}
              </ul>
            </div>
          ))}
        </>
      )}
    </Section>
  );
}

/** The TER history since June 2018, one month per Dagster partition, folded under Settings:
 *  it is complete and kept so by a schedule, so it is opened only when something needs doing.
 *  Its status line says how much is stored; it opens by itself while a backfill runs or when
 *  a month has failed. */
function TerHistoryFold({ locked }: { locked?: string }) {
  const queryClient = useQueryClient();
  const { data, isError, error } = useQuery<TerHistoryStatus>({
    queryKey: ["ter-history"],
    queryFn: getTerHistory,
    refetchInterval: (q) => (q.state.data?.available && q.state.data.backfill ? 15_000 : 120_000),
  });
  const fillMut = useMutation({
    mutationFn: fillMissingTerHistory,
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["ter-history"] }),
  });
  const ok = data?.available ? data : null;
  const bf = ok?.backfill ?? null;
  const toFetch = ok ? ok.missing + ok.failed : 0;
  const disabledWhy = locked ?? (bf ? "A backfill is already running; it fetches these months." : !toFetch ? "Every settled month is stored." : undefined);
  const lists = ok
    ? [
        { title: "Failed", ranges: ok.failed_ranges },
        { title: "Not fetched yet", ranges: ok.missing_ranges },
      ].filter((l) => l.ranges.length > 0)
    : [];
  const status = !data
    ? ""
    : !ok
      ? "Dagster did not answer"
      : bf
        ? `Backfill running: ${n(bf.done)} of ${n(bf.months)} months fetched`
        : `${n(ok.stored)} of ${n(ok.total_months)} months stored${ok.failed ? `, ${n(ok.failed)} failed` : ""}${ok.missing ? `, ${n(ok.missing)} missing` : ""}`;
  const statusColor = !data ? undefined : !ok || ok.failed ? "var(--mf-danger)" : bf ? "var(--mf-accent)" : ok.missing ? "var(--mf-warning)" : undefined;

  return (
    <Fold id="dm-ter-history" title="TER history" status={status} statusColor={statusColor} attention={!!bf || !!ok?.failed || fillMut.isError}>
      <p className="text-xs" style={muted}>
        Every month since Jun 2018, the start of AMFI&apos;s TER portal, fetched whole by Dagster one month at a time. The TER sync keeps the current month;
        on the 4th, Dagster stores the month just ended as history.
      </p>
      {isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(error)}</p>}
      {data && !data.available && (
        <div className="mt-3">
          <Banner level="warning">Dagster did not answer, so which months are stored cannot be shown here: {data.reason}</Banner>
        </div>
      )}
      {ok && (
        <>
          <p className="mt-2 text-xs">
            <b>{n(ok.stored)}</b> of {n(ok.total_months)} months stored, {monthText(ok.first_month)} to {monthText(ok.settled_through)}
            {ok.fetching > 0 && `, ${n(ok.fetching)} being fetched`}.
          </p>
          {bf ? (
            <div className="mt-3" role="status" aria-live="polite">
              <Banner level={bf.failed ? "warning" : "info"}>
                <b>Backfill running</b> ({bf.title ?? bf.id}): {n(bf.done)} of {n(bf.months)} months fetched
                {bf.queued ? `, ${n(bf.queued)} queued` : ""}
                {bf.failed ? `, ${n(bf.failed)} failed` : ""}
                {bf.started_at ? `. Started ${whenText(bf.started_at)}` : ""}.{" "}
                <a href={bf.url} target="_blank" rel="noreferrer" className="font-semibold" style={linkStyle}>
                  Open it in Dagster
                </a>
              </Banner>
            </div>
          ) : (
            ok.last_backfill && (
              <p className="mt-1 text-xs" style={muted}>
                Last backfill: {ok.last_backfill.title ?? ok.last_backfill.id}, {backfillStatusText(ok.last_backfill, "months")}
                {ok.last_backfill.finished_at ? ` ${whenText(ok.last_backfill.finished_at)}` : ""}.
              </p>
            )
          )}
          {lists.map((l) => (
            <div key={l.title} className="mt-3 text-xs">
              <div className="font-semibold">{l.title}, newest first</div>
              <ul className="mt-1 space-y-0.5" style={muted}>
                {l.ranges.slice(0, 8).map((r) => (
                  <li key={r.start}>{monthRangeText(r)}</li>
                ))}
                {l.ranges.length > 8 && <li>and {n(l.ranges.length - 8)} more stretches</li>}
              </ul>
            </div>
          ))}
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <button
              type="button"
              disabled={!!disabledWhy || fillMut.isPending}
              title={disabledWhy}
              onClick={() => fillMut.mutate()}
              className="rounded-lg px-3 py-1.5 text-xs font-semibold disabled:opacity-50"
              style={secondaryButton}
            >
              {fillMut.isPending ? "Starting…" : toFetch ? `Fetch the ${n(toFetch)} missing month${toFetch === 1 ? "" : "s"}` : "Fetch missing months"}
            </button>
            <DagsterLink href={ok.links.partitions}>Every month in Dagster</DagsterLink>
          </div>
        </>
      )}
      {fillMut.isSuccess && (
        <p className="mt-2 text-xs" role="status">
          {fillMut.data.message}
          {fillMut.data.url && (
            <>
              {" "}
              <a href={fillMut.data.url} target="_blank" rel="noreferrer" style={linkStyle}>
                Open the backfill in Dagster
              </a>
              .
            </>
          )}
        </p>
      )}
      {fillMut.isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(fillMut.error)}</p>}
    </Fold>
  );
}

/** The last full refresh, step by step. The run counts as a success once its NAVs land, so
 *  this is the only place a failed enrichment step (riskometer, AUM, plan/option) shows. */
/** Unit splits and face-value changes the sync has recorded. AMFI's NAVs are never rewritten:
 *  an applied split is applied when returns are computed. A jump that is not clearly a split
 *  (a long silence before it, a segregated portfolio's payout) waits here for a decision. */
function NavSplitsSection({ locked }: { locked?: string }) {
  const queryClient = useQueryClient();
  const [showAll, setShowAll] = useState(false);
  const { data, isError, error } = useQuery<NavSplits>({ queryKey: ["nav-splits"], queryFn: getNavSplits });
  const decideMut = useMutation({
    mutationFn: decideNavSplit,
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["nav-splits"] }),
  });
  const counts = data?.counts;
  const review = data?.events.filter((e) => e.status === "review") ?? [];
  const decided = data?.events.filter((e) => e.status !== "review") ?? [];
  const shown = showAll ? decided : decided.slice(0, 10);
  const cell = "px-2 py-1.5 align-top";

  const row = (e: NavSplitEvent) => (
    <tr key={`${e.scheme_code}-${e.split_date}`} className="border-t" style={{ borderColor: "var(--mf-border)" }}>
      <td className={cell}>
        <Link href={`/scheme/${e.scheme_code}`} style={linkStyle}>
          {e.scheme_name ?? "Unknown scheme"}
        </Link>{" "}
        <span style={muted}>[{e.scheme_code}]</span>
        {e.reason && <div style={muted}>{e.reason}</div>}
      </td>
      <td className={`${cell} whitespace-nowrap`}>
        {formatDate(e.prev_nav_date)}: {e.prev_nav.toLocaleString("en-IN", { maximumFractionDigits: 4 })}
        <br />
        {formatDate(e.split_date)}: {e.nav.toLocaleString("en-IN", { maximumFractionDigits: 4 })}
      </td>
      <td className={`${cell} whitespace-nowrap`}>
        {e.ratio >= 1 ? `×${e.ratio.toFixed(3)}` : `÷${(1 / e.ratio).toFixed(3)}`}
      </td>
      <td className={`${cell} whitespace-nowrap`}>
        {e.status === "applied" ? "Applied" : e.status === "rejected" ? "Rejected" : "Needs a look"}
        {e.source === "manual" && <span style={muted}> (by hand)</span>}
      </td>
      <td className={`${cell} whitespace-nowrap`}>
        {(["applied", "rejected"] as const)
          .filter((s) => s !== e.status)
          .map((s) => (
            <button
              key={s}
              type="button"
              disabled={!!locked || decideMut.isPending}
              title={locked}
              onClick={() => decideMut.mutate({ scheme_code: e.scheme_code, split_date: e.split_date, status: s })}
              className="mr-2 rounded-lg px-2 py-1 text-xs font-semibold disabled:opacity-50"
              style={secondaryButton}
            >
              {s === "applied" ? "Apply" : "Reject"}
            </button>
          ))}
      </td>
    </tr>
  );
  const table = (rows: NavSplitEvent[]) => (
    <div className="mt-2 overflow-x-auto">
      <table className="w-full text-xs">
        <thead>
          <tr className="text-left" style={muted}>
            <th className={cell}>Fund</th>
            <th className={cell}>AMFI&apos;s NAVs either side</th>
            <th className={cell}>Step</th>
            <th className={cell}>Status</th>
            <th className={cell} />
          </tr>
        </thead>
        <tbody>{rows.map(row)}</tbody>
      </table>
    </div>
  );

  return (
    <Section
      id="dm-splits"
      title="Unit splits"
      aside={counts && <span className="text-xs" style={counts.review ? { color: "var(--mf-warning)" } : muted}>{counts.review ? `${n(counts.review)} need a look` : `${n(counts.applied)} applied`}</span>}
    >
      <p className="mt-1 text-xs" style={muted}>
        When a fund changes its unit size (a 10:1 split, Rs 10 units consolidated into Rs 1000), its NAV steps by that factor overnight with no gain or
        loss. NAVs are kept exactly as AMFI publishes them; each split is recorded here, and an applied one is applied when returns are computed, so
        the fund&apos;s history reads as one continuous series. Rejecting or applying one never changes a NAV.
      </p>
      {isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(error)}</p>}
      {data && (
        <>
          {review.length > 0 && (
            <div className="mt-3">
              <Banner level="warning">
                {n(review.length)} jump{review.length === 1 ? "" : "s"} look{review.length === 1 ? "s" : ""} like a split but {review.length === 1 ? "is" : "are"}{" "}
                not clear enough to apply on {review.length === 1 ? "its" : "their"} own. Check each against the fund&apos;s notice: apply it if the units
                changed, reject it if the NAV really moved.
              </Banner>
              {table(review)}
            </div>
          )}
          {decided.length > 0 ? (
            <div className="mt-3">
              <div className="text-xs font-semibold">
                Decided: {n(counts?.applied ?? 0)} applied, {n(counts?.rejected ?? 0)} rejected
              </div>
              {table(shown)}
              {decided.length > 10 && (
                <button type="button" onClick={() => setShowAll((v) => !v)} className="mt-2 text-xs font-semibold" style={linkStyle}>
                  {showAll ? "Show the latest 10" : `Show all ${n(decided.length)}`}
                </button>
              )}
            </div>
          ) : (
            !review.length && <p className="mt-2 text-xs">No split recorded yet.</p>
          )}
        </>
      )}
      {decideMut.isSuccess && (
        <p className="mt-2 text-xs" role="status">
          {decideMut.data.message}
        </p>
      )}
      {decideMut.isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(decideMut.error)}</p>}
    </Section>
  );
}

function RefreshStepList({ steps }: { steps: RefreshStep[] }) {
  if (!steps.length) return null;
  return (
    <ul className="flex flex-col gap-1.5">
      {steps.map((s) => (
        <li key={s.name} className="flex flex-wrap items-baseline gap-x-3 text-xs">
          <span className="flex-none" style={{ width: 92 }}>
            <StatusPill label={s.ok ? "OK" : "Problem"} level={s.ok ? "success" : "danger"} />
          </span>
          <span className="flex-none font-semibold" style={{ width: 200 }}>{s.name}</span>
          <span className="flex-1" style={{ color: s.ok ? "var(--mf-muted)" : "var(--mf-danger)", minWidth: 220 }}>
            {s.text}
            {s.newer && <span style={muted}> (from the {s.followed ? "" : "newer "}{runLabel(s.newer)})</span>}
            {/* A later NAV/TER sync's outcome leads; what the refresh itself reported follows. */}
            {s.newer && s.own && <span className="block" style={muted}>This refresh&apos;s own step: {s.own}</span>}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** What the rest of a "confirmed" share is made of: labels of unknown origin, labels read off
 *  the name, and none at all. */
function labelSourcesText(unsourced = 0, inferred = 0, none = 0, what: string): string {
  const parts = [
    unsourced ? `${n(unsourced)} of unknown origin` : "",
    inferred ? `${n(inferred)} from the name` : "",
    none ? `${n(none)} with no ${what}` : "",
  ].filter(Boolean);
  return parts.length ? `Rest: ${parts.join(" · ")}` : `Every live scheme's ${what} has evidence behind it`;
}

function auditPill(check: AuditCheck): { label: string; level: "success" | "warning" | "danger" | "neutral" } {
  if (check.status === "error") return { label: "Check failed", level: "danger" };
  if (check.status === "not_run") return { label: "Not run yet", level: "neutral" };
  if (check.status === "pass") return { label: "Pass", level: "success" };
  if (check.severity === "error") return { label: "Error", level: "danger" };
  if (check.severity === "warning") return { label: "Warning", level: "warning" };
  return { label: "Info", level: "neutral" };
}

function auditValue(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "number") return v.toLocaleString("en-IN", { maximumFractionDigits: 4 });
  return String(v);
}

/** `detail` carries the check's context (the TER ceiling used, how many segregated
 *  portfolios were set aside, why a check could not run). Shown as plain text, since the
 *  keys differ by check. */
function auditDetailText(detail: Record<string, unknown> | null): string {
  if (!detail) return "";
  if (typeof detail.reason === "string") return detail.reason;
  return Object.entries(detail)
    .filter(([, v]) => v !== null && typeof v !== "object")
    .map(([k, v]) => `${k.replace(/_/g, " ")}: ${auditValue(v)}`)
    .join(" · ");
}

function AuditCheckRow({ check }: { check: AuditCheck }) {
  const [open, setOpen] = useState(false);
  const pill = auditPill(check);
  // A failing error check, or a check that could not run at all, gets a red band: the
  // point of the list is that neither can be scrolled past unnoticed.
  const loud = (check.severity === "error" && check.status === "flagged") || check.status === "error";
  const detailText = auditDetailText(check.detail);
  const shown = check.samples.length;
  return (
    <div
      className="border-b py-2.5"
      style={{
        borderColor: "var(--mf-border)",
        ...(loud ? { background: "var(--mf-danger-bg)", borderLeft: "3px solid var(--mf-danger)", paddingLeft: 10, paddingRight: 10 } : {}),
      }}
    >
      <div className="flex flex-wrap items-center gap-3">
        <span className="flex-none" style={{ width: 118 }}>
          <StatusPill label={pill.label} level={pill.level} />
        </span>
        <span className="flex-1 text-sm font-semibold" style={{ minWidth: 200 }}>
          {check.title}
        </span>
        <span className="flex-none font-mono text-sm font-semibold" style={{ color: loud ? "var(--mf-danger)" : "var(--mf-fg)" }}>
          {check.count === null ? "—" : n(check.count)}
        </span>
      </div>
      <p className="mt-1 text-xs" style={muted}>
        {check.description}
        {detailText && <span className="block mt-0.5">{detailText}</span>}
      </p>
      {shown > 0 && (
        <button type="button" onClick={() => setOpen(!open)} className="mt-1 text-xs font-semibold" style={linkStyle}>
          {open ? "Hide rows" : check.count !== null && check.count > shown ? `Show first ${shown} of ${n(check.count)} rows` : `Show ${shown} row${shown === 1 ? "" : "s"}`}
        </button>
      )}
      {open && (
        <ul className="mt-2 flex flex-col gap-1.5">
          {check.samples.map((s, i) => (
            <li key={i} className="rounded-lg border px-2.5 py-1.5 text-xs" style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)" }}>
              {s.scheme_code !== null && !s.label.startsWith("(no scheme row)") ? (
                <Link href={`/scheme/${s.scheme_code}`} className="font-semibold" style={linkStyle}>
                  {s.label}
                </Link>
              ) : (
                <span className="font-semibold">{s.label}</span>
              )}
              <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5" style={muted}>
                {Object.entries(s.values).map(([k, v]) => (
                  <span key={k}>
                    {k.replace(/_/g, " ")}: <span className="font-mono" style={{ color: "var(--mf-fg)" }}>{auditValue(v)}</span>
                  </span>
                ))}
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** `locked`: why the audit cannot be run from here right now (no admin token), or undefined. */
function DataAuditSection({ locked }: { locked?: string }) {
  const queryClient = useQueryClient();
  const { data: audit, isError, error } = useQuery({ queryKey: ["data-audit"], queryFn: getLatestAudit });
  const runMut = useMutation({
    mutationFn: runAudit,
    onSuccess: (run) => queryClient.setQueryData(["data-audit"], run),
  });
  const summary = audit?.summary;
  const errorChecks = audit?.checks.filter((c) => c.severity === "error").length ?? 0;
  const failing = (summary?.errors ?? 0) + (summary?.check_failures ?? 0);
  // Checks that pass are folded into one line: the point of the list is the ones that did not.
  const [showPassing, setShowPassing] = useState(false);
  const passing = audit?.checks.filter((c) => c.status === "pass") ?? [];
  const flagged = audit?.checks.filter((c) => c.status !== "pass") ?? [];

  return (
    <Section
      id="dm-audit"
      title="Data audit"
      aside={
        <button
          type="button"
          disabled={runMut.isPending || !!locked}
          title={locked}
          onClick={() => runMut.mutate()}
          className="rounded-lg px-3 py-1.5 text-xs font-semibold disabled:opacity-50"
          style={secondaryButton}
        >
          {runMut.isPending ? "Auditing…" : "Run audit now"}
        </button>
      }
    >
      <p className="mt-1 text-xs" style={muted}>
        Row-level checks that name the rows which contradict themselves or break a hard rule. Errors must be zero; warnings need a look. The full
        refresh runs it every night.
        {audit && !audit.empty && audit.run_at &&
          ` Last run ${formatDateTimeIst(audit.run_at)} (${triggerText(audit.trigger)}), ${audit.checks.length} checks in ${((audit.elapsed_ms ?? 0) / 1000).toFixed(1)}s.`}
      </p>
      {runMut.isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(runMut.error)}</p>}
      {isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(error)}</p>}
      {audit?.empty && (
        <div className="mt-3">
          <Banner level="info">No audit has been stored yet. Run one now to see which rows, if any, are contradictory.</Banner>
        </div>
      )}
      {audit && !audit.empty && summary && (
        <>
          <div className="mt-3">
            {failing > 0 ? (
              <Banner level="danger">
                <b>
                  {summary.errors > 0 && `${summary.errors} of ${errorChecks} error check${errorChecks === 1 ? "" : "s"} failed`}
                  {summary.errors > 0 && summary.check_failures > 0 && " and "}
                  {summary.check_failures > 0 && `${summary.check_failures} check${summary.check_failures === 1 ? "" : "s"} could not run`}
                </b>
                {summary.errors > 0 && ` -- ${n(summary.error_rows)} row(s) in the database are wrong. Open the red rows below to see which.`}
              </Banner>
            ) : (
              <div className="mf-banner" style={{ background: "var(--mf-success-bg)", borderColor: "var(--mf-success)" }}>
                <b style={{ color: "var(--mf-success)" }}>All {errorChecks} error checks pass.</b>{" "}
                {summary.warnings > 0
                  ? `${summary.warnings} warning check${summary.warnings === 1 ? "" : "s"} flagged rows worth a look.`
                  : "No warnings either."}
              </div>
            )}
          </div>
          <div className="mt-3 rounded-xl border px-3" style={{ borderColor: "var(--mf-border)" }}>
            {flagged.map((c) => (
              <AuditCheckRow key={c.name} check={c} />
            ))}
            {passing.length > 0 && (
              <div className="border-b py-2.5" style={{ borderColor: "var(--mf-border)" }}>
                <button type="button" onClick={() => setShowPassing(!showPassing)} className="text-xs font-semibold" style={linkStyle}>
                  {showPassing ? "Hide" : "Show"} the {passing.length} check{passing.length === 1 ? "" : "s"} that pass
                </button>
              </div>
            )}
            {showPassing && passing.map((c) => <AuditCheckRow key={c.name} check={c} />)}
          </div>
        </>
      )}
    </Section>
  );
}

export default function DataManagementPage() {
  const queryClient = useQueryClient();
  const {
    data: status,
    isError: statusFailed,
    error: statusError,
    refetch: refetchStatus,
    dataUpdatedAt: statusUpdatedAt,
  } = useQuery({
    queryKey: ["admin-status"],
    queryFn: getAdminStatus,
    // Every 5s while something is writing, so progress moves; every 30s otherwise.
    refetchInterval: (query) => (anythingRunning(query.state.data) ? 5000 : 30_000),
  });
  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["admin-status"] });

  // onSettled, not onSuccess: after a 409 ("already running") the status is re-read at once,
  // so the button greys out instead of waiting for the next poll.
  const fullRefreshMut = useMutation({ mutationFn: runFullRefresh, onSettled: invalidate });
  const dailySyncMut = useMutation({ mutationFn: triggerDailySync, onSettled: invalidate });
  const terSyncMut = useMutation({ mutationFn: triggerTerSync, onSettled: invalidate });
  const recomputeMut = useMutation({ mutationFn: recomputeSummary, onSettled: invalidate });
  const ownerMut = useMutation({ mutationFn: (to: ScheduleOwner) => setScheduleOwner(to), onSettled: invalidate });

  const stats = status?.stats;
  // Which scheduler runs the scheduled syncs; a backend from before Dagster says nothing (the API).
  const owner = status?.schedule_owner ?? "api";
  const dagsterUi = status?.dagster_ui_url ?? "http://localhost:3001";
  const { data: navHistory } = useNavHistory();
  const navOk = navHistory?.available ? navHistory : null;
  // Every sync -- nightly, catch-up or a button here -- runs as one tracked job at a time,
  // wherever it runs: the backend, or a Dagster run's own container.
  const job = status?.sync_job;
  const lastFull = job?.last.full ?? null;
  const busy = !!job?.is_running;
  const busyText = busy ? `${job?.label} (${triggerText(job?.trigger)})${job?.where === "dagster" ? " is running in Dagster" : " is running"}` : "";
  // A "... is already running" error is about a run that has since ended. Cleared when the
  // work does, instead of staying under a button that works again.
  const anyRunning = anythingRunning(status);
  const wasRunning = useRef(anyRunning);
  useEffect(() => {
    if (wasRunning.current && !anyRunning) {
      for (const m of [fullRefreshMut, dailySyncMut, terSyncMut, recomputeMut]) {
        if (m.isError) m.reset();
      }
    }
    wasRunning.current = anyRunning;
  });
  // The refresh ends by auditing the data it just wrote; re-read the stored audit and the
  // checks when one finishes rather than polling for them.
  const refreshFinishedAt = lastFull?.finished_at;
  useEffect(() => {
    if (!refreshFinishedAt) return;
    queryClient.invalidateQueries({ queryKey: ["data-audit"] });
    queryClient.invalidateQueries({ queryKey: ["data-quality"] });
  }, [refreshFinishedAt, queryClient]);
  const live = status?.live_coverage;
  const cov = status?.cost_coverage;
  // With every job's last run, so a NAV or TER sync that finished after the refresh shows
  // its outcome in place of the refresh's own, now out-of-date, one.
  const steps = refreshSteps(lastFull?.result, job?.last);
  const navStep = steps.find((s) => s.key === "nav");
  // The run counts as a success once its NAVs land, so a failed later step is counted on its own.
  const stepProblems = steps.filter((s) => !s.ok && s.key !== "audit").length;
  // The refresh failed on its NAVs, but a later NAV sync or catch-up has since brought them in.
  const navCaughtUp = !!lastFull && !lastFull.ok && !!navStep?.newer && navStep.ok;
  // The same query the audit section reads, so the health card and the section agree.
  const { data: audit } = useQuery({ queryKey: ["data-audit"], queryFn: getLatestAudit });
  const auditFailing = audit && !audit.empty ? (audit.summary?.errors ?? 0) + (audit.summary?.check_failures ?? 0) : 0;
  const auditWarnings = audit && !audit.empty ? (audit.summary?.warnings ?? 0) : 0;
  // For "next run in 3 h" and a running job's elapsed time; 15s resolution is plenty.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(t);
  }, []);
  // The server's clock, not the browser's: job times are server epochs and the schedule runs
  // on the server's clock, so elapsed times and "next run in" are measured against it.
  const serverOffsetMs = serverClockOffsetMs(status?.server_time, statusUpdatedAt);
  const serverNow = now + serverOffsetMs;
  const skewText = clockSkewText(serverOffsetMs);
  const nextRun = nextScheduledRun(serverNow);
  // A job step that has not moved for STALL_MINUTES.
  const jobStalled = job?.is_running ? stalledText(job.last_progress_at ?? job.step_started_at, serverNow) : "";
  const { data: meta } = useQuery({ queryKey: ["meta-status"], queryFn: getMetaStatus });
  // The rebuild's last run and the factor proxies' last NAVs.
  const { data: quality } = useQuery({ queryKey: ["data-quality"], queryFn: getDataQuality });

  const jobRows: JobRow[] = [
    {
      key: "full",
      kind: "full",
      dagsterJob: "full_refresh",
      label: "Full refresh",
      when: "00:05 nightly · every source in order, then the audit",
      // Its message is the NAV and TER steps' text, which the step list repeats.
      okSummary: steps.length ? (
        <span className="text-xs" style={{ color: stepProblems ? "var(--mf-danger)" : "var(--mf-fg)" }}>
          {stepProblems
            ? `${steps.filter((s) => !s.ok && s.key !== "audit").map((s) => s.name).join(", ")}: needs attention. See the steps below.`
            : `All ${steps.length} steps OK.`}
        </span>
      ) : undefined,
      action: { label: "Run full refresh", runningLabel: "Refreshing…", pending: fullRefreshMut.isPending, onRun: () => fullRefreshMut.mutate(), primary: true, error: fullRefreshMut.error, started: startedFrom(fullRefreshMut) },
    },
    {
      key: "nav",
      kind: "nav",
      dagsterJob: "nav_sync",
      label: "NAV sync",
      when: "10:30 and 23:30 daily · NAVs from AMFI",
      action: { label: "Sync NAVs", runningLabel: "Syncing…", pending: dailySyncMut.isPending, onRun: () => dailySyncMut.mutate(), error: dailySyncMut.error, started: startedFrom(dailySyncMut) },
    },
    {
      key: "ter",
      kind: "ter",
      dagsterJob: "ter_sync",
      label: "TER sync",
      when: "After each full refresh · this month's TER from AMFI's portal",
      action: { label: "Sync TER", runningLabel: "Syncing…", pending: terSyncMut.isPending, onRun: () => terSyncMut.mutate(), error: terSyncMut.error, started: startedFrom(terSyncMut) },
    },
    {
      key: "catchup",
      kind: "catchup",
      dagsterJob: "catch_up",
      label: "Catch-up",
      when: "Hourly · runs whatever a sleeping PC or a failed run missed",
    },
    {
      key: "rebuild",
      dagsterJob: "rebuild_performance_table",
      label: "Performance table",
      when: "After every sync · returns, 52-week range, category summaries",
      // "Not run yet" only once the stamp is known to be missing, not while it loads.
      lastText: !quality ? "…" : quality.summary_table_built_at ? formatDate(quality.summary_table_built_at) : undefined,
      resultText: recomputeMut.isSuccess ? <span className="text-xs" style={{ color: "var(--mf-success)" }}>{recomputeMut.data.message}</span> : undefined,
      action: { label: "Rebuild", runningLabel: "Rebuilding…", pending: recomputeMut.isPending, onRun: () => recomputeMut.mutate(), error: recomputeMut.error, started: startedFrom(recomputeMut) },
    },
  ];

  // The token is a secret: it is never written back into the input once stored, only
  // reported as present. autoComplete="off" keeps password managers from saving it.
  const [adminTokenInput, setAdminTokenInput] = useState("");
  const [tokenStored, setTokenStored] = useState(false);
  useEffect(() => setTokenStored(!!getAdminToken()), []);
  const storeToken = () => {
    const token = adminTokenInput.trim();
    if (!token) return;
    setAdminToken(token);
    setAdminTokenInput("");
    setTokenStored(true);
  };
  const forgetToken = () => {
    clearAdminToken();
    setTokenStored(false);
  };
  const authRequired = meta?.flags?.admin_auth_required === true;
  const tokenConfigured = meta?.flags?.admin_token_configured === true;
  // Every write is refused without the token: grey the buttons out and say why on hover,
  // rather than let each click fail with "Unauthorized".
  const tokenMissing = authRequired && !tokenStored;
  const locked = busy || tokenMissing;
  const lockedText = tokenMissing ? "Store the admin token at the top of this page first" : busyText;

  // NAV freshness, stated per trading day rather than by the newest date stored: the ~100
  // liquid and overnight funds publish every calendar day, so the newest stored date reads
  // "current" on a Sunday whether or not the other funds' Friday NAVs ever arrived.
  const staleness = status?.staleness;
  const navExpected = live?.nav_expected_date ?? staleness?.expected_date ?? null;
  const navCurrent = live?.nav_current ?? null;
  const navShare = navCurrent != null && live ? navCurrent / Math.max(1, live.live_schemes) : null;
  const navLagDays = staleness?.is_stale && staleness.current_max_date && staleness.expected_date
    ? daysBetween(staleness.current_max_date, staleness.expected_date)
    : 0;

  // A proxy fund with no NAV for over a week cannot stand in for its factor: Quant and
  // Holdings then say "factor proxy funds lack NAV data".
  const proxyNavs = quality ? [quality.factor_market_last_nav, quality.factor_momentum_last_nav] : [];
  const proxyStale = !!quality && !!navExpected && proxyNavs.some((d) => !d || daysBetween(d, navExpected) > 7);
  const proxyFold = {
    text: quality
      ? `Last NAVs: market fund ${quality.factor_market_last_nav ? formatDate(quality.factor_market_last_nav) : "none"}, momentum fund ${quality.factor_momentum_last_nav ? formatDate(quality.factor_momentum_last_nav) : "none"}`
      : "",
    color: proxyStale ? "var(--mf-warning)" : undefined,
    attention: proxyStale,
  };

  const nextAt = new Date(nextRun.at * 1000).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" });

  return (
    <AppShell>
      <h1 className="sr-only">Data Management</h1>
      {authRequired && !tokenConfigured && (
        <div className="mt-3">
          <Banner level="warning">Set ADMIN_TOKEN in .env (see .env.example). Writes fail closed until it is configured.</Banner>
        </div>
      )}
      {/* Only while no token is stored: once one is, a small tag in the header says so. */}
      {authRequired && !tokenStored && (
        <form
          className="mt-3 flex flex-wrap items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            storeToken();
          }}
        >
          <label className="flex flex-col gap-1 text-xs font-medium" style={muted}>
            Admin token (kept for this browser tab only)
            <input
              type="password"
              autoComplete="off"
              spellCheck={false}
              value={adminTokenInput}
              placeholder="Paste ADMIN_TOKEN"
              onChange={(e) => setAdminTokenInput(e.target.value)}
              className="rounded-lg border px-2 py-1.5 text-sm"
              style={{ borderColor: "var(--mf-border)", background: "var(--mf-card-bg)", color: "var(--mf-fg)", minWidth: 260 }}
            />
          </label>
          <button
            type="submit"
            disabled={!adminTokenInput.trim()}
            className="rounded-lg px-3 py-2 text-xs font-semibold disabled:opacity-50"
            style={primaryButton}
          >
            Store token
          </button>
          <span role="status" className="self-center text-xs" style={muted}>
            No token stored: the Run, Start, Stop and Save buttons stay greyed out until you store one.
          </span>
        </form>
      )}

      {/* Who runs the schedule and what comes next, then the way into Dagster. */}
      <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 border-b pb-3 text-xs" style={{ borderColor: "var(--mf-border)" }}>
        {status && (
          <span style={{ color: status.enable_sync_daemon ? "var(--mf-fg)" : "var(--mf-danger)" }}>
            {status.enable_sync_daemon
              ? `Scheduled by ${owner === "dagster" ? "Dagster" : "the backend"} · next: ${nextRun.label} at ${nextAt} IST (${untilText(nextRun.at, serverNow)})`
              : "Background sync is off (ENABLE_SYNC_DAEMON): the data changes only when a job is run from here."}
          </span>
        )}
        <div className="ml-auto flex flex-wrap items-center gap-x-4 gap-y-1">
          {authRequired && tokenStored && (
            <span role="status" className="flex items-center gap-1.5">
              <span style={{ color: "var(--mf-success)" }}>Admin token stored</span>
              <button type="button" onClick={forgetToken} className="font-semibold underline" style={linkStyle}>
                Forget
              </button>
            </span>
          )}
          {statusUpdatedAt > 0 && <span style={muted}>Status as of {formatDateTimeIst(statusUpdatedAt / 1000, { seconds: true })}</span>}
          <DagsterLink href={dagsterUi}>Open Dagster</DagsterLink>
        </div>
      </div>

      {statusFailed && (
        <div className="mt-4" role="alert">
          <Banner level="danger">
            <b>Could not load the sync status</b>: {adminErrorText(statusError)}.{" "}
            {status
              ? `The figures below are from the last successful load, ${formatDateTimeIst(statusUpdatedAt / 1000, { seconds: true })}, and may be out of date.`
              : "Nothing below can be shown until it loads."}{" "}
            <button type="button" onClick={() => refetchStatus()} className="font-semibold underline">
              Retry now
            </button>
          </Banner>
        </div>
      )}
      {!status && !statusFailed && (
        <p className="mt-4 text-sm" role="status" style={muted}>
          Loading sync status…
        </p>
      )}
      {skewText && (
        <div className="mt-4">
          <Banner level="warning">{skewText}</Banner>
        </div>
      )}
      {job?.is_running && (
        <div className="mt-4" role="status" aria-live="polite">
          <Banner level={jobStalled ? "warning" : "info"}>
            <b>{job.label}</b> is running ({triggerText(job.trigger)}{job.where === "dagster" ? ", in Dagster" : ""}), started {whenText(job.started_at)} (
            {runningForText(job.started_at, serverNow)}) · {job.step || "Starting"}
            {job.step_detail ? ` (${job.step_detail})` : ""}…{" "}
            {jobStalled
              ? `This step has made ${jobStalled}: it may be waiting on AMFI or on another writer, though each AMFI request gives up within a few minutes. If it stays stuck, ${job.where === "dagster" ? "terminate its run in Dagster" : "restart the backend (scripts\\dev.ps1 backend -Force)"}.`
              : "Other syncs wait until it finishes."}{" "}
            {job.where === "dagster" && <DagsterLink href={`${dagsterUi}/runs`}>Its log in Dagster</DagsterLink>}
          </Banner>
        </div>
      )}

      {status && stats && live && cov && job && (
        <>
          <section aria-label="Health" className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
            <CardLink target="dm-jobs" label="Go to the jobs">
              {staleness?.is_stale ? (
                <StatCard
                  title="NAV data"
                  value={navLagDays > 0 ? `${navLagDays} day${navLagDays === 1 ? "" : "s"} behind` : "Sync pending"}
                  sub={`Newest stored ${formatDate(staleness.current_max_date)}; latest trading day ${formatDate(staleness.expected_date)}`}
                  tone="warn"
                />
              ) : (
                <StatCard
                  title="NAV data"
                  value={navShare != null ? `${(navShare * 100).toFixed(1)}% current` : "Up to date"}
                  sub={
                    navShare != null && navCurrent != null
                      ? `${n(navCurrent)} of ${n(live.live_schemes)} live schemes have the ${formatDate(navExpected)} NAV`
                      : `Latest trading day ${formatDate(navExpected)}`
                  }
                  // Short of 95%, something more than the odd weekly-NAV scheme is missing a day.
                  tone={navShare == null || navShare >= 0.95 ? "pos" : "warn"}
                />
              )}
            </CardLink>
            <CardLink target="dm-nav-history" label="Go to the NAV history">
              <StatCard
                title="NAV history"
                value={!navHistory ? "…" : !navOk ? "Dagster down" : navOk.stored === navOk.total_days ? "Complete" : `${pct(navOk.stored, navOk.total_days)} stored`}
                sub={
                  !navHistory
                    ? ""
                    : !navOk
                      ? "Which days are stored is not known"
                      : navOk.backfill
                        ? `Backfill: ${n(navOk.backfill.done)} of ${n(navOk.backfill.days)} days fetched`
                        : `${n(navOk.stored)} of ${n(navOk.total_days)} days since ${dayText(navOk.first_day)}${navOk.failed ? `, ${n(navOk.failed)} failed` : ""}`
                }
                tone={!navOk ? (navHistory ? "warn" : "") : navOk.failed ? "neg" : navOk.stored === navOk.total_days ? "pos" : navOk.backfill ? "" : "warn"}
              />
            </CardLink>
            <CardLink target={steps.length ? "dm-steps" : "dm-jobs"} label="Open the last full refresh, step by step">
              <StatCard
                title="Last full refresh"
                value={lastFull ? whenText(lastFull.finished_at) : "Not run yet"}
                sub={
                  !lastFull
                    ? "Runs nightly at 00:05 IST"
                    : navCaughtUp
                      ? `Failed (${triggerText(lastFull.trigger)}); NAVs have since been caught up`
                      : !lastFull.ok
                        ? `Failed (${triggerText(lastFull.trigger)})`
                        : stepProblems
                          ? `${stepProblems} step${stepProblems === 1 ? "" : "s"} need${stepProblems === 1 ? "s" : ""} attention`
                          : `${triggerText(lastFull.trigger)}${lateText(lastFull) ? `, ${lateText(lastFull)}` : ""} · took ${durationText(lastFull.elapsed_seconds)}`
                }
                tone={!lastFull ? "" : navCaughtUp ? "warn" : !lastFull.ok ? "neg" : stepProblems ? "warn" : "pos"}
              />
            </CardLink>
            <CardLink target="dm-audit" label="Go to the data audit">
              <StatCard
                title="Data audit"
                // "All clear" only when nothing at error or warning level is flagged.
                value={!audit || audit.empty ? "Not run yet" : auditFailing ? `${auditFailing} check${auditFailing === 1 ? "" : "s"} failing` : auditWarnings ? "No errors" : "All clear"}
                sub={
                  audit && !audit.empty
                    ? `${auditFailing ? `${n(audit.summary?.error_rows ?? 0)} rows · ` : ""}${
                        !auditFailing && auditWarnings ? `${auditWarnings} warning${auditWarnings === 1 ? "" : "s"} to look at · ` : ""
                      }${audit.run_at ? formatDate(audit.run_at) : ""} (${triggerText(audit.trigger)})`
                    : "Row-level checks"
                }
                tone={!audit || audit.empty ? "" : auditFailing ? "neg" : auditWarnings ? "warn" : "pos"}
              />
            </CardLink>
            <StatCard
              title="Database"
              value={`${(Number(stats.file_size_mb) / 1024).toFixed(1)} GB`}
              sub={`${n(stats.nav_count)} NAVs, ${n(stats.schemes_count)} schemes from ${stats.amc_count} fund houses`}
            />
          </section>

          <Section id="dm-jobs" title="Jobs" aside={owner === "dagster" && <DagsterLink href={`${dagsterUi}/runs`}>Every run in Dagster</DagsterLink>}>
            <p className="mt-1 text-xs" style={muted}>
              {owner === "dagster"
                ? "Each runs in Dagster, on schedule or from its Run button here, one sync at a time. Dagster has their logs."
                : "Each runs in the backend, on schedule or from its Run button here, one sync at a time."}
            </p>
            <JobsTable rows={jobRows} job={job} now={serverNow} busy={locked} busyText={lockedText} dagsterUi={owner === "dagster" ? dagsterUi : undefined} />
            {lastFull && steps.length > 0 && (
              <Fold
                id="dm-steps"
                title="Last full refresh, step by step"
                status={`${stepProblems ? `${stepProblems} need${stepProblems === 1 ? "s" : ""} attention` : `All ${steps.length} OK`} · ${whenText(lastFull.finished_at)}${
                  lastFull.result?.filled ? ` · filled ${n(lastFull.result.filled)} NAVs for missed days` : ""
                }`}
                statusColor={stepProblems ? "var(--mf-danger)" : undefined}
                attention={stepProblems > 0}
              >
                <RefreshStepList steps={steps} />
                {stepTimesText(lastFull.steps) && (
                  <p className="mt-2 text-xs" style={muted}>
                    Time per step: {stepTimesText(lastFull.steps)}
                  </p>
                )}
              </Fold>
            )}
          </Section>

          <NavHistorySection locked={tokenMissing ? lockedText : undefined} />

          <NavSplitsSection locked={tokenMissing ? lockedText : undefined} />

          <Section id="dm-coverage" title="Coverage of live schemes">
            <p className="mt-1 text-xs" style={muted}>
              Over the {n(live.live_schemes)} schemes still publishing NAVs; the other {n(live.listed_schemes - live.live_schemes)} ever listed have
              matured, merged or wound up. Official TER is matched from AMFI&apos;s TER portal, dated and sourced
              {cov.ter_legacy > 0 ? `; ${n(cov.ter_legacy)} schemes still carry an old, unverified legacy TER` : ""}.
            </p>
            <div className="mt-3 grid grid-cols-2 gap-4 lg:grid-cols-4">
              <StatCard
                title="Official TER"
                value={pct(live.ter_official, live.live_schemes)}
                sub={`${n(live.ter_official)} of ${n(live.live_schemes)}`}
                tone={live.ter_official / Math.max(1, live.live_schemes) >= 0.95 ? "pos" : "warn"}
              />
              <StatCard
                title="Riskometer"
                value={pct(live.riskometer, live.live_schemes)}
                sub={`${n(live.riskometer)} of ${n(live.live_schemes)}${
                  live.riskometer_as_of
                    ? ` · ${live.riskometer_older ? "most " : ""}as of ${formatDate(live.riskometer_as_of)}${live.riskometer_older ? ` (${n(live.riskometer_older)} older)` : ""}`
                    : ""
                }`}
                tone={live.riskometer / Math.max(1, live.live_schemes) >= 0.9 ? "pos" : "warn"}
              />
              {live.plan_confirmed != null && (
                <StatCard
                  title="Plan confirmed"
                  value={pct(live.plan_confirmed, live.live_schemes)}
                  sub={labelSourcesText(live.plan_unsourced, live.plan_inferred, live.unknown_plan, "Direct/Regular")}
                  // Confirmed means evidence: AMFI's column or the fund's own NAVs, not a label of unknown origin.
                  tone={live.plan_confirmed / Math.max(1, live.live_schemes) >= 0.95 ? "pos" : "warn"}
                />
              )}
              {live.option_confirmed != null && (
                <StatCard
                  title="Option confirmed"
                  value={pct(live.option_confirmed, live.live_schemes)}
                  sub={labelSourcesText(live.option_unsourced, live.option_inferred, live.unknown_option, "Growth/IDCW")}
                  tone={live.option_confirmed / Math.max(1, live.live_schemes) >= 0.95 ? "pos" : "warn"}
                />
              )}
            </div>
          </Section>

          <DataAuditSection locked={tokenMissing ? lockedText : undefined} />

          <Section id="dm-settings" title="Settings">
            <Fold
              id="dm-scheduler"
              title="Scheduler"
              status={owner === "dagster" ? "Dagster runs the scheduled syncs" : "The backend runs the scheduled syncs"}
              attention={ownerMut.isError}
            >
              <p className="text-xs" style={muted}>
                {owner === "dagster"
                  ? "Dagster runs the 00:05 refresh, the 10:30 and 23:30 NAV syncs and the hourly catch-up, each in its own container. Move them back only if Dagster is down for a while; the change takes effect at the next slot."
                  : "The backend's own scheduler runs the 00:05 refresh, the 10:30 and 23:30 NAV syncs and the hourly catch-up. Moving them to Dagster gives each run its own container and one history there; the change takes effect at the next slot."}
              </p>
              <button
                type="button"
                disabled={locked || ownerMut.isPending}
                title={locked ? lockedText : undefined}
                onClick={() => ownerMut.mutate(owner === "dagster" ? "api" : "dagster")}
                className="mt-2 rounded-lg px-3 py-1.5 text-xs font-semibold disabled:opacity-50"
                style={secondaryButton}
              >
                {owner === "dagster" ? "Move back to the backend" : "Move to Dagster"}
              </button>
              {ownerMut.isError && <p className="mt-2 text-xs" style={{ color: "var(--mf-danger)" }}>{adminErrorText(ownerMut.error)}</p>}
            </Fold>

            <TerHistoryFold locked={tokenMissing ? lockedText : undefined} />

            <Fold id="dm-factor-proxies" title="Factor proxy funds" status={proxyFold.text} statusColor={proxyFold.color} attention={proxyFold.attention}>
              <FactorProxyEditor
                locked={tokenMissing ? lockedText : undefined}
                lastNavs={quality ? { factor_market_last_nav: quality.factor_market_last_nav, factor_momentum_last_nav: quality.factor_momentum_last_nav } : undefined}
              />
            </Fold>
          </Section>
        </>
      )}
    </AppShell>
  );
}
