export type Severity = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export interface LiveEvent {
  event_id: string; event_type: string; topic: string; source: string; correlation_id: string;
  timestamp: string; payload: Record<string, unknown>;
}

export interface AgentSummary { id: string; name: string; status: string; health: string; llm_mode: string; last_execution_at: string | null }

export interface Overview {
  simulated: boolean; portfolio_value: number; total_equity: number; daily_pnl: number; unrealized_pnl: number;
  active_strategies: number; total_strategies: number; open_orders: number; active_incidents: number;
  critical_risk_alerts: number; pending_approvals: number; llm_mode: string;
  simulator: { last_tick: string | null; live: boolean }; agents: AgentSummary[];
}

export interface Metrics {
  portfolio_series: { ts: string; equity: number; exposure: number; unrealized_pnl: number }[];
  market_movement: { symbol: string; change_percent: number }[];
  risk_distribution: { severity: Severity; risk_alerts: number; incidents: number }[];
  exposure_by_strategy: { strategy: string; name: string; exposure: number; limit: number }[];
  order_status: { status: string; count: number }[];
}

export interface Price {
  symbol: string; name: string; sector: string; last_price: number; prev_close: number; day_high: number; day_low: number;
  volume: number; scenario: string; change: number; change_percent: number; volatility_percent: number; sparkline: number[];
}

export interface PositionRow { symbol: string; quantity: number; avg_price: number; price: number; market_value: number; unrealized_pnl: number; realized_pnl: number }

export interface StrategyRisk {
  id: string; name: string; kind: string; description: string; status: string; mode: string; capital: number; max_exposure: number;
  max_drawdown_pct: number; max_concentration_pct: number; gross_exposure: number; utilization_pct: number;
  unrealized_pnl: number; realized_pnl: number; equity: number; peak_equity: number; drawdown_pct: number;
  concentration_pct: number; top_symbol: string | null; daily_pnl: number; positions: PositionRow[];
}

export interface Anomaly {
  id: string; symbol: string; anomaly_type: string; severity: Severity; metrics: Record<string, number | null>;
  description: string; interpretation: string | null; analysis: { likely_drivers?: string[]; confidence?: string } | null;
  analysis_source: string; status: string; correlation_id: string; detected_at: string;
}

export interface RiskAlert {
  id: string; strategy_id: string; alert_type: string; severity: Severity; metrics: Record<string, unknown>;
  affected_positions: { symbol: string; quantity: number; market_value: number; unrealized_pnl: number }[];
  description: string; assessment: { assessment?: string; recommended_mitigation?: string } | null;
  analysis_source: string; status: string; correlation_id: string; created_at: string;
}

export interface Order {
  id: string; strategy_id: string; symbol: string; side: "BUY" | "SELL"; quantity: number; filled_quantity: number;
  pending_quantity: number; limit_price: number; avg_fill_price: number | null; status: string; reject_reason: string | null;
  submitted_at: string; age_seconds: number | null;
}

export interface ExecutionAlert {
  id: string; alert_type: string; severity: Severity; order_id: string | null; strategy_id: string | null; symbol: string | null;
  metrics: Record<string, unknown>; description: string; assessment: { assessment?: string } | null; analysis_source: string;
  created_at: string;
}

export interface Agent {
  id: string; name: string; description: string; kind: "adk_agent" | "service"; status: string; health: string; model: string;
  llm_mode: string; authority: string; permissions: string[]; denied: string[]; approvals: string[]; limits: Record<string, number>;
  tools: { name: string; requires: string[] | null; needs_approval: boolean }[]; config_path: string;
  last_heartbeat: string | null; last_execution_at: string | null; executions: number; succeeded: number; failed: number;
  avg_duration_ms: number; denied_tool_calls: number; tokens: number; tool_calls: number; events_processed: number;
}

export interface TelemetryEvent { seq: number; ts: number; type: string; agent: string; data: Record<string, unknown> }

export interface AgentExecution {
  id: number; agent_id: string; adk_run_id: string | null; purpose: string; trigger_event_id: string | null;
  correlation_id: string | null; status: string; adk_status: string | null; stop_reason: string | null; model: string;
  steps: number; tokens_in: number; tokens_out: number; tool_calls: number; denied_calls: number; output: string | null;
  error: string | null; telemetry?: TelemetryEvent[]; started_at: string; finished_at: string | null; duration_ms: number | null;
}

export interface ConsumerStatus { consumer: string; status: string; attempts: number; duplicates: number; latency_ms: number | null; last_error: string | null }

export interface EventRow {
  event_id: string; event_type: string; topic: string; source: string; correlation_id: string; causation_id: string | null;
  ts: string; payload: Record<string, unknown>; consumers: ConsumerStatus[];
}

export interface Incident {
  id: string; title: string; severity: Severity; status: string; category: string; correlation_id: string;
  affected_strategy_id: string | null; affected_symbols: string[]; findings: string[];
  recommendation: { action_type: string; target_id: string; rationale: string } | null;
  investigation: { summary: string; root_cause: string; impact: string; findings: string[]; recommended_actions: string[];
    confidence: string; generated_at: string } | null;
  analysis_source: string | null; created_at: string; updated_at: string; resolved_at: string | null; alert_count?: number;
}

export interface Approval {
  id: string; kind: "INCIDENT_ACTION" | "REBALANCE" | "COMPLIANCE_SIGNOFF" | "STRATEGY_ACTIVATION"; incident_id: string | null;
  subject_type: string | null; subject_id: string | null; required_role: string; details: Record<string, any>;
  action_type: string; action_params: Record<string, unknown>; target_id: string;
  requesting_agent: string; reason: string; risk_assessment: string; status: string; reviewer: string | null;
  decision_note: string | null; adk_run_id: string | null; adk_approval_id: string | null; correlation_id: string;
  created_at: string; requested_at: string | null; decided_at: string | null; expires_at: string | null;
  incident_title?: string; incident_severity?: Severity; incident_status?: string;
}

export interface Action {
  id: string; approval_id: string; incident_id: string | null; kind?: string; action_type: string; params: Record<string, unknown>; status: string;
  executed_by: string | null; result: Record<string, unknown> | null; created_at: string; executed_at: string | null; approved_by?: string;
}

export interface AuditEntry { id: number; ts: string; actor: string; actor_type: string; action: string; entity_type: string; entity_id: string; correlation_id: string | null; details: Record<string, unknown> }

export interface IncidentDetail extends Incident {
  alerts: { id: number; alert_id: string; alert_kind: string; alert_type: string; severity: Severity; summary: string; linked_at: string; data: Record<string, unknown> }[];
  approvals: Approval[]; actions: Action[]; timeline: AuditEntry[]; agent_executions: AgentExecution[];
}

export interface User { id: number; username: string; display_name: string; role: string }

export interface RuleResult { rule: string; passed: boolean; severity: "HARD" | "SOFT" | "FLAG"; detail: string; basis: string }

export interface ComplianceReview {
  id: string; checkpoint: "PRE_ACTIVATION" | "PRE_RELEASE" | "POST_EXECUTION"; subject_type: string; subject_id: string;
  strategy_id: string | null; symbol: string | null; status: string; rule_results: RuleResult[];
  suggested_outcome: string | null; decision_note: { facts?: string; rule_applied?: string; suggested_outcome?: string; rationale?: string } | null;
  analysis_source: string | null; approval_id: string | null; officer: string | null; officer_reason: string | null;
  correlation_id: string; created_at: string; decided_at: string | null;
}

export interface ComplianceOverview {
  settings: { pretrade_risk_enabled: boolean; live_trading_allowed: boolean; registered_algos: string[]; max_orders_per_minute: number;
    allow_market_orders: boolean; surveillance_slippage_bps: number;
    profile_bands: Record<string, { families: string[]; max_exposure_pct_capital: number; max_drawdown_pct: number; max_concentration_pct: number }> };
  restricted: { symbol: string; reason: string; added_by: string; created_at: string }[];
  counts: { checkpoint: string; status: string; count: number }[];
  client_profile: { risk_profile: string; goal: string };
}

export interface ViabilityRow {
  symbol: string; name: string; sector: string; price: number; score: number; band: "STRONG" | "NEUTRAL" | "WEAK";
  components: Record<string, number>; notes: string[]; restricted: boolean;
}

export interface PlanTrade {
  symbol: string; side: "BUY" | "SELL"; quantity: number; price: number; notional: number; drift: number;
  current_value: number; target_value: number; target_weight: number; reason: string; detail?: string;
}

export interface RebalancePlan {
  id: string; strategy_id: string; status: string; trigger: string; viability: ViabilityRow[];
  picks: { symbol: string; name: string; sector: string; score: number; band: string; strongest_component: string; notes: string[] }[];
  targets: { symbol: string; weight: number; score: number; reason: string }[];
  trades: PlanTrade[]; suppressed: PlanTrade[];
  metrics: Record<string, any>; explanation: { summary: string; holdings_commentary: string[]; picks_rationale: string[]; risks: string[] } | null;
  analysis_source: string | null; approval_id: string | null; correlation_id: string; created_at: string;
}

export interface RebalanceRun {
  id: string; plan_id: string; status: string; sell_fill_ratio: number | null; buy_fill_ratio: number | null;
  blocked_reason: string | null; report: { summary: string; next_step: string; analysis_source?: string } | null;
  started_at: string; completed_at: string | null;
  orders: { id: string; symbol: string; side: string; quantity: number; filled: number; status: string; compliance: string; reject_reason: string | null }[];
}

export interface RebalancingOverview {
  strategy: StrategyRisk | null; cash: number; holdings_viability: ViabilityRow[]; universe_viability: ViabilityRow[];
  latest_plan: RebalancePlan | null; latest_approval: Approval | null;
  plans: { id: string; status: string; trigger: string; trades: number; created_at: string; analysis_source: string | null }[];
  runs: RebalanceRun[];
}
