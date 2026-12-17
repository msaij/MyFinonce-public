import { ApiError, apiDelete, apiGet, apiPatch, apiPost, apiPut, extractErrorMessage } from "./client";

/** A portfolio id, or "all" for the household view. */
export type PortfolioKey = number | "all";

export interface Portfolio {
  id: number;
  name: string;
  owner_label: string | null;
  benchmark_scheme_code: number | null;
  color: string | null;
  notes: string | null;
  archived: boolean;
  created_at: string;
  updated_at: string;
}

export type TxnType =
  | "BUY"
  | "SIP"
  | "REDEEM"
  | "SWITCH"
  | "SWITCH_IN"
  | "SWITCH_OUT"
  | "DIVIDEND_REINVEST"
  | "DIVIDEND_PAYOUT";

/**
 * Ledger row as the API returns it. Money/units/NAV are NUMERIC in Postgres and
 * arrive as exact decimal *strings* -- parse with Number() only for display maths.
 */
export interface Transaction {
  [key: string]: unknown;
  id: number;
  portfolio_id: number;
  scheme_code: number;
  txn_type: Exclude<TxnType, "SWITCH">;
  trade_date: string;
  amount: string;
  units: string;
  nav: string;
  nav_source: "amfi_auto" | "user";
  stamp_duty: string;
  switch_group: string | null;
  notes: string | null;
  deleted_at: string | null;
  scheme_name?: string | null;
  plan_type?: string | null;
  option_type?: string | null;
  /** "Fund name (Direct - Growth) [AMFI code]", the app-wide label. */
  display_name?: string;
}

export interface TransactionDraft {
  portfolio_id: number;
  scheme_code: number;
  txn_type: TxnType;
  trade_date: string;
  amount?: number | null;
  units?: number | null;
  nav?: number | null;
  apply_stamp_duty?: boolean;
  redeem_all?: boolean;
  switch_to_scheme_code?: number | null;
  /** The owner has checked a typed NAV that is far from AMFI's against their statement. */
  nav_confirmed?: boolean;
  notes?: string | null;
}

/** A transaction the ledger can't replay as it stands (a redemption of units never held,
 *  a switch leg without its partner). `code` "nav_unconfirmed": a typed NAV to confirm. */
export interface LedgerErrorItem {
  txn_id: number | null;
  scheme_code: number;
  trade_date: string;
  message: string;
  portfolio_id?: number;
  code?: string;
}

export interface PreviewResult {
  ok: boolean;
  error: string | null;
  errors: LedgerErrorItem[];
  rows: Transaction[];
  warnings: string[];
  units_held_after?: Record<string, number>;
}

export interface PositionFlags {
  stale_nav: boolean;
  regular_plan: boolean;
  split_adjusted: boolean;
  /** Held, but with no NAV to value it at: left out of the totals. */
  unpriced?: boolean;
  /** Only the fallback price lookup had this fund, which has no previous NAV: no 1D move. */
  no_day_change?: boolean;
}

/** How a fund's "Earning now" rate is read off its NAVs. */
export type EarningNowMethod = "accrual" | "trend" | "trailing";

export interface Position {
  [key: string]: unknown;
  scheme_code: number;
  scheme_name: string | null;
  display_name: string;
  fund_house: string | null;
  category: string | null;
  broad_category: string | null;
  plan_type: string | null;
  option_type: string | null;
  expense_ratio: number | null;
  ter_status: string | null;
  units: number;
  avg_cost_nav: number | null;
  cost_basis: number;
  latest_nav: number | null;
  latest_date: string | null;
  current_value: number;
  /** null for a fund with no NAV to value it at (flags.unpriced). */
  unrealised_gain: number | null;
  unrealised_pct: number | null;
  realised_gain: number;
  dividend_income: number;
  dividend_reinvested?: number;
  stamp_duty: number;
  total_invested: number;
  total_redeemed: number;
  /** Rupee move on the units held at the previous close; units bought on the latest NAV date earn nothing yet. */
  day_change: number;
  /** What those units were worth at the previous close: the base of the 1-day %. */
  day_base?: number;
  /** The NAV date the 1D move starts from: the day before latest_date, or earlier after a gap. */
  prev_nav_date?: string | null;
  /** Market days the 1D move spans: 1 for an ordinary move (a weekend or holiday included),
   *  more when the fund skipped NAVs or publishes weekly; 0 for a liquid fund's weekend day. */
  move_market_days?: number | null;
  /** What the fund earns at today's rates, annualised (see earning_now_method); null for
   *  equity funds and funds younger than their window. */
  earning_now_pct?: number | null;
  earning_now_per_day?: number | null;
  /** How the rate was read: "accrual" = the interest in its weekend NAV moves (liquid and
   *  overnight funds), "trend" = a line through 60 days of NAVs (arbitrage funds),
   *  "trailing" = 30 days of NAV growth (everything else). */
  earning_now_method?: EarningNowMethod | null;
  /** The span the rate was read from: the first weekend day to the last for "accrual",
   *  the first NAV date to the latest otherwise. */
  earning_now_from?: string | null;
  earning_now_to?: string | null;
  /** Set when another fund held in the same SEBI category earns noticeably more. */
  earning_now_behind?: { pp: number; than: string; rupees_per_year: number } | null;
  /** Selling the whole holding at the latest NAV: what you would receive (after STT). */
  sell_now_value?: number | null;
  /** STT on that sale: 0.001% for equity-oriented funds, else 0. */
  sell_now_stt?: number | null;
  /** What you would be up after selling, against the cash paid in (stamp duty included). */
  sell_now_profit?: number | null;
  /** "exchange_traded": an ETF or closed-ended scheme, sold at market price; no estimate. */
  sell_now_note?: string | null;
  xirr_pct: number | null;
  xirr_note: "too_short" | "no_flows" | "no_solution" | null;
  /** ISO date a withheld XIRR will start to show. */
  xirr_available_on: string | null;
  weight_pct: number | null;
  /** SEBI category without AMFI's section prefix ("Liquid Fund"). */
  sebi_category: string | null;
  asset_class: string;
  /** SEBI riskometer label, e.g. "Low to Moderate". */
  riskometer: string | null;
  /** Value x TER: what the expense ratio costs a year at today's value. */
  annual_fee: number | null;
  first_date: string | null;
  txn_count: number;
  portfolio_ids: number[];
  is_closed: boolean;
  flags: PositionFlags;
}

export interface HoldingsKpis {
  current_value: number;
  invested: number;
  unrealised_gain: number;
  unrealised_pct: number | null;
  realised_gain: number;
  dividend_income: number;
  stamp_duty: number;
  total_gain: number;
  /** Total gain on the cash actually put in, net of withdrawals; null once more came out than went in. */
  total_gain_pct: number | null;
  net_contributed: number;
  xirr_pct: number | null;
  xirr_note: string | null;
  /** ISO date a withheld XIRR will start to show; null when it already shows. */
  xirr_available_on: string | null;
  first_investment_date: string | null;
  /** Average days each rupee put in has been invested (to the valuation date, or to the
   *  redemption that took it out, oldest first), weighted by amount. */
  avg_days_invested: number | null;
  /** Calendar days from the first investment to the valuation date. */
  days_since_first_investment: number | null;
  /** Time-weighted return since the first investment, not annualised. */
  twr_since_start_pct: number | null;
  benchmark_since_start_pct: number | null;
  excess_since_start_pp: number | null;
  benchmark_name: string | null;
  /** Your gain minus what the same cash, on the same dates, would have made in the peers. */
  gain_vs_peers?: number | null;
  peer_gain?: number | null;
  /** What the money earns at today's rates: the funds' days weighted by value and compounded
   *  to a year, over cash-like and debt funds (equity has no meaningful monthly rate). */
  earning_now_pct?: number | null;
  /** That rate on today's value, in rupees a day. */
  earning_now_per_day?: number | null;
  /** Share of the portfolio's value the rate covers. */
  earning_now_coverage_pct?: number | null;
  /** Days each method looks back over. */
  earning_now_windows?: Record<EarningNowMethod, number>;
  /** Selling everything at the latest NAVs: received, STT, and profit (estimated funds only). */
  sell_now_value?: number | null;
  sell_now_stt?: number | null;
  sell_now_profit?: number | null;
  /** Funds left out of those totals because they are sold on the exchange. */
  sell_now_excluded?: number;
  /** The oldest latest-NAV date among funds held (non-stale); below as_of while some funds
   *  have not published the newest date yet. */
  oldest_nav_date?: string | null;
  day_change: number;
  day_change_pct: number | null;
  day_benchmark_pct: number | null;
  /** Value-weighted TER over the funds that have one (see ter_coverage_pct). */
  weighted_ter_pct: number | null;
  annual_fee: number | null;
  /** Share of today's value whose fund has a TER on record. */
  ter_coverage_pct: number | null;
  open_positions: number;
  transactions: number;
  /** Transactions the replay could not apply; every figure leaves them out. */
  ledger_errors?: LedgerErrorItem[];
  /** Held funds with no NAV, left out of value, invested and gain. */
  unpriced_funds?: number;
  /** Held funds whose 1-day move is unknown. */
  funds_without_day_change?: number;
  /** Categories whose peer returns failed to load just now; "vs peers" figures leave them out. */
  peer_comparison_incomplete?: string[];
}

/** What the automatic ledger backup last did. The owner is never asked to take one. */
export interface BackupStatus {
  automatic: boolean;
  /** The backup folder as the owner sees it on their disk. */
  folder: string;
  every_minutes: number;
  last_backup_at: string | null;
  last_file: string | null;
  changed_since_backup: boolean;
  /** Set while the latest attempt failed; cleared by the next copy that succeeds. */
  error: string | null;
  error_at: string | null;
}

export interface HoldingsSummary {
  portfolio_ids: number[];
  as_of: string | null;
  kpis: HoldingsKpis;
  positions: Position[];
}

export interface TerContext {
  ter_pct: number | null;
  breakdown: { base_expense_ratio?: number; brokerage_cost_pct?: number; transaction_cost_pct?: number; statutory_levies_pct?: number } | null;
  as_of: string | null;
  category_spread: { peers: number; p10: number; median: number; p90: number } | null;
  status: "ok" | "high" | "low" | "inconsistent" | "unverified" | "missing";
  reason: string | null;
}

export interface PositionDetail {
  position: Position | null;
  ter: TerContext | null;
  lots: { portfolio_id: number; txn_id: number; date: string; units: number; cost: number; cost_nav: number | null }[];
  transactions: (Transaction & { effective_units: number; units_scale: number; balance_units: number })[];
  nav_series: { date: string; nav: number }[];
  /** This fund's transactions the replay could not apply. */
  ledger_errors?: LedgerErrorItem[];
}

export interface PeriodReturn {
  label: string;
  start: string;
  annualised: boolean;
  twr_pct: number | null;
  benchmark_pct: number | null;
  excess_pct: number | null;
  xirr_pct: number | null;
}

export interface Performance {
  empty: boolean;
  as_of?: string;
  series?: {
    dates: string[];
    value: (number | null)[];
    invested: (number | null)[];
    twr_index: (number | null)[];
    benchmark_index: (number | null)[] | null;
  };
  benchmark?: {
    scheme_code: number | null;
    scheme_name: string | null;
    /** "category_blend": each fund vs its SEBI category average; "scheme": a benchmark you chose. */
    kind: "scheme" | "category_blend";
    components: { category: string; weight_pct: number }[];
  };
  periods?: PeriodReturn[];
  attribution?: {
    total_gain: number;
    gross_gain: number;
    gross_loss: number;
    holdings: {
      scheme_code: number;
      scheme_name: string | null;
      gain: number;
      end_value: number;
      /** Share of the gross gain (winners sum to 100) or of the gross loss (losers sum to -100). */
      gain_share_pct: number;
      /** Share of today's portfolio value; 0 for a fund fully exited. */
      weight_pct: number | null;
    }[];
  };
}

export interface AllocationBucket {
  bucket: string;
  value: number;
  weight_pct: number;
}

export interface PortfolioSplit extends AllocationBucket {
  portfolio_id: number;
  fund_count: number;
  by_asset_class: Record<string, number>;
}

export interface AllocationHolding {
  scheme_code: number;
  scheme_name: string | null;
  asset_class: string;
  category: string | null;
  fund_house: string | null;
  riskometer: string | null;
  value: number;
  weight_pct: number | null;
}

export interface Allocation {
  total_value: number;
  /** Weights are by market value today (units x latest NAV). */
  basis: "current_value";
  as_of: string | null;
  by_asset_class: AllocationBucket[];
  by_category: AllocationBucket[];
  by_amc: AllocationBucket[];
  by_plan: AllocationBucket[];
  by_option: AllocationBucket[];
  /** Household view with 2+ portfolios only. */
  by_portfolio: PortfolioSplit[] | null;
  holdings: AllocationHolding[];
  concentration: {
    hhi: number | null;
    effective_funds: number | null;
    top1_pct: number | null;
    top3_pct: number | null;
    fund_count: number;
    amc_count: number;
    top_amc: string | null;
    top_amc_pct: number | null;
  };
  asset_classes: string[];
}

export interface RiskMetrics {
  [key: string]: number | null | undefined;
  cagr_pct: number;
  vol_annualized_pct: number;
  sharpe_ratio: number;
  sortino_ratio: number;
  calmar_ratio: number | null;
  max_drawdown_pct: number;
  current_drawdown_pct: number;
  var_95_daily_pct: number;
  cvar_95_ann_pct: number;
  cf_var_99_daily_pct: number;
}

export interface HoldingsRisk {
  empty: boolean;
  insufficient?: boolean;
  message?: string;
  /** "realised": your own track record; "current_mix": today's weights replayed over the funds' history. */
  basis?: "realised" | "current_mix";
  basis_note?: string | null;
  /** obs_per_year is the series' own sampling rate -- ~365 when liquid funds (which price
   *  every calendar day) set the grid, ~252 for a trading-day series. Every annualised
   *  figure on the page is scaled by it, so anything that explains one must use it too. */
  window?: { start: string; end: string; n_trading_days: number; obs_per_year?: number };
  risk_free_pct?: number;
  /** SEBI's riskometer for each held fund, and where the money sits on the scale. Present
   *  even when `insufficient`: it needs no price history. */
  riskometer?: Riskometer;
  metrics?: RiskMetrics;
  benchmark?: { scheme_code: number | null; scheme_name: string | null };
  relative?: {
    beta: number;
    alpha_annualized_pct: number;
    r_squared: number;
    tracking_error_pct: number;
    information_ratio: number;
    up_market_capture_pct: number;
    down_market_capture_pct: number;
  } | null;
  /** coverage_pct: on the hypothetical current-mix basis, the share of today's money whose
   *  funds already existed on each date; null on the realised basis, which is 100% by definition. */
  drawdown?: { dates: string[]; drawdown_pct: number[]; rolling_vol_pct: (number | null)[]; coverage_pct?: (number | null)[] | null };
  holdings?: {
    available: boolean;
    reason?: string;
    window_start?: string;
    n_days?: number;
    codes?: number[];
    names?: string[];
    correlation?: number[][];
    risk_contributions?: { scheme_code: number; scheme_name: string; weight_pct: number; risk_pct: number }[];
    portfolio_vol_pct?: number;
    effective_funds?: number;
    effective_bets?: number;
    redundant_pairs?: { a: number; a_name: string; b: number; b_name: string; correlation: number; category: string }[];
    excluded_short_history?: number[];
  };
}

export interface Riskometer {
  available: boolean;
  reason?: string;
  levels?: string[];
  funds?: { scheme_code: number; scheme_name: string; level: string | null; rank: number | null; weight_pct: number; as_of: string | null }[];
  distribution?: { level: string; rank: number; weight_pct: number }[];
  /** Money-weighted position on the 1-6 scale; a summary, not an official SEBI figure. */
  weighted_rank?: number;
  portfolio_level?: string;
  highest?: { level: string; scheme_name: string; weight_pct: number };
  /** Share of your money in funds AMFI has published a riskometer for. */
  coverage_pct?: number;
  as_of?: string | null;
}

export interface HoldingsFactors {
  empty: boolean;
  basis?: "realised" | "current_mix";
  basis_note?: string | null;
  unavailable?: boolean;
  reason?: string;
  window?: { start: string; end: string };
  regression?: {
    alpha_annualized_pct: number;
    r_squared: number;
    factor_betas: Record<string, number>;
    p_values: Record<string, number>;
    systematic_risk_pct: number;
    idiosyncratic_risk_pct: number;
    waterfall_data: { labels: string[]; values: number[]; measures: ("relative" | "total")[]; text?: string[] };
    n_observations: number;
  };
}

export interface StressScenario {
  id: string;
  name: string;
  window_start: string;
  window_end: string;
  /** What happened in markets during this window. */
  description?: string | null;
  available: boolean;
  reason: string | null;
  drawdown_pct: number | null;
  benchmark_drawdown_pct: number | null;
  rupee_impact: number | null;
  recovery_days: number | null;
  recovered: boolean | null;
  downside_beta: number | null;
  coverage_pct: number;
}

export interface HoldingsStress {
  empty: boolean;
  hypothetical?: boolean;
  current_value?: number;
  scenarios?: StressScenario[];
  parametric?: {
    available: boolean;
    /** Why it is missing: "insufficient_history", "no_factor_data" or "model_failed". */
    reason?: string;
    detail?: string;
    betas?: Record<string, number>;
    total_return_impact_pct?: number;
    rupee_impact?: number;
    projected_capital?: number;
    factor_impacts_pct?: Record<string, number>;
  };
}

export interface MonteCarlo {
  empty: boolean;
  insufficient?: boolean;
  years?: number;
  /** The horizon actually simulated, in calendar days. */
  horizon_days?: number;
  initial_value?: number;
  /** Simulation step indices. Steps are drawn at the series' own frequency, so they convert
   *  to years with obs_per_year -- dividing by 252 stretched a "1Y" run to 1.45 years. */
  days?: number[];
  obs_per_year?: number;
  p5?: number[];
  p25?: number[];
  p50?: number[];
  p75?: number[];
  p95?: number[];
  prob_profit_pct?: number;
  median_terminal?: number;
}

export interface Shocks {
  market: number;
  size: number;
  value: number;
  momentum: number;
}

export interface Insight {
  kind: string;
  severity: "danger" | "warning" | "info";
  title: string;
  detail: string;
  scheme_codes: number[];
  numbers: Record<string, unknown>;
}

export interface SipMandate {
  id: number;
  portfolio_id: number;
  scheme_code: number;
  amount: string;
  day_of_month: number;
  start_date: string;
  end_date: string | null;
  step_up_pct: string;
  active: boolean;
  notes: string | null;
  scheme_name: string | null;
  current_amount: number;
  instalments_recorded: number;
  instalments_pending: number;
  upcoming: { date: string; amount: number }[];
  paused_since: string | null;
}

export interface GenerateResult {
  mandate_id: number;
  count: number;
  total_amount: number;
  rows: Transaction[];
  skipped: { scheduled_date: string; reason: string }[];
  written: boolean;
}

export interface Goal {
  id: number;
  name: string;
  target_amount: string;
  /** The day target_amount was stated in "today's money"; inflation runs from here. */
  amount_as_of: string;
  target_date: string;
  inflation_pct: string;
  notes: string | null;
  archived: boolean;
  portfolio_ids: number[];
}

/** A goal's median outcome as a gain (see holdings_planning.goal_status). */
export interface MedianOutcome {
  /** Today's value plus everything still to be invested before the target date. */
  money_in: number;
  still_to_invest: number;
  /** Median outcome minus money_in. */
  gain: number;
  gain_pct: number | null;
  /** Money-weighted yearly rate (XIRR on the projection). */
  rate_pct: number | null;
  p10: number;
  p90: number;
  /** All cash put in: since the first investment, plus what is still to be invested. */
  put_in_total: number;
  gain_since_start: number;
  /** Median outcome minus the inflated target. */
  vs_target: number;
}

export interface GoalStatus {
  goal: Goal;
  state: "projected" | "no_portfolios" | "reached" | "past_due" | "insufficient_history";
  years_left: number;
  current_value?: number;
  amount_as_of?: string;
  /** The goal's amount in today's rupees. */
  target_today?: number;
  /** The goal's amount in rupees of the target date. */
  target_future?: number;
  inflation_pct?: number;
  /** What the running SIP mandates invest a month now. */
  current_sip?: number;
  /** The what-if: a flat extra amount a month on top of the mandates. */
  extra_sip?: number;
  /** Everything the mandates will still invest before the target date. */
  sip_total_to_come?: number;
  months?: number;
  n_simulations?: number;
  progress_pct?: number | null;
  probability_pct?: number;
  median_terminal?: number;
  median_outcome?: MedianOutcome;
  required_sip?: { p50: number; p75: number; p90: number };
  projection?: { month: number[]; p10: number[]; p50: number[]; p90: number[]; contributed: number[] };
}

export interface AlertRule {
  id: number;
  portfolio_id: number | null;
  kind: "drawdown" | "stale_nav" | "regular_plan";
  threshold: string | null;
  active: boolean;
}

export interface HoldingAlert {
  id: number;
  rule_id: number;
  severity: "danger" | "warning" | "info";
  message: string;
  fired_at: string;
  ack_at: string | null;
}

const base = "/api/holdings";

/** `unavailable`: checks that could not run this time ("drawdown", "overlap"). */
export const getInsights = (pid: PortfolioKey) =>
  apiGet<{ insights: Insight[]; as_of: string | null; unavailable?: string[] }>(`${base}/portfolios/${pid}/insights`);

export const listSipMandates = (pid: PortfolioKey) => apiGet<SipMandate[]>(`${base}/portfolios/${pid}/sip-mandates`);
export const createSipMandate = (body: {
  portfolio_id: number;
  scheme_code: number;
  amount: number;
  day_of_month: number;
  start_date: string;
  end_date?: string | null;
  step_up_pct?: number;
}) => apiPost<SipMandate>(`${base}/sip-mandates`, body);
export const updateSipMandate = (id: number, body: Partial<{ active: boolean; amount: number; end_date: string | null; step_up_pct: number }>) =>
  apiPatch<SipMandate>(`${base}/sip-mandates/${id}`, body);
export const generateInstalments = (id: number, confirm: boolean) =>
  apiPost<GenerateResult>(`${base}/sip-mandates/${id}/generate?confirm=${confirm}`, {});

export const listGoals = (includeArchived = false) => apiGet<Goal[]>(`${base}/goals`, { include_archived: includeArchived || undefined });
export const saveGoal = (id: number | null, body: { name: string; target_amount: number; target_date: string; inflation_pct: number; portfolio_ids: number[]; archived?: boolean }) =>
  id === null ? apiPost<Goal>(`${base}/goals`, body) : apiPut<Goal>(`${base}/goals/${id}`, body);
export const deleteGoal = (id: number) => apiDelete<{ deleted: number }>(`${base}/goals/${id}`);
export const getGoalStatus = (id: number, sip?: number | null, signal?: AbortSignal) =>
  apiGet<GoalStatus>(`${base}/goals/${id}/status`, { sip: sip ?? undefined }, signal);

export const listAlertRules = () => apiGet<{ rules: AlertRule[]; kinds: Record<string, string> }>(`${base}/alert-rules`);
/** `evaluated` false: the rule is saved, but checking it against today's data failed; the
 *  next NAV sync checks it again. */
export const createAlertRule = (body: { kind: AlertRule["kind"]; portfolio_id: number | null; threshold?: number | null }) =>
  apiPost<AlertRule & { evaluated: boolean }>(`${base}/alert-rules`, body);
export const deleteAlertRule = (id: number) => apiDelete<{ deleted: number }>(`${base}/alert-rules/${id}`);
export const listAlerts = (unacked = false) => apiGet<{ alerts: HoldingAlert[]; unacked: number }>(`${base}/alerts`, { unacked: unacked || undefined });
export const getAlertCount = () => apiGet<{ unacked: number }>(`${base}/alerts/count`);
export const ackAlerts = (ids?: number[]) => apiPost<{ acknowledged: number }>(`${base}/alerts/ack`, { ids: ids ?? null });

export const getHoldingsRisk = (pid: PortfolioKey) => apiGet<HoldingsRisk>(`${base}/portfolios/${pid}/risk`);
export const getHoldingsFactors = (pid: PortfolioKey) => apiGet<HoldingsFactors>(`${base}/portfolios/${pid}/factors`);
export const getHoldingsStress = (pid: PortfolioKey, s: Shocks, signal?: AbortSignal) =>
  apiGet<HoldingsStress>(`${base}/portfolios/${pid}/stress`, {
    shock_market: s.market,
    shock_size: s.size,
    shock_value: s.value,
    shock_momentum: s.momentum,
  }, signal);
/** `horizonDays`: calendar days from today, 30 (one month) to 1826 (five years). */
export const getMonteCarlo = (pid: PortfolioKey, horizonDays: number, signal?: AbortSignal) =>
  apiGet<MonteCarlo>(`${base}/portfolios/${pid}/monte-carlo`, { days: horizonDays }, signal);


export const getPerformance = (pid: PortfolioKey) => apiGet<Performance>(`${base}/portfolios/${pid}/performance`);
export const getAllocation = (pid: PortfolioKey) => apiGet<Allocation>(`${base}/portfolios/${pid}/allocation`);

export const listPortfolios = (includeArchived = false) =>
  apiGet<Portfolio[]>(`${base}/portfolios`, { include_archived: includeArchived || undefined });
export const createPortfolio = (body: { name: string; owner_label?: string | null; color?: string | null }) =>
  apiPost<Portfolio>(`${base}/portfolios`, body);
export const updatePortfolio = (id: number, body: Partial<Pick<Portfolio, "name" | "owner_label" | "color" | "notes" | "archived">>) =>
  apiPatch<Portfolio>(`${base}/portfolios/${id}`, body);
export const archivePortfolio = (id: number) => apiDelete<Portfolio>(`${base}/portfolios/${id}`);

export const getHoldingsSummary = (pid: PortfolioKey) => apiGet<HoldingsSummary>(`${base}/portfolios/${pid}/summary`);
export const getPositionDetail = (pid: PortfolioKey, code: number) =>
  apiGet<PositionDetail>(`${base}/portfolios/${pid}/positions/${code}`);
/** One trailing window on the Holdings tab. Counted in NAV days, and time-weighted, so
 *  money paid in during the window is not mistaken for a gain. */
export interface RecentChangeWindow {
  days: number;
  available: boolean;
  start: string | null;
  change_pct: number | null;
  avg_daily_pct: number | null;
  gain: number | null;
  /** The same window of the peer benchmark the Performance tab plots. */
  benchmark_change_pct: number | null;
  /** Portfolio minus benchmark, in percentage points. */
  excess_pp: number | null;
  nav_days_held: number;
  /** NAV days still to go before this window can be shown; 0 once it is available. */
  days_needed: number;
}

export interface RecentChanges {
  empty: boolean;
  as_of?: string;
  benchmark_name?: string | null;
  windows: RecentChangeWindow[];
  /** The newest NAV date of any held fund, and the funds (and share of money) not at it yet. */
  latest_nav_date?: string;
  awaiting_funds?: number;
  awaiting_value_pct?: number;
}

export const getRecentChanges = (pid: PortfolioKey) =>
  apiGet<RecentChanges>(`${base}/portfolios/${pid}/recent-changes`);

/** One calendar month of the market gain, from the last NAV of the month before (`start`,
 *  null for the month the portfolio opened) to the month's own last NAV (`end`). */
export interface MonthEarnings {
  /** "YYYY-MM". */
  month: string;
  start: string | null;
  end: string;
  nav_days: number;
  gain: number;
  change_pct: number | null;
  benchmark_change_pct: number | null;
  excess_pp: number | null;
}

export interface MonthlyEarnings {
  empty: boolean;
  /** The newest NAV's year; `months` covers it from the first investment on. */
  year?: number;
  as_of?: string;
  benchmark_name?: string | null;
  months: MonthEarnings[];
}

export const getMonthlyEarnings = (pid: PortfolioKey) =>
  apiGet<MonthlyEarnings>(`${base}/portfolios/${pid}/monthly-earnings`);

export const listTransactions = (pid: PortfolioKey, includeDeleted = false) =>
  apiGet<Transaction[]>(`${base}/portfolios/${pid}/transactions`, { include_deleted: includeDeleted || undefined });

export const previewTransaction = (draft: TransactionDraft, replaceTxnId?: number, signal?: AbortSignal) =>
  apiPost<PreviewResult>(`${base}/transactions/preview`, { ...draft, replace_txn_id: replaceTxnId ?? null }, signal);
export const addTransaction = (draft: TransactionDraft) =>
  apiPost<{ transactions: Transaction[]; warnings: string[] }>(`${base}/transactions`, draft);
export const editTransaction = (id: number, draft: TransactionDraft) =>
  apiPatch<{ transaction: Transaction; warnings: string[] }>(`${base}/transactions/${id}`, draft);
export const deleteTransaction = (id: number) => apiDelete<{ deleted_ids: number[] }>(`${base}/transactions/${id}`);
export const restoreTransaction = (id: number) => apiPost<{ restored_ids: number[] }>(`${base}/transactions/${id}/restore`, {});

export const exportCsvUrl = (pid: PortfolioKey) => `${base}/portfolios/${pid}/export.csv`;
export const backupUrl = `${base}/backup.json`;
export const getBackupStatus = () => apiGet<BackupStatus>(`${base}/backup-status`);

/** Downloads the backup as a file. A fetch rather than a link: a link that fails navigates
 *  the tab to the raw error, while this throws an ApiError the page can show. */
export async function downloadBackup(): Promise<void> {
  const res = await fetch(backupUrl);
  if (!res.ok) throw new ApiError(res.status, await extractErrorMessage(res));
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = `myfinonce-holdings-backup-${new Date().toISOString().slice(0, 10)}.json`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export const restoreBackup = (payload: unknown) =>
  apiPost<{ portfolios: number; holding_transactions: number }>(`${base}/restore`, payload);
