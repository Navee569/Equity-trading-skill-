export type Status = string | null | undefined;

export interface MarketMetrics {
  day_volume?: number;
  turnover_inr?: number;
  range_pct?: number;
  vwap?: number;
  spread_pct?: number | null;
  ma20?: number | null;
  rsi14?: number | null;
  atr14?: number | null;
}

export interface Candidate {
  ticker: string;
  status?: string;
  setup?: string;
  metrics?: MarketMetrics;
  checks?: string[];
  feed_details?: string[];
  last_verified_at?: string;
  five_minute_status?: string;
  five_minute_reason?: string;
  breakout_level?: number | null;
  five_minute_last_close?: number | null;
  distance_pct?: number | null;
  trigger_at?: string | null;
  five_minute_provider?: string;
  one_minute_provider?: string;
  quote_provider?: string;
}

export interface Signal {
  id: string;
  ticker: string;
  status: string;
  display_status?: string;
  paper_reason?: string | null;
  trigger_at?: string;
  recorded_at?: string;
  quote_price?: number;
  opening_range_high?: number;
  source_5m?: string;
  source_1m?: string;
  metrics?: MarketMetrics;
}

export interface Assessment {
  stance?: string;
  reasoning?: string;
  risk_concerns?: string[];
  challenges?: string[];
  confidence?: number;
}

export interface AnalystRecord {
  analyst_id: string;
  phase?: string;
  assessment: Assessment;
}

export interface CompanyContext {
  evidence_id: string;
  ticker: string;
  kind: string;
  observed_at: string;
  source_url: string;
  summary: string;
  verification: string;
}

export interface Decision {
  signal_id: string;
  ticker: string;
  instrument_id?: string;
  rank?: number;
  score?: number;
  outcome?: string;
  decided_at?: string;
  valid_until?: string;
  evidence_at?: string;
  evidence_ids?: string[];
  reasoning?: string;
  overall_reasoning?: string;
  risk_concerns?: string[];
  entry_conditions?: string[];
  analyses?: AnalystRecord[];
  debate?: AnalystRecord[];
  company_context?: CompanyContext[];
  context_sources?: Record<string, string>;
}

export interface Position {
  ticker: string;
  instrument_id?: string;
  quantity: number;
  average_cost_inr: number;
  cost_basis_inr?: number;
  stop_inr?: number;
  trailing_stop_inr?: number;
  target_inr?: number;
  initial_fill_inr?: number;
  initial_stop_inr?: number;
  catastrophe_stop_inr?: number;
  initial_risk_inr?: number;
  entry_fees_inr?: number;
  exit_mode?: string;
  strategy_version?: string;
  mark_price_inr?: number | null;
  mark_at?: string;
  mark_fresh?: boolean;
  opened_at?: string;
}

export interface PaperOrder {
  id: string;
  ticker: string;
  side: string;
  quantity: number;
  filled_quantity: number;
  status: string;
  reserved_inr?: number;
  submitted_at?: string;
  reasons?: string[];
  reason?: string;
}

export interface Trade {
  ticker: string;
  quantity: number;
  entry_price_inr: number;
  exit_price_inr: number;
  net_pnl_inr: number;
  reason: string;
  closed_at: string;
}

export interface Daily {
  date: string;
  starting_cash_inr: number;
  ending_cash_inr: number;
  realized_net_pnl_inr: number;
  total_modeled_charges_inr: number;
  simulated_fills: number;
  open_positions_at_day_end: number;
  end_of_day_equity_inr: number | null;
}

export interface Balance {
  status: string;
  cash_inr: number;
  reserved_inr: number;
  available_cash_inr: number;
  open_positions: number;
}

export interface PaperDecision {
  signal_id: string;
  ticker: string;
  processed_at: string;
  stage: string;
  status: string;
  reason: string;
  age_seconds?: number;
  provider_1m?: string;
  provider_5m?: string;
  quote_provider?: string;
  one_bar_start?: string;
  five_bar_start?: string;
  one_close?: number;
  five_close?: number;
  quote_price?: number;
  opening_high?: number;
  signal_opening_high?: number;
  spread_pct?: number;
  spread_limit_pct?: number;
  sector?: string;
  risk_reasons?: string[];
}

export interface AgentConfig {
  id: string;
  provider: string;
  model: string | null;
  role: string;
  enabled: boolean;
  instructions: string;
  timeout_seconds: number;
  max_retries: number;
  max_prompt_chars: number;
  max_answer_chars: number;
  reasoning?: string;
  free_tier_confirmed?: boolean;
  max_calls_per_day?: number;
  max_tokens_per_day?: number;
}

export interface AIConfig {
  analysts: AgentConfig[];
  judge: AgentConfig;
  max_debate_rounds: number;
  max_candidates_per_cycle: number;
  max_calls_per_day: number;
  max_estimated_tokens_per_day: number;
  max_evidence_age_seconds: number;
  max_decision_valid_seconds: number;
  poll_seconds: number;
}

export interface PaperConfig {
  mode: 'PAPER_ONLY';
  ai_debate_enabled: boolean;
  initial_capital_inr: number;
  max_open_positions: number;
  max_portfolio_exposure_pct: number;
  max_sector_exposure_pct: number;
  max_daily_realized_loss_inr: number;
  max_spread_pct: number;
  max_quote_age_seconds: number;
  max_entry_move_pct: number;
  max_volume_participation_pct: number;
  slippage_bps_per_side: number;
  modeled_cost_bps_per_side: number;
  fixed_fee_inr_per_fill: number;
  risk_fee_buffer_inr: number;
  reward_risk: number;
  trailing_pct: number;
  flat_by_ist: string;
  poll_seconds: number;
  risk_limits: Record<string, number | string | string[]>;
  cost_schedule: Record<string, string | number>;
}

export interface MarketConfig {
  broad_batch_size: number;
  detailed_batch_size: number;
  max_candidates: number;
  candidate_ttl_minutes: number;
  min_price: number;
  min_broad_volume: number;
  min_turnover_inr: number;
  min_range_pct: number;
  max_range_pct: number;
  max_spread_pct: number;
  max_signal_age_minutes: number;
}

export interface NotificationConfig {
  browser_events: boolean;
  show_feed_warnings: boolean;
}



export interface NseLiveExecutionStatus {
  as_of: string;
  status: 'VERIFIED_CONTINUOUS_CASH_WINDOW' | 'NO_VERIFIED_EXECUTION_WINDOW';
  market_status: string | null;
  reason: string;
  observed_at: string | null;
  session_kind: 'NORMAL' | 'SPECIAL' | null;
  continuous_start_at: string | null;
  continuous_end_at: string | null;
  instrument_specific_eligibility_verified: false;
  per_ticker_fresh_quote_and_depth_required: true;
  paper_only: true;
  live_orders_enabled: false;
  orders_possible: false;
}

export interface NseNextSession {
  status: 'VERIFIED' | 'PROVISIONAL' | 'UNAVAILABLE';
  exchange: 'NSE';
  segment: 'EQUITY_CASH';
  timezone: 'Asia/Kolkata';
  as_of: string;
  calendar_health: 'FRESH' | 'STALE' | 'OFFLINE';
  calendar_retrieved_at: string | null;
  display_only: true;
  execution_calendar_unchanged: true;
  execution_authorization: {
    state: 'NOT_AUTHORIZED_BY_CALENDAR';
    scope: 'DISPLAY_ONLY';
    paper_execution_granted_by_calendar: false;
    live_execution_granted_by_calendar: false;
    security_specific_eligibility_verified: false;
    strategy_execution_gates_unchanged: true;
    reason_code: 'SPECIAL_SESSION_REQUIRES_SEPARATE_VALIDATION' |
      'CALENDAR_NOT_AN_EXECUTION_GATE' | 'NO_TRUSTWORTHY_UPCOMING_SESSION';
    message: string;
  };
  warning: string;
  crosscheck?: {
    enabled: boolean;
    date_timings: {
      state: string; health: 'FRESH' | 'STALE' | 'UNAVAILABLE';
      checked_at?: string | null; source_url?: string | null;
      revisions: { date: string; reason: string }[];
    };
    nse_circulars: {
      state: 'CHECKED' | 'REVIEW_REQUIRED' | 'UNAVAILABLE';
      health: 'FRESH' | 'STALE' | 'UNAVAILABLE';
      checked_at?: string | null;
      source_url?: string | null; review_scope: string;
      notices: { title: string; url: string; published_at: string }[];
    };
  };
  session: null | {
    date: string;
    kind: 'NORMAL' | 'SPECIAL';
    description: string;
    start: string;
    end: string;
    start_at: string;
    end_at: string;
    active: boolean;
    source: string;
    source_url: string;
    confidence: string;
    source_conflict: boolean;
    notice: string | null;
    security_timing_scope: 'NON_CAS_REFERENCE' | 'GENERIC_NSE_CASH_REFERENCE';
    security_specific_eligibility_verified: false;
  };
}

export type OvernightKind = 'swing' | 'positional';
export interface OvernightAutomationConfig {
  mode: 'PAPER_ONLY'; automation_enabled: boolean; universe_enabled: boolean;
  swing: { enabled: boolean; symbols: string[] };
  positional: { enabled: boolean; symbols: string[]; review_weekday: number };
  ai_veto_enabled: boolean; monitor_stops: boolean;
  swing_entry_model?: 'NEXT_COMPLETED_SESSION_CLOSE' | 'NEXT_SESSION_INTRADAY_PAPER';
  positional_entry_model?: 'NEXT_COMPLETED_SESSION_CLOSE' | 'NEXT_SESSION_INTRADAY_PAPER';
  max_report_candidates: number;
}
export interface OvernightBatch {
  id: string; status: string; source_date: string;
  settlement_session?: string | null; simulated_fills?: number;
  cancel_reason?: string; execution_model?: string;
}
export interface SwingProtectedPosition {
  ticker: string; quantity: number;
  original_stop_inr: number; active_stop_inr: number;
  target_inr: number | null; high_water_inr: number;
  target_is_research_only?: boolean;
  last_exit_trigger_at?: string | null;
  last_exit_fill_at?: string | null;
  unrealized_mark_pnl_inr?: number | null;
  pending_exit_quantity: number;
  pending_exit_reason: string | null; pending_status: string | null;
  market_price_inr: number | null; market_price_at: string | null;
  market_price_provider: string | null;
  market_mark_status?: 'FRESH'|'STALE'|'UNVERIFIED'|'OFF_SESSION'|'EOD_ONLY'|'NO_LIVE_MARK';
  market_mark_age_seconds?: number | null;
  market_mark_max_age_seconds?: number;
}
export interface PaperStrategyContract {
  strategy_version: string;
  risk_policy_version?: string;
  exit_policy_version?: string;
  cost_policy_version?: string;
  contract_schema_version?: number;
}
export interface PaperStrategyContractSummary {
  active_contract: PaperStrategyContract;
  historical_versions: string[];
  paper_policy_schema_version: number;
  strategy_switch_performed: boolean;
}

export interface OvernightAccount {
  portfolio_id: string; valuation_status: string;
  strategy_contracts?: PaperStrategyContractSummary;
  pending_buy_orders?: number;
  pending_buy_remaining_shares?: number;
  staged_buy_actions?: number;
  entry_cancel_audit?: {at:string;reason:string;strategy:string;
    batch_id:string|null;blocked_order_ids:string[];
    cancelled_pending_order_ids:string[];cancelled_remaining_shares:number;
    staged_buy_actions_observed:number;protective_sell_orders_cancelled:0;
    paper_only:true}[];
  live_mark_max_age_seconds?: number;
  live_mark_fresh_positions?: number;
  live_mark_unavailable_positions?: number;
  live_mark_checked_at?: string;
  eod_risk_guard?: {
    status:string;source_date:string;at:string;staged_batch_id:string;
    confirmed_stops:{ticker:string;reason:string;quantity:number;stop_inr:number;
      reference_close_inr:number;provider:string;source_date:string}[];
    missing_evidence_tickers:string[];conflicting_order_tickers:string[];
    pending_protective_tickers:string[];protected_sell_intents:string[];
    paper_only:true;orders_possible:false;historical_eod_fill_performed:false;
    staged_batch_mutated:false;
  }|null;
  swing_protection?: {at:string;status:string;
    readiness?:string;readiness_reason?:string;
    alerts:{ticker:string;status:string}[];
    pending_exits:{ticker:string;remaining:number;status:string}[];
    fills:number;entry_events?:{ticker?:string;status:string;quantity?:number;reason?:string}[];
    research_target_observations?:{ticker:string;status:string}[];
    last_exit_trigger_at?:string|null;last_exit_fill_at?:string|null;
    last_exit_source_quote_at?:string|null;cycle_duration_ms?:number|null}|null;
  swing_protected_positions?: SwingProtectedPosition[];
  positional_protection?: {at:string;status:string;
    readiness?:string;readiness_reason?:string;
    alerts:{ticker:string;status:string}[];
    pending_exits:{ticker:string;remaining:number;status:string}[];
    fills:number;entry_events?:{ticker?:string;status:string;quantity?:number;reason?:string}[];
    research_target_observations?:{ticker:string;status:string}[];
    last_exit_trigger_at?:string|null;last_exit_fill_at?:string|null;
    last_exit_source_quote_at?:string|null;cycle_duration_ms?:number|null}|null;
  positional_protected_positions?: SwingProtectedPosition[];
  eod_marked_equity_inr: number | null;
  last_settlement_session: string | null;
  last_monitor_session?: string | null; weekly_reviews: number;
  batches: OvernightBatch[];
  accounting: {
    balance: Balance; initial_capital_inr: number; realized_pnl_inr: number;
    open_positions: Position[]; trade_history: Trade[]; daily: Daily[];
    order_events: { kind:string; ticker:string; at:string; quantity?:number }[];
  };
}
export interface OvernightResearch {
  status: string; as_of?: string | null;
  universe_coverage?: { total:number; valid:number; excluded:number; complete:boolean;
    paper_staging_eligible?:boolean } | null;
  regime?: { state?: string } | null;
  ranked: { ticker:string; momentum_score?:number|null; rank?:number|null }[];
  ranked_count?: number;
  screening_funnel?: NiftyScreenFunnel;
  signals: { ticker?:string; action?:string; setup?:string; quantity?:number;
    target_shares?:number; reference_close?:number }[];
  watchlist: { ticker:string; setup?:string }[];
  skipped: { ticker?:string; reason:string }[];
  backtest_ready: false;
}
export interface OvernightResearchAttempt {
  requested_session:string; attempted_at:string; status:string;
  as_of?:string|null; reason?:string|null;
  benchmark_error_category?:string|null;
  benchmark_provider_attempts?:{source?:string;status?:string;reason?:string}[];
  universe_coverage?:OvernightResearch['universe_coverage'];
}
export interface OvernightView {
  status:string; paper_only:true; orders_possible:false;
  account:OvernightAccount|null; research:OvernightResearch|null;
  last_research_attempt?:OvernightResearchAttempt|null;
  backtest:{
    status:string;reason?:string;acceptance?:string;source_sha256?:string;
    curve?:{session:string;equity_inr:number}[];
    oos?:{test_sessions:number;realized_trades:number;compounded_fold_return_pct:number;
      worst_fold_drawdown_pct:number;worst_fold_stress_return_pct:number|null};
    folds?:{status:string;start_session:string;end_session:string;
      completed_sessions:number;expected_sessions:number;
      metrics:{return_pct:number;max_drawdown_pct:number;sharpe:number|null;
        realized_trades:number;win_rate_pct:number|null;profit_factor:number|null;
        expectancy_inr:number|null;modeled_fees_inr:number;
        nifty_reference_return_pct:number;excess_vs_nifty_pct_points:number;
        simulated_fills:number}}[];
    acceptance_blockers?:string[];
    price_policy?:string;membership_policy?:string;
  };
}

export interface StrategyControls {
  mode: 'PAPER_ONLY';
  intraday: {enabled:boolean;strategy_version:string};
  swing: {enabled:boolean;strategy_version:string};
  positional: {enabled:boolean;strategy_version:string};
}

export interface Settings {
  strategies?: StrategyControls | null;
  ai: AIConfig | null;
  paper: PaperConfig | null;
  market: MarketConfig | null;
  notifications: NotificationConfig | null;
  overnight?: OvernightAutomationConfig | null;
}

export type ComparisonHorizon = 'intraday' | 'swing' | 'positional';
export type ComparisonProfile = 'baseline' | 'gemini';

export interface HistoricalNetSlice {
  baseline_net_return_pct: number | null;
  gemini_net_return_pct: number | null;
  gemini_minus_baseline_pct_points: number | null;
  nifty500_tri_return_pct: number | null;
  gemini_excess_vs_tri_pct_points: number | null;
  baseline_sharpe_0_cash_rate: number | null;
  gemini_sharpe_0_cash_rate: number | null;
  baseline_max_drawdown_pct: number | null;
  gemini_max_drawdown_pct: number | null;
  session_count: number;
  first_session: string | null;
  last_session: string | null;
  costs_status: string;
}
export interface RiskAdjustedMetrics {
  sessions: number;
  annualized_net_return_pct: number | null;
  annualized_volatility_pct: number | null;
  sharpe_zero_cash_rate: number | null;
  sortino_zero_cash_rate: number | null;
  max_drawdown_pct: number | null;
  calmar_zero_cash_rate: number | null;
  worst_5pct_session_cvar_pct: number | null;
  mean_exposure_pct: number | null;
  modelled_fees_in_fold_inr: number | null;
  gross_turnover_in_fold_inr: number | null;
  completed_flat_to_flat_cycles_in_fold: number | null;
  tracking_error_annualized_pct: number | null;
  information_ratio_vs_nifty500_tri: number | null;
  beta_to_nifty500_tri: number | null;
  annualized_regression_alpha_zero_cash_rate_pct: number | null;
  benchmark_usable: boolean;
  costs_are_not_original_broker_contract_notes: true;
}
export interface RiskAdjustedPair {
  baseline: RiskAdjustedMetrics;
  gemini: RiskAdjustedMetrics;
  gemini_minus_baseline: Record<string,number | null>;
  shared_nifty500_tri_sessions: boolean;
  risk_adjusted_paper_metrics_not_certified: true;
}
export interface PaperExitPolicyView {
  horizon: ComparisonHorizon; ticker: string; quantity: number | null;
  strategy_version: string | null;
  exit_policy_version: string | null;
  risk_policy_version: string | null;
  cost_policy_version: string | null;
  original_policy_proof: string;
  source_exit_mode: string;
  original_stop_inr: number | null;
  current_stop_inr: number | null;
  active_trailing_stop_inr: number | null;
  catastrophe_stop_inr: number | null;
  target_inr: number | null;
  t1_inr: number | null;
  first_fill_inr: number | null;
  first_fill_r_inr: number | null;
  holding_sessions: number | null;
  r12_active: boolean | null;
  r15_active: boolean | null;
  below_sma200_consecutive: number | null;
  time_exit_at_ist: string | null;
  pending_protective_sell_shares: number | null;
  pending_exit_reason: string | null;
  monitor_quote_status: string | null;
  historical_guaranteed_execution: false;
  paper_only: true;
}
export interface PaperCancellationReview {
  status: string;
  horizon: ComparisonHorizon;
  paper_only?: true;
  counts?: {
    cancelled:number; rejected:number; expired:number;
    cancelled_protective_sells:number;
    source_discrepancies:number; pending_buys:number;
  };
  reason_counts?: {reason:string;count:number}[];
  events?: {
    at:string|null;horizon:ComparisonHorizon;ticker:string|null;
    side:string;kind:string;reason:string;
    order_was_partially_filled:boolean;remaining_shares:number;
    source_recorded:true;cancelled_protective_sell:boolean;
  }[];
  intent_revocations?: {
    at:string|null;reason:string|null;
    affected_pending_buy_orders:number;
    blocked_new_buy_intents:number;
    cancelled_remaining_shares:number|null;
    protective_sells_cancelled:number|null;
  }[];
  staged_batch_cancellations?: {
    at:string|null;reason:string|null;status:string;
  }[];
}
export interface NiftyScreenFunnel {
  status:string;horizon:ComparisonHorizon;
  as_of?:string|null;captured_at?:string|null;
  report_status?:string|null;
  ranking_evidence_status?:string;
  official_nifty500_count?:number|null;
  history_available_count?:number|null;
  history_excluded_count?:number|null;
  eligible_strategy_candidates?:number|null;
  fully_ranked_count?:number|null;
  top25_count?:number|null;
  top25?:{ticker:string;rank:number;score:number}[];
  source_verified_top25_count:number|null;
  next_session_execution_verified_count:number|null;
  next_session_verified_buy_is_not_inferred?:true;
  research_capture_fresh?:boolean;
  asof_constituents_complete?:boolean;
  trading_entry_allowed_from_funnel?:false;
}
export interface PaperOperationalReview {
  paper_only:true;
  exit_policies:PaperExitPolicyView[];
  cancellations:Record<ComparisonHorizon,PaperCancellationReview>;
  provenance:string;
  historical_executions_independently_certified:false;
}

export interface HistoricalNetFold {
  base: HistoricalNetSlice;
  stress30: HistoricalNetSlice;
  simultaneous_lower_daily_pct_points: number | null;
  simultaneous_upper_daily_pct_points: number | null;
  statistical_reference_rule_passed: boolean;
  full_window_source_coverage: boolean;
  risk_adjusted?: RiskAdjustedPair | null;
  risk_adjusted_30bps?: RiskAdjustedPair | null;
}
export interface HistoricalRegimeView {
  state: string;
  reason: string;
  benchmark: string;
  as_of: string | null;
  independent_broker_issuer_verified: boolean;
  policy: string;
}
export interface HistoricalNetReview {
  status: string;
  reason: string;
  paper_only: true;
  outperformance_certified: false;
  reconciliation_status: string;
  source_archive_identity: string | null;
  reference_statistical_policy_id?: string;
  uncertified_acceptance_blockers?: string[];
  by_horizon: Record<ComparisonHorizon, {
    periods: Record<string, HistoricalNetFold>;
    benchmark_and_regime: Record<ComparisonProfile, HistoricalRegimeView>;
  }> | null;
}

export interface StrategyComparisonReview {
  mode: 'PAPER_ONLY';
  historical_net_and_regimes?: HistoricalNetReview;
  paper_only: true;
  status: 'NOT_CONFIGURED' | 'NO_OBSERVATIONS' | 'SOURCE_UNAVAILABLE' |
    'STALE_OBSERVATION' | 'OBSERVATIONS_RECORDED_UNVERIFIED';
  reason: string;
  last_observed_at: string | null;
  observations: number;
  versions: Record<ComparisonProfile, Record<ComparisonHorizon, {
    expected: string;
    observed: string | null;
    matched: boolean | null;
  }>>;
  profiles: Record<ComparisonProfile, Record<ComparisonHorizon, {
    cash_inr: number;
    marked_equity_inr: number;
    open_positions: number;
    completed_trades: number;
    sell_fills: number;
    early_exit_count: number;
    unverified_exit_age_count: number;
    unverified_completion_count: number;
    legacy_trades_excluded: number;
    sample_count: number | null;
    sample_target: number;
    sample_gate_met: boolean;
    sample_basis: string;
    reported_trade_anomaly_count: number;
  }>> | null;
  comparison: {
    capital_per_profile_inr: number;
    by_horizon: Record<ComparisonHorizon, {
      baseline_marked_equity_inr: number;
      gemini_marked_equity_inr: number;
      gemini_minus_baseline_inr: number;
    }>;
    mark_values_are_not_executable_exit_prices: true;
    outperformance_certified: false;
    separately_funded_virtual_profiles: true;
  } | null;
  provenance: {
    source_capture_hash_verified: boolean;
    market_marks_independently_verified: false;
    broker_executions_independently_verified: false;
    profitable_edge_certified: false;
  };
}

export interface Snapshot {
  as_of: string;
  operational_review?: PaperOperationalReview;
  paper_only: true;
  overnight?: Record<OvernightKind, OvernightView>;
  overnight_automation?: {status:string;at:string;strategies:{
    strategy:string;status:string;ai_status?:string;reason?:string
  }[]} | null;
  paper_portfolios?: { active: { id: string; initial_capital_inr: number } | null;
    archived: { id: string; archived_at: string; initial_capital_inr: number;
      order_count: number; trade_count: number }[] };
  market: { status: string; reason?: string | null; timezone: string; session: string };
  live_pnl?: Record<'intraday' | 'swing' | 'positional', {
    strategy: 'intraday' | 'swing' | 'positional';
    status: string; unrealized_inr: number | null;
    marked_equity_inr: number | null; realized_inr: number | null;
    positions_total: number; positions_with_fresh_quotes: number;
    as_of: string; source: string;
    paper_only: true; orders_possible: false; mark_is_executable: false;
  }>;
  summary: {
    portfolio_value_inr: number | null;
    ledger_started: boolean;
    portfolio_id?: string | null;
    starting_capital_inr?: number | null;
    cash_inr?: number | null;
    reserved_cash_inr?: number | null;
    available_cash_inr?: number | null;
    invested_inr?: number | null;
    today_realized_pnl_inr: number;
    total_realized_pnl_inr: number;
    unrealized_pnl_inr: number | null;
    unrealized_status: string;
    open_positions: number;
  };
  scanner: {
    status: string;
    updated_at?: string;
    coverage: Record<string, number | string | null>;
    screening_funnel?: NiftyScreenFunnel;
    premarket: { status: string; latest_report?: string;
      watchlist: { ticker: string; setups: string[]; report_date: string }[] };
    candidates: Candidate[];
    signals: Signal[];
  };
  committee: {
    status: string;
    updated_at?: string;
    analyst_count: number;
    agents: AgentConfig[];
    decisions: Decision[];
    last_reason?: string;
    usage: Record<string, unknown>;
  };
  trading: {
    strategy_contracts?: PaperStrategyContractSummary | null;
    decision_history?: PaperDecision[];
    sector_coverage?: { status: string; mapped_count: number; unmapped_signals: string[] };
    positions: Position[];
    orders: PaperOrder[];
    trades: Trade[];
    daily: Daily[];
    balance: Balance | null;
    last_cycle: Record<string, unknown>;
    no_order_reason?: string | null;
  };
  providers: {
    active: string | null;
    stream_status: string;
    stream_provider: string | null;
    stream_quotes: number;
    stream_latency?: {
      status: string; provider: string | null; updated_at: string;
      last_quote_at: string | null; last_switch_at: string | null;
      pending_full: number;
      metrics: Record<'trade_to_callback_ms' | 'mode_command_ms' |
        'switch_to_first_full_quote_ms', {
          last_ms: number | null; p50_ms: number | null; p95_ms: number | null;
          p99_ms: number | null; samples: number;
        }>;
      paper_only: true; orders_possible: false;
    } | null;
    nifty500_source?: {
      status: 'CURRENT' | 'NO_CURRENT_INDEX';
      count: number; updated_at: string; last_success_at: string | null;
      source: string | null; paper_only: true; orders_possible: false;
    } | null;
    full_rotation?: {
      status: string; provider: string | null; universe: number;
      page: number; pages: number; requested: number; observed: number;
      fresh_within_10s: number; quote_freshness_seconds: number;
      protected: number; protected_live_depth: number;
      protected_overflow: number; unprotected_outside_index: number;
      entry_watches: number;
      rotating_capacity: number; last_switch_at: string | null;
      screen?: { day: string; events_checked: number;
        unique_tickers_checked: number; preliminary_price_hints: number;
        paper_only: true; strategy_confirmed: false } | null;
      updated_at: string; paper_only: true; orders_possible: false;
    } | null;
    upstox_configured: boolean;
    upstox_source: string;
    upstox_status: string;
    upstox_expiry_at: string | null;
    upstox_auth_status: string;
    fyers_configured: boolean;
    fyers_source: string;
    fyers_status: string;
    fyers_expiry_at: string | null;
    fyers_auth_status: string;
    entry_data_available: boolean;
    yahoo_research_available: boolean;
  };
  settings: Settings;
  entry_control: { halted: boolean; reason: string; changed_at: string | null };
  health: { scanner: string; committee: string; paper: string; orchestrator: string; errors: string[] };
}
