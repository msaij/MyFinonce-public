import { apiGet, apiPost } from "./client";

export interface DatabaseStats {
  schemes_count: number;
  nav_count: number;
  amc_count: number;
  category_count: number;
  min_date: string | null;
  max_date: string | null;
  file_size_mb: number;
  db_path: string;
}

export interface Staleness {
  is_stale: boolean;
  current_max_date: string | null;
  expected_date: string | null;
}

export interface SyncHistory {
  last_attempt_at: string | null;
  last_attempt_trigger: string | null;
  last_success_at: string | null;
  last_success_msg: string | null;
  last_failure_at: string | null;
  last_error: string | null;
  total_syncs: number;
  total_failures: number;
}

export interface CostCoverage {
  total_schemes: number;
  ter_official: number;
  ter_auto_synced: number;
  ter_legacy: number;
  ter_unknown: number;
}

/** Coverage over schemes still publishing NAVs, not every scheme ever listed. */
export interface LiveCoverage {
  live_schemes: number;
  listed_schemes: number;
  ter_official: number;
  riskometer: number;
  riskometer_as_of: string | null;
  /** Live schemes whose riskometer is a week or more older than `riskometer_as_of`. */
  riskometer_older?: number;
  /** Live schemes with no Direct/Regular plan at all. Optional because the backend is
   *  restarted separately from a frontend rebuild, and an ops page must not crash on skew. */
  unknown_plan?: number;
  /** Live schemes with no Growth/IDCW option at all (or the undecided "Other"). */
  unknown_option?: number;
  /** Plans with evidence behind them: AMFI's Plan column, or the fund's Direct/Regular NAVs. */
  plan_confirmed?: number;
  /** Plans with no recorded source: set before provenance was tracked, possibly an old guess. */
  plan_unsourced?: number;
  /** Plans read off the scheme name. */
  plan_inferred?: number;
  /** Options with evidence behind them: AMFI's Option column, the reinvestment ISIN, or NAVs. */
  option_confirmed?: number;
  option_unsourced?: number;
  option_inferred?: number;
  /** Live schemes holding a NAV for `nav_expected_date`, the latest trading day AMFI should
   *  have published. Optional for the same version-skew reason as above. */
  nav_current?: number | null;
  nav_expected_date?: string | null;
}

export interface AdminStatus {
  stats: DatabaseStats;
  staleness: Staleness;
  sync_history: SyncHistory;
  ter_sync_history: SyncHistory;
  cost_coverage: CostCoverage;
  live_coverage: LiveCoverage;
  sync_job: SyncJobStatus;
  /** The server's clock (epoch seconds) when it answered, to measure the browser's against. */
  server_time?: number;
  ter_portal_url: string;
  enable_sync_daemon: boolean;
  /** Optional: a backend from before Dagster does not send it (then the API runs them). */
  schedule_owner?: ScheduleOwner;
  /** Where the browser opens Dagster's UI. Optional for the same version-skew reason. */
  dagster_ui_url?: string;
}

/** One step of a full refresh. Each source reports its own outcome: a TER outage must not
 *  read as "your NAVs are stale". */
export interface StepResult {
  ok: boolean;
  message: string;
}

export interface FullRefreshResult {
  ok: boolean;
  trigger: string;
  elapsed_seconds: number;
  nav: StepResult;
  ter: StepResult;
  resolve: {
    ok: boolean;
    reason?: string;
    resolved?: number;
    plan_changed?: number;
    option_changed?: number;
    /** Plans AMFI's file states that the NAVs contradict; left as stated. */
    plan_conflicts?: number;
  };
}

export type SyncJobKind = "full" | "nav" | "ter" | "catchup";

/** One completed sync job, kept in the database so it survives restarts. */
export interface SyncJobRecord {
  kind: SyncJobKind;
  /** "manual", "scheduled_00:05", "scheduled_23:30", "heartbeat", "startup". */
  trigger: string;
  ok: boolean;
  message: string;
  started_at: number;
  finished_at: number;
  elapsed_seconds: number;
  /** How long each step took, in order; absent on records from before it was kept. */
  steps?: { step: string; seconds: number }[];
  /** For a full refresh, the per-step outcome. */
  result: (Partial<FullRefreshResult> & { message?: string; filled?: number }) | null;
}

/** Every sync -- scheduled, catch-up or a button -- runs as a job through one tracker, one
 *  at a time, in the background; the page polls this out of /status. */
export interface SyncJobStatus {
  is_running: boolean;
  kind: SyncJobKind | null;
  label: string | null;
  trigger: string | null;
  step: string;
  started_at: number | null;
  /** When the current step began. */
  step_started_at?: number | null;
  /** How far the current step has got, e.g. "Nov 2026: 52 of 148 pages fetched"; "" when it does not say. */
  step_detail?: string;
  /** When the job last moved (a new step, or a step reporting progress): a stall is judged by this. */
  last_progress_at?: number | null;
  /** Where the running job runs: "api" (the backend) or "dagster" (a run's own container). */
  where?: "api" | "dagster";
  last: Record<SyncJobKind, SyncJobRecord | null>;
}

/** Which scheduler runs the scheduled syncs. Exactly one does; the other skips each tick. */
export type ScheduleOwner = "api" | "dagster";

export interface Verification {
  checked_at: string;
  nav: { rows: number; schemes: number; first_date: string | null; last_date: string | null; expected_date: string | null; lag_days: number | null };
  schemes: { total: number; active: number; unknown_plan: number; unknown_option: number; ter_official: number };
  findings: { level: "warning" | "info"; text: string }[];
}

/** One offending row. `values` carries whatever makes the contradiction visible (the two
 *  TERs of a Direct/Regular pair, the ISIN two codes share), so its keys vary by check. */
export interface AuditSample {
  scheme_code: number | null;
  label: string;
  values: Record<string, string | number | boolean | null>;
}

export interface AuditCheck {
  name: string;
  title: string;
  severity: "error" | "warning" | "info";
  /** "not_run": the check's input does not exist yet. "error": the check's own query failed. */
  status: "pass" | "flagged" | "not_run" | "error";
  count: number | null;
  description: string;
  samples: AuditSample[];
  detail: Record<string, unknown> | null;
  elapsed_ms: number | null;
}

export interface AuditRun {
  /** True until the first audit has been stored; every other field is then empty. */
  empty: boolean;
  run_id: number | null;
  run_at: string | null;
  trigger: string | null;
  elapsed_ms: number | null;
  summary: { errors: number; error_rows: number; warnings: number; infos: number; check_failures: number } | null;
  checks: AuditCheck[];
}

export const getAdminStatus = () => apiGet<AdminStatus>("/api/admin/status");

export const getLatestAudit = () => apiGet<AuditRun>("/api/admin/audit/latest");
export const runAudit = () => apiPost<AuditRun>("/api/admin/audit", {});

/** What a sync button answers. `run_url`: the Dagster run it started, once Dagster owns the schedule. */
export interface SyncStarted {
  success: boolean;
  message: string;
  run_url?: string;
}

export const runFullRefresh = () => apiPost<SyncStarted>("/api/admin/sync/all", {});
export const getVerification = () => apiGet<Verification>("/api/admin/verify");

export const triggerDailySync = () => apiPost<SyncStarted>("/api/admin/sync/daily", {});
export const triggerTerSync = () => apiPost<SyncStarted>("/api/admin/sync/ter", {});
export const recomputeSummary = () => apiPost<SyncStarted>("/api/admin/recompute-summary", {});

/** Moves the scheduled syncs between the backend's scheduler and Dagster's, either way. */
export const setScheduleOwner = (owner: ScheduleOwner) =>
  apiPost<{ success: boolean; owner: ScheduleOwner }>("/api/admin/sync/schedule-owner", { owner });

/** A run of consecutive days, both ends included. */
export interface DayRange {
  start: string;
  end: string;
  days: number;
}

/** A NAV-history backfill in Dagster, counted in days (each batch's days share its run's status). */
export interface NavHistoryBackfill {
  id: string;
  title: string | null;
  /** Dagster's: "REQUESTED" while it runs, then "COMPLETED", "FAILED", "CANCELED"... */
  status: string;
  started_at: number | null;
  finished_at: number | null;
  days: number;
  done: number;
  running: number;
  queued: number;
  failed: number;
  url: string;
}

/** The NAV history since 2006 as Dagster knows it, one day per partition. Days newer than
 *  `settled_through` are left to the 06:00 schedule, which takes each day once it is 3 days old. */
export type NavHistoryStatus =
  | {
      available: true;
      first_day: string;
      settled_through: string;
      total_days: number;
      stored: number;
      fetching: number;
      failed: number;
      missing: number;
      /** Newest first. */
      failed_ranges: DayRange[];
      missing_ranges: DayRange[];
      backfill: NavHistoryBackfill | null;
      last_backfill: NavHistoryBackfill | null;
      links: { partitions: string; job: string; backfills: string; runs: string };
    }
  | { available: false; reason: string };

export const getNavHistory = () => apiGet<NavHistoryStatus>("/api/admin/nav-history");
/** Starts a Dagster backfill of every settled day not stored (missing or failed). */
export const fillMissingNavHistory = () =>
  apiPost<{ success: boolean; days: number; url: string | null; message: string }>("/api/admin/nav-history/fill-missing", {});

/** A run of consecutive months (ISO first days), both ends included. */
export interface MonthRange {
  start: string;
  end: string;
  months: number;
}

/** A TER-history backfill in Dagster, counted in months (one month per run). */
export type TerHistoryBackfill = Omit<NavHistoryBackfill, "days"> & { months: number };

/** The TER history since June 2018 as Dagster knows it, one month per partition. A month
 *  counts once it has settled: the nightly TER sync re-fetches last month through the 3rd,
 *  and the schedule on the 4th then stores it as history. */
export type TerHistoryStatus =
  | {
      available: true;
      first_month: string;
      settled_through: string;
      total_months: number;
      stored: number;
      fetching: number;
      failed: number;
      missing: number;
      /** Newest first. */
      failed_ranges: MonthRange[];
      missing_ranges: MonthRange[];
      backfill: TerHistoryBackfill | null;
      last_backfill: TerHistoryBackfill | null;
      links: { partitions: string; job: string };
    }
  | { available: false; reason: string };

export const getTerHistory = () => apiGet<TerHistoryStatus>("/api/admin/ter-history");
/** Starts a Dagster backfill of every settled month not stored (missing or failed). */
export const fillMissingTerHistory = () =>
  apiPost<{ success: boolean; months: number; url: string | null; message: string }>("/api/admin/ter-history/fill-missing", {});

export const getFactorProxies = () => apiGet<{ proxies: Record<string, number>; defaults: Record<string, number> }>("/api/admin/factor-proxies");
export const setFactorProxies = (body: Record<string, number>) =>
  apiPost<{ success: boolean; proxies: Record<string, number> }>("/api/admin/factor-proxies", body);

/** A unit split or face-value change, recorded with the two NAVs either side. NAVs stay as AMFI
 *  publishes them; `applied` ones are applied when returns are computed (the nav_adjusted view). */
export interface NavSplitEvent {
  scheme_code: number;
  scheme_name: string | null;
  plan_type: string | null;
  option_type: string | null;
  /** The first NAV on the new unit basis. */
  split_date: string;
  prev_nav_date: string;
  prev_nav: number;
  nav: number;
  /** nav / prev_nav: what every earlier NAV is multiplied by. */
  ratio: number;
  nominal_factor: number | null;
  status: "applied" | "review" | "rejected";
  source: "auto" | "manual" | "restore";
  /** Why it was left for review. */
  reason: string | null;
  detected_at: string | null;
  decided_at: string | null;
}

export interface NavSplits {
  events: NavSplitEvent[];
  counts: Record<NavSplitEvent["status"], number>;
}

export const getNavSplits = () => apiGet<NavSplits>("/api/admin/nav-splits");
export const decideNavSplit = (body: { scheme_code: number; split_date: string; status: "applied" | "rejected" }) =>
  apiPost<{ success: boolean; message: string }>("/api/admin/nav-splits/decide", body);
