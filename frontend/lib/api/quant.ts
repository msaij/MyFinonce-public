import { apiGet } from "./client";

export interface PlotlyFigure {
  data: unknown[];
  layout?: Record<string, unknown>;
}

export type BenchMode = "Category Benchmark (Synthesized Peer Average)" | "Nifty 50 Index Fund Proxy" | "Custom Peer Mutual Fund";

export interface QuantSchemeProfile {
  scheme_code: number;
  scheme_name: string;
  /** "Name (Plan - Option) [AMFI code]" -- the app-wide label. */
  display_name?: string;
  fund_house?: string;
  category?: string | null;
  broad_category?: string | null;
  plan_type?: string;
  option_type?: string;
  expense_ratio?: number | null;
  ter_status?: string | null;
  latest_nav?: number | null;
  latest_date?: string | null;
  [key: string]: unknown;
}

export interface QuantCoverage {
  n_trading_days: number;
  actual_start: string;
  actual_end: string;
  is_partial: boolean;
  requested_days: number | null;
}

export interface RiskAdjustedMetrics {
  n_trading_days: number;
  total_days: number;
  total_return_pct: number;
  cagr_pct: number;
  vol_annualized_pct: number;
  vol_daily_pct: number;
  downside_dev_ann_pct: number;
  sharpe_ratio: number;
  sortino_ratio: number;
  calmar_ratio: number | null;
  max_drawdown_pct: number;
  current_drawdown_pct: number;
  var_95_daily_pct: number;
  cvar_95_daily_pct: number;
  [key: string]: number | null;
}

export interface BenchmarkRelativeMetrics {
  beta: number;
  alpha_annualized_pct: number;
  correlation: number;
  r_squared: number;
  tracking_error_pct: number;
  information_ratio: number;
  up_market_capture_pct: number;
  down_market_capture_pct: number;
  capture_ratio: number | null;
  benchmark_cagr_pct: number;
  excess_cagr_pct: number;
  common_trading_days: number;
}

export interface BenchmarkResult {
  label: string;
  available: boolean;
  unavailable_reason: string | null;
  metrics: BenchmarkRelativeMetrics | null;
}

/** The fund's row in the Overview's ranked market for the window (services/quant_service
 *  peer_standing). The peer figures are null for a group under five funds. */
export interface PeerStanding {
  peer_group: string | null;
  peer_count: number | null;
  period_return_pct: number | null;
  peer_median_return_pct: number | null;
  /** Return minus the peer median, in percentage points. */
  return_vs_peers_pp: number | null;
  /** Volatility against the peers' median volatility, in percent: negative is calmer. */
  vol_vs_peers_pct: number | null;
  /** 1 = top quarter of its peers. */
  quartile: number | null;
  peer_percentile: number | null;
  /** lib/overview QUADRANT_LABELS, the same wording the Overview's quadrant uses. */
  quadrant: string | null;
}

export interface PlanFacts {
  /** NAV-based figures count this plan's payouts as losses. */
  is_idcw: boolean;
  /** The same fund and plan with the Growth option, when there is one. */
  growth_twin_code: number | null;
  asset_class: string;
  /** False for debt, liquid, gold: the equity factor model says nothing about them. */
  factors_apply: boolean;
}

export interface QuantFigures {
  cumulative_return: PlotlyFigure | null;
  drawdown: PlotlyFigure | null;
  capture: PlotlyFigure | null;
  rolling_volatility: PlotlyFigure | null;
}

export interface QuantAnalysisResult {
  error?: string;
  profile: QuantSchemeProfile;
  coverage: QuantCoverage;
  metrics: RiskAdjustedMetrics;
  benchmark: BenchmarkResult;
  gross_alpha_pct: number | null;
  rolling_window: number;
  peer_standing: PeerStanding | null;
  plan: PlanFacts;
  figures: QuantFigures;
}

export interface QuantAnalysisParams {
  startDate: string;
  endDate: string;
  benchMode?: BenchMode;
  customPeerCode?: number;
  riskFreeRatePct?: number;
}

export const getQuantAnalysis = (schemeCode: number, params: QuantAnalysisParams) =>
  apiGet<QuantAnalysisResult>(`/api/quant/${schemeCode}`, {
    start_date: params.startDate,
    end_date: params.endDate,
    bench_mode: params.benchMode,
    custom_peer_code: params.customPeerCode,
    risk_free_rate_pct: params.riskFreeRatePct,
  });

export interface FactorAttributionResult {
  alpha_annualized_pct: number;
  /** Keyed market / size / value / momentum; momentum is absent when its proxy is missing. */
  factor_betas: Record<string, number>;
  t_stats: Record<string, number>;
  p_values: Record<string, number>;
  r_squared: number;
  adj_r_squared: number;
  [key: string]: unknown;
}

export interface FactorSource {
  wml_method?: string;
  n_obs?: number;
  disclosure?: string;
  missing?: string[];
  [key: string]: unknown;
}

export interface FactorAttributionResponse {
  scheme_code: number;
  scheme_name: string;
  category: string;
  window: { start: string; end: string; n_trading_days: number };
  source?: FactorSource;
  regression: FactorAttributionResult;
}

export const getFactorAttribution = (schemeCode: number, start: string, end: string, riskFreeRatePct: number) =>
  apiGet<FactorAttributionResponse>(`/api/quant/${schemeCode}/factors`, { start, end, risk_free_rate_pct: riskFreeRatePct });

/** How the fund came through one past crisis (backend stress_testing). */
export interface CrisisReplay {
  id?: string;
  name?: string;
  window_start?: string;
  window_end?: string;
  available?: boolean;
  reason?: string;
  peak_date?: string | null;
  trough_date?: string | null;
  /** null when the fund has no NAVs for the crisis window. */
  max_drawdown_pct: number | null;
  benchmark_drawdown_pct: number | null;
  recovery_days?: number | null;
  recovery_date?: string | null;
  recovered?: boolean;
}

export interface StressTestResponse {
  scheme_code: number;
  scenarios: CrisisReplay[] | Record<string, CrisisReplay>;
  figure: PlotlyFigure | null;
}

export const getStressTest = (schemeCode: number) => apiGet<StressTestResponse>(`/api/quant/${schemeCode}/stress-test`);

export const getFeeDrag = (schemeCode: number, pairedSchemeCode?: number) =>
  apiGet<Record<string, unknown>>(`/api/quant/${schemeCode}/fee-drag`, {
    paired_scheme_code: pairedSchemeCode,
  });

/** The deepest fall in the window, dated (backend compute_tail_risk_metrics' `drawdown`). */
export interface DrawdownDetail {
  max_drawdown_pct: number | null;
  max_drawdown_peak_date: string | null;
  max_drawdown_trough_date: string | null;
  max_drawdown_recovery_date: string | null;
  drawdown_decline_days: number | null;
  drawdown_recovery_days: number | null;
  recovered: boolean;
  longest_underwater_days: number | null;
  is_currently_underwater: boolean;
}

export interface TailRiskResponse {
  tail_risk: { drawdown?: DrawdownDetail; [key: string]: unknown };
}

export const getTailRisk = (schemeCode: number, startDate: string, endDate: string, riskFreeRatePct: number) =>
  apiGet<TailRiskResponse>(`/api/quant/${schemeCode}/tail-risk`, {
    start_date: startDate,
    end_date: endDate,
    risk_free_rate_pct: riskFreeRatePct,
  });
