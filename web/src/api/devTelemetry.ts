import { api, downloadNativeBlob } from './client';

export interface OpsSummaryData {
  generated_at: string; window_days: number; available_models?: string[];
  sample_count: number;
  business: {
    users?: { total: number; active_1d: number; active_7d: number; active_30d: number };
    active_users?: { dau: number; wau: number; mau: number };
    events_total?: number;
    events?: { total: number; last_24h: number };
    top_pages: { name: string; count: number }[];
    top_events: { name: string; count: number }[];
    regions: { name: string; count?: number; users?: number }[];
    devices: { name: string; count?: number; users?: number }[];
    locales?: { name: string; count?: number; users?: number }[];
    languages?: { name: string; count?: number; users?: number }[];
  };
  agent: {
    calls: number;
    ok_rate: number | null;
    errors: Record<string, number>;
    latency_ms: { p50: number | null; p95: number | null; p99: number | null; avg: number | null };
    ttft_ms: { p50: number | null; p95: number | null; count?: number };
    truncated?: boolean;
    unavailable?: boolean;
    tokens: { prompt: number; completion: number; total: number };
    cache?: {
      cached_tokens: number;
      cache_creation_tokens: number;
      hit_rate: number | null;
      savings_cny?: number;
    };
    cache_hit_rate?: number | null;
    cache_savings_cny?: number;
    configured_cost_cny?: number;
    unknown_cost_calls?: number;
    cost_basis: string;
    cost_estimate_cny?: number | null;
    finish_reasons: { name: string; count: number }[];
    stream_share: number | null;
    by_model: {
      model: string;
      calls: number;
      errors: number;
      avg_ms: number;
      p95_ttft_ms?: number | null;
      tokens: number;
      avg_tokens?: number;
      cache_hit_rate?: number | null;
      primary_transport?: string | null;
      cost_cny?: number | null;
      configured_cost_cny?: number;
      unknown_cost_calls?: number;
    }[];
    by_transport?: {
      transport: string;
      calls: number;
      errors: number;
      ok_rate: number | null;
      avg_ms: number;
      p95_ttft_ms: number | null;
      tokens: number;
      avg_tokens: number;
      cache_hit_rate: number | null;
    }[];
    by_prompt_version?: {
      prompt_bundle_version: string;
      calls: number;
      ok_rate: number | null;
      avg_ms: number;
      p95_ms: number | null;
      ttft_p95_ms: number | null;
      cache_hit_rate: number | null;
      configured_cost_cny: number;
    }[];
    by_release_sha?: {
      release_sha: string;
      calls: number;
      ok_rate: number | null;
      avg_ms: number;
      p95_ms: number | null;
      ttft_p95_ms: number | null;
      cache_hit_rate: number | null;
      configured_cost_cny: number;
    }[];
  };
  quality: {
    sessions: number;
    messages: number;
    assistant: { completed: number; failed: number; interrupted: number; generating: number };
    failure_rate: number | null;
    retry_rate: number | null;
  };
  engine: {
    traces: number;
    success_rate: number | null;
    spans: number;
    span_error_rate: number | null;
  };
  trajectory?: {
    router_tiers: Record<string, number>;
    clarification_rate: number | null;
    rag: {
      calls: number;
      empty_rate: number | null;
      abstention_rate: number | null;
      rewrite_rate: number | null;
      avg_ms: number | null;
      p95_ms: number | null;
    };
    react: {
      turns: number;
      avg_rounds: number | null;
      avg_tool_calls: number | null;
      budget_hit_rate: number | null;
      stop_reasons: Record<string, number>;
    };
    tools: {
      tool: string;
      calls: number;
      errors: number;
      error_rate: number;
      truncated_rate: number;
      avg_ms: number;
    }[];
    self_heal_count: number;
    self_heal_by_kind: Record<string, number>;
    compactions: number;
    hitl: {
      total: number;
      approval_rate: number | null;
      by_status: Record<string, number>;
    };
  };
  feedback?: {
    total: number;
    up: number;
    down: number;
    positive_rate: number | null;
    top_reason_tags: { tag: string; count: number }[];
    implicit_negative: Record<string, number>;
    implicit_rates_pct?: RsiImplicitFeedbackData;
  };
  trend: {
    date: string;
    calls: number;
    cost_cny: number | null;
    configured_cost_cny: number;
    unknown_cost_calls: number;
    users: number;
  }[];
  failure_signals: Record<string, unknown>;
}

export interface OpsRecentCall {
  id: number;
  kind: string;
  model: string | null;
  provider: string | null;
  transport?: string | null;
  duration_ms: number | null;
  ttft_ms: number | null;
  total_tokens: number | null;
  cost_cny?: number | null;
  cost_basis?: string | null;
  billing_call_id?: string | null;
  trace_id?: string | number | null;
  ok: boolean;
  error_kind: string | null;
  finish_reason: string | null;
  stream: boolean;
  created_at: string | null;
}

interface OpsEdgeDeviceItem {
  device_id: number;
  workspace_id: number;
  name?: string | null;
  rtt_ms?: number | null;
  local_model_count?: number;
  connected_at?: string | null;
  last_seen_at?: string | null;
}

export interface OpsHealthData {
  ok: boolean;
  database: boolean;
  llm: {
    configured: boolean;
    model: string | null;
    source?: string | null;
    byok_mode?: 'local_only' | 'self_hosted_db' | string;
  };
  worker: { last_seen: string | null; age_seconds: number | null; alive: boolean };
  edge_fleet?: {
    online_devices: number;
    total_local_models: number;
    avg_rtt_ms: number | null;
    pending_rpcs: number;
    devices: OpsEdgeDeviceItem[];
  };
  rsi_judge?: {
    configured: boolean;
    source: string;
    tripped: boolean;
    reason?: string | null;
    daily_tokens: number;
    daily_max_tokens: number;
    skipped_no_key_jobs: number;
  };
  failure_signals: Record<string, unknown>;
}

export interface OpsHttpErrorsData {
  scope?: string;
  pid?: number;
  started_at?: string;
  reset?: string;
  durable?: boolean;
  total?: number;
  counts?: Record<string, number>;
  by_status?: Record<string, number>;
  recent?: unknown[];
  [key: string]: unknown;
}

export interface OpsAlertsData {
  health: string;
  notification_readiness: string;
  monitors: {
    monitor?: string;
    name?: string;
    key?: string;
    observation?: string;
    status?: string;
    reason?: string;
    detail?: string;
    [k: string]: unknown;
  }[];
}

interface DevAutoInsight {
  id: string;
  severity: 'critical' | 'warning' | 'healthy';
  badge: string;
  impact: string;
  headline: string;
  detail: string;
  evidence_tag: string;
  filter_hint: { category?: string; outcome?: string; search?: string };
  related_files: string[];
}

export interface DiagnosticsAnalyticsData {
  generated_at: string;
  window_days: number;
  total_diagnostics: number;
  categories: Record<string, number>;
  user_actions: Record<string, number>;
  available_models: string[];
  exam_funnel: {
    total: number;
    ai_first_pass: number;
    ai_repair_pass: number;
    bank_fallback_pass: number;
    failed: number;
    first_pass_rate: number | null;
    effective_success_rate: number | null;
    bank_fallback_rate: number | null;
    total_ai_questions: number;
    total_bank_questions: number;
    bank_levels: { L1: number; L2: number; L3: number };
    daily_trend: {
      date: string;
      total: number;
      ai_first_pass: number;
      ai_repair_pass: number;
      bank_fallback_pass: number;
      failed: number;
    }[];
  };
  top_error_codes: { code: string; count: number; pct: number | null; latest_at: string | null }[];
  top_failing_fields: { field: string; count: number; pct: number | null }[];
  top_repairs_applied: { repair: string; count: number; pct: number | null }[];
  finish_reasons: { name: string; count: number }[];
  by_model: {
    model: string;
    total: number;
    exam_total: number;
    ai_first_pass: number;
    ai_repair_pass: number;
    bank_fallback_pass: number;
    failed: number;
    first_pass_rate: number | null;
    bank_fallback_rate: number | null;
    avg_duration_ms: number | null;
    avg_ttft_ms: number | null;
    top_error_code: string | null;
  }[];
  by_prompt_version: {
    prompt_bundle_version: string;
    total: number;
    ai_first_pass: number;
    ai_repair_pass: number;
    bank_fallback_pass: number;
    failed: number;
    first_pass_rate: number | null;
    bank_fallback_rate: number | null;
  }[];
  billing_overruns: {
    count: number;
    total_overrun_cny: number;
    max_overrun_cny: number;
    recent: {
      id: number;
      created_at: string | null;
      model: string | null;
      provider: string | null;
      overrun_cny: number | null;
      reserved_cny: number | null;
      actual_cny: number | null;
    }[];
  };
  auto_insights: DevAutoInsight[];
}

export interface DiagnosticListItem {
  id: number;
  created_at: string | null;
  category: string;
  outcome: string;
  severity: string;
  correlation_id: string | null;
  workspace_id: number | null;
  source_task_id: string | null;
  error_code: string | null;
  provider: string | null;
  model: string | null;
  prompt_bundle_version: string | null;
  prompt_sha256: string | null;
  duration_ms: number | null;
  ttft_ms: number | null;
  summary: Record<string, unknown>;
  user_action: string | null;
  user_action_at: string | null;
  has_repro_payload: boolean;
}

export interface DiagnosticDetailData extends DiagnosticListItem {
  base_url: string | null;
  repro_payload: Record<string, unknown>;
  similar_count_14d: number;
  estimated_tokens: number;
  attribution: {
    rule_id: string;
    severity: 'critical' | 'warning' | 'healthy';
    headline: string;
    cause: string;
    suggestion: string;
    related_files: string[];
  };
}

export type ExportTemplateId = 'optimize_prompt' | 'fix_bug' | 'perf_review' | 'billing_audit';

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '' || v === 'all') continue;
    sp.set(k, String(v));
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : '';
}

export const devTelemetryApi = {
  summary: (days: number, signal?: AbortSignal, model?: string) =>
    api.get<OpsSummaryData>(`/ops/metrics/summary${buildQuery({ days, model })}`, signal),
  exportBundleBlob: (params: {
    format: 'markdown' | 'json';
    days: number;
    include?: string;
    template?: ExportTemplateId;
    model?: string;
    category?: string;
  }): Promise<Blob> =>
    downloadNativeBlob(`/ops/diagnostics/export${buildQuery({ ...params, download: true })}`),
  rsiOverview: (days = 14, signal?: AbortSignal) =>
    api.get<RsiOverviewData>(`/ops/rsi/overview?days=${days}`, signal),
  rsiLedger: (limit = 30, signal?: AbortSignal) =>
    api.get<RsiLedgerData>(`/ops/rsi/ledger?limit=${limit}`, signal),
  createRsiExperiment: (body: {
    slug: string;
    tier: 'tier1_config' | 'tier2_release';
    target_domain: 'prompt' | 'react' | 'rag' | 'routing' | 'workflow' | 'scoring' | 'voice' | 'edge' | 'bugfix' | 'feedback';
    hypothesis: string;
    ledger_run_id?: string | null;
    override_payload?: Record<string, unknown>;
    release_sha?: string | null;
    baseline_release_sha?: string | null;
    prev_backup_dir?: string | null;
    guardrails?: Record<string, unknown>;
  }) => api.post<RsiExperimentItem>('/ops/rsi/experiments', body),
  transitionRsiExperiment: (
    id: number,
    body: {
      target_status: RsiExperimentStatus;
      reason?: string;
    },
  ) => api.post<RsiExperimentItem>(`/ops/rsi/experiments/${id}/transition`, body),
  getTraceDetail: (traceRef: string | number, signal?: AbortSignal) =>
    api.get<OpsTraceDetailData>(`/ops/traces/${encodeURIComponent(String(traceRef))}`, signal),
  harnessTriage: (
    params: { days?: number; model?: string; release_sha?: string; include_expected_guard?: boolean } = {},
    signal?: AbortSignal,
  ) => api.get<HarnessTriageData>(`/ops/harness/triage${buildQuery(params)}`, signal),
  cognitiveHealth: (days = 14, signal?: AbortSignal) =>
    api.get<CognitiveHealthData>(`/ops/cognitive/health?days=${days}`, signal),
  systemStability: (days = 14, signal?: AbortSignal) =>
    api.get<SystemStabilityData>(`/ops/system/stability?days=${days}`, signal),
  listTraces: (
    params: { days?: number; q?: string; fault?: string; model?: string; limit?: number } = {},
    signal?: AbortSignal,
  ) => api.get<{ items: OpsTraceListItem[]; total_scanned: number; truncated?: boolean }>(`/ops/traces${buildQuery(params)}`, signal),
};

interface RsiLedgerDomainCooldown {
  domain: string;
  total_runs: number;
  keep_count: number;
  last_run_id: string;
  last_verdict: string;
  in_cooldown: boolean;
  cooldown_until?: string | null;
}

interface RsiLedgerEntry {
  run_id?: string;
  date?: string;
  timestamp?: string;
  domain?: string;
  hypothesis?: string;
  title?: string;
  verdict?: string;
  status?: string;
  delta?: string;
  metric_delta?: string;
  pr?: string | number;
  sha?: string;
  [key: string]: unknown;
}

export interface RsiLedgerData {
  exists: boolean;
  total: number;
  summary: {
    total: number;
    keep: number;
    discarded: number;
    rolled_back: number;
    cooldown_domains: number;
  };
  domain_cooldowns: RsiLedgerDomainCooldown[];
  runs: RsiLedgerEntry[];
}

export type RsiExperimentStatus =
  | 'DRAFT'
  | 'DEV_ONLY'
  | 'CANARY_10'
  | 'CANARY_30'
  | 'FULL_100'
  | 'SOAK'
  | 'COMPLETED'
  | 'ROLLED_BACK';

export interface RsiCohortMetrics {
  calls: number;
  errors: number;
  error_rate_pct: number | null;
  p95_latency_ms: number | null;
  p95_ttft_ms: number | null;
  avg_total_tokens?: number | null;
  distinct_sessions?: number;
  avg_cost_cny?: number | null;
  judge_count: number;
  judge_avg_score: number | null;
  feedback_total: number;
  feedback_down: number;
  feedback_down_rate_pct: number | null;
}

interface RsiExperimentComparison {
  control: RsiCohortMetrics;
  canary: RsiCohortMetrics;
  deltas: {
    error_rate_pp: number | null;
    judge_score_delta: number | null;
    p95_ttft_ratio: number | null;
    avg_tokens_ratio?: number | null;
    avg_cost_ratio?: number | null;
  };
}

export interface RsiExperimentItem {
  id: number;
  slug: string;
  tier: 'tier1_config' | 'tier2_release';
  target_domain: string;
  hypothesis: string;
  ledger_run_id: string | null;
  status: RsiExperimentStatus;
  traffic_pct: number;
  override_payload: Record<string, unknown>;
  release_sha: string | null;
  baseline_release_sha: string | null;
  prev_backup_dir: string | null;
  guardrails: Record<string, unknown>;
  soak_until: string | null;
  rollback_reason: string | null;
  created_at: string | null;
  updated_at: string | null;
  comparison: RsiExperimentComparison | null;
}

interface RsiSafetyFuse {
  tripped: boolean;
  reason: string | null;
  hourly_calls: number;
  hourly_max_calls: number;
  daily_tokens?: number;
  daily_max_tokens?: number;
  judge_configured?: boolean;
  judge_source?: string;
  skipped_no_key_jobs?: number;
  daily_cost_cny?: number | null;
  daily_max_cny?: number | null;
}

interface RsiLowScoreEval {
  id: number;
  target_kind: string;
  target_id: string;
  overall_score: number;
  dimension_scores: Record<string, number>;
  failure_tags: string[];
  rationale: string;
  judge_model: string;
  release_sha: string | null; experiment_id: number | null; variant: string | null; trace_ref?: string | null; created_at: string | null;
}

interface RsiFlywheelSignalWindow {
  judge_bad_cases: number;
  tool_error_clusters: number;
  system_error_clusters: number;
  open_user_feedback: number;
}

interface RsiFlywheelEligibleTrack {
  track: string;
  label: string;
  ship_policy: string;
  candidates_7d: number;
  candidates_open_total?: number;
  eligible: boolean;
}

interface RsiFlywheelBlindHoldout {
  verified: boolean;
  status: 'VERIFIED' | 'HASH_MISMATCH' | 'MISSING_ON_RUNTIME' | 'IO_ERROR' | string;
  manifest_present: boolean;
  reason: string | null;
}

interface RsiFlywheelWatchdogEvent {
  id: number;
  experiment_id: number;
  action: string;
  from_status: string | null;
  to_status: string | null;
  created_at: string | null;
}

export interface RsiFlywheelStagesData {
  stage1_signals: {
    window_24h: RsiFlywheelSignalWindow;
    window_7d: RsiFlywheelSignalWindow;
    open_user_feedback_total: number;
  };
  stage2_triage: {
    active_cooldown_domains: string[];
    cooldown_details: Record<string, string>;
    eligible_top_tracks: RsiFlywheelEligibleTrack[];
    daily_budget_cap_cny: number;
    daily_budget_spent_cny: number;
    daily_budget_remaining_cny: number;
  };
  stage3_gates: {
    ledger_exists: boolean;
    total_runs: number;
    keep_count: number;
    discard_count: number;
    rollback_count: number;
    recent_runs: Array<Record<string, unknown>>;
    blind_holdout: RsiFlywheelBlindHoldout;
    tier3_evolution_fused_off: boolean;
  };
  stage4_rollout: {
    active_experiments_count: number;
    active_experiments: Array<Record<string, unknown>>;
    by_status: Record<string, number>;
    soak_stage: 'SOAK' | 'FULL_100' | 'CANARY_30' | 'CANARY_10' | 'DEV_ONLY' | 'NONE' | string;
    watchdog_status: 'BREACHED' | 'WARNING' | 'HEALTHY' | 'IDLE' | string;
    watchdog_reasons: string[];
    watchdog_warnings: string[];
    latest_watchdog_event: RsiFlywheelWatchdogEvent | null;
  };
}

export interface RsiOverviewData {
  generated_at: string; window_days: number; available_models?: string[];
  online_judge: {
    total_evaluated: number;
    avg_overall_score: number | null;
    dimension_averages: Record<string, number>;
    by_kind: Record<string, { count: number; avg_score: number }>;
    by_rubric?: Record<string, { count: number; avg_score: number }>;
    same_family_ratio: number | null;
    top_failure_tags: { tag: string; count: number }[];
    daily_trend: { date: string; count: number; avg_score: number }[];
    queue_by_status: Record<string, number>;
    safety_fuse: RsiSafetyFuse;
  };
  experiments: RsiExperimentItem[];
  low_score_evals: RsiLowScoreEval[];
  flywheel_stages?: RsiFlywheelStagesData | null;
  meta_eval?: RsiMetaEvalData | null;
  implicit_feedback?: RsiImplicitFeedbackData | null;
}

export interface RsiBlindspotSample {
  message_id: number;
  reason_tag: string | null;
  judge_score: number;
  judge_model: string | null;
  trace_ref: string | null;
}

export interface RsiMetaEvalData {
  matched_pairs: number;
  agreed_count: number;
  agreement_rate_pct: number | null;
  judge_blindspot_count: number;
  judge_blindspot_rate_pct: number | null;
  blindspot_samples?: RsiBlindspotSample[];
  false_alarm_count: number;
  false_alarm_rate_pct: number | null;
  borderline_count?: number;
  score_distribution?: {
    sample_count: number;
    mean: number | null;
    stddev: number | null;
    p10: number | null;
    p50: number | null;
    p90: number | null;
  };
  by_judge_model?: Record<string, { count: number; mean: number | null; stddev: number | null }>;
}

export interface RsiImplicitFeedbackData {
  study_turns?: number;
  regenerate_rate_pct?: number | null;
  early_stop_rate_pct?: number | null;
  quick_reask_rate_pct?: number | null;
  mock_abandon_rate_pct?: number | null;
  exam_abandon_rate_pct?: number | null;
  counts?: Record<string, number>;
}

export interface OpsTraceSpanItem {
  id?: number;
  span_kind?: string | null;
  name: string;
  status: string;
  duration_ms: number;
  offset_ms?: number;
  depth?: number;
  cost_cny?: number | null;
  otel_span_id?: string | null;
  parent_span_id?: string | null;
  attributes?: Record<string, unknown> | null;
  detail?: Record<string, unknown> | null;
}

export interface FourZoneRoundItem {
  round: number;
  model?: string | null;
  prefix_break_zone?: string | null;
  z1_sha?: string | null;
  z2_sha?: string | null;
  z3_sha?: string | null;
  z1_tokens?: number | null;
  z2_tokens?: number | null;
  z3_tokens?: number | null;
  z4_tokens?: number | null;
  expected_cacheable_tokens?: number | null;
  cached_tokens?: number | null;
  cache_hit_rate?: number | null;
}

export type PromptSnapshotBlock =
  | string
  | {
      kind?: string;
      label?: string;
      tokens?: number;
      tool?: string;
      status?: string;
      round?: number;
      elapsed_ms?: number;
      reason?: string;
      saved_tokens?: number;
      [key: string]: unknown;
    };

export interface OpsTraceDetailData {
  id: number;
  short_code?: string;
  otel_trace_id?: string | null;
  kind?: string;
  title?: string;
  status?: string; fail_reason?: string | null; duration_ms?: number | null; cost_cny?: number | null;
  cache_summary?: { cache_hit_rate?: number | null; cache_savings_cny?: number | null } | null;
  started_at?: string | null;
  finished_at?: string | null;
  trigger_ref?: string | null;
  spans?: OpsTraceSpanItem[];
  prompt_assembly_snapshot?: {
    layer0_blocks?: PromptSnapshotBlock[];
    layer1_injected?: PromptSnapshotBlock[];
    layer2_tool_pulls?: PromptSnapshotBlock[];
    skipped_blocks?: PromptSnapshotBlock[];
    [key: string]: unknown;
  } | null;
  four_zone_rounds?: FourZoneRoundItem[];
  context_flags?: {
    shrink_applied?: boolean;
    observation_masked?: boolean;
    headroom_pruned?: boolean;
  };
  linked_trajectory_id?: number | null; linked_trajectory_count?: number;
  judge_eval?: {
    overall_score: number | null;
    judge_model: string | null;
    failure_tags: string[];
    user_rating: string | null;
    user_reason: string | null;
    is_blindspot: boolean;
  } | null;
}

export interface OpsTraceListItem {
  id: number;
  short_code: string;
  otel_trace_id: string | null;
  kind: string;
  title: string;
  status: string;
  duration_ms: number;
  cost_cny: number | null;
  model: string | null;
  rounds: number;
  fault_tags: string[];
  judge_score: number | null;
  user_rating: string | null;
  started_at: string | null;
}

export interface ToolClusterModelStat {
  model: string;
  cluster_errors: number;
  target_calls: number;
  target_errors?: number;
  target_actionable_errors?: number;
  target_first_pass_rate?: number | null;
}

export interface ToolClusterItem {
  fingerprint: string;
  tool_target: string;
  error_code: string;
  error_family: string;
  occurrence_count: number;
  affected_workspace_count?: number;
  affected_trace_count?: number;
  self_healed_count?: number;
  self_heal_rate?: number | null;
  avg_elapsed_ms?: number | null;
  p95_elapsed_ms?: number | null;
  validation_fields?: string[];
  models?: ToolClusterModelStat[];
  sample_trace_codes?: string[];
  sample_arguments_preview?: string | null;
  sample_result_preview?: string | null;
  last_seen_at?: string | null;
}

export interface HarnessTriageData {
  generated_at: string; window_days: number; available_models?: string[];
  health_bar: {
    db_ok: boolean;
    worker: { alive: boolean; age_seconds: number | null };
    edge_fleet: { online_devices: number; avg_rtt_ms: number | null; pending_rpcs: number };
    judge: { configured: boolean; tripped: boolean; model: string | null };
    storage: { total_mb: number; top_table: string | null; top_table_pct: number };
    active_alerts: number;
    process_rss_mb: number | null;
  };
  north_star: {
    slo: {
      total_turns: number;
      effective_successful_turns: number;
      effective_turn_success_rate_pct: number | null;
      study_chat_cost_cny: number;
      cost_per_successful_turn_cny: number | null;
      failure_breakdown: Record<string, number>;
    };
    cache: {
      effective_cache_hit_rate: number | null;
      raw_cache_hit_rate: number | null;
      cache_savings_cny: number;
      prefix_break_zones: Record<string, number>;
      warm_cache_calls: number;
    };
    stream: {
      ttft_p50_ms: number | null;
      ttft_p95_ms: number | null;
      avg_output_tps: number | null;
      reasoning_token_share_pct: number | null;
    };
    tools: {
      total_calls: number;
      actionable_errors: number;
      expected_guard_blocks: number;
      self_healed_errors: number;
      duplicate_call_rate: number | null;
      retry_waste_tokens: number;
    };
    zero_progress_loop_rate_pct: number | null;
  };
  tool_triage: {
    stats: Record<string, unknown>;
    expected_guard_hidden_count: number;
    clusters: ToolClusterItem[];
    mcp_breakers: Array<{ name: string; state: string; failure_count: number; failure_threshold: number }>;
  };
  context_and_routing: {
    cache: {
      effective_cache_hit_rate: number | null;
      prefix_break_zones: Record<string, number>;
      cache_savings_cny: number;
    };
    break_samples: Array<{
      metric_id: number;
      zone: string;
      model: string | null;
      expected_cacheable_tokens: number;
      cached_tokens: number;
      lost_cache_tokens: number;
      cache_hit_rate: number | null;
      trace_ref: string | null;
      created_at: string | null;
    }>;
    self_heal: {
      context_shrink_rate_pct: number | null;
      observation_mask_rate_pct: number | null;
      tool_headroom_prune_rate_pct: number | null;
    };
    routing: {
      total_calls: number;
      fast_rule_calls: number;
      prototype_calls?: number;
      llm_fallback_calls: number;
      clarification_calls?: number;
      p95_ms: number | null;
      low_conf_count: number;
      low_conf_samples: Array<{
        id: number;
        headline: string;
        confidence: number | null;
        chosen_route: string | null;
        trace_ref: string | null;
        created_at: string | null;
      }>;
    };
  };
  turn_fuse_and_subagents: {
    trajectory: {
      turn_outcomes?: {
        turns?: number;
        fuse_interruption_rate?: number | null;
        stop_reason_buckets?: Record<string, number>;
      };
      subagents?: {
        calls?: number;
        p95_queue_wait_ms?: number | null;
        reserve_trigger_rate?: number | null;
        avg_cache_hit_rate?: number | null;
      };
    };
    samples: Array<{
      trace_ref: string;
      title: string;
      stop_reason: string;
      duration_ms: number;
      started_at: string | null;
    }>;
    checkpoints: Record<string, number>;
  };
}

export interface CognitiveHealthData {
  generated_at: string; window_days: number; available_models?: string[];
  memory: {
    total_items: number;
    active_items: number;
    accessed_active_in_window: number;
    active_recall_pct: number | null;
    tiers: Record<string, Record<string, number>>;
    embedding_alignment: {
      active_model: string | null;
      embedded_active_items: number;
      mismatch_count: number;
      by_model: Record<string, number>;
    };
    nli_summary: {
      total_resolutions: number;
      degraded_no_supersede: number;
      lexical_fallback: number;
      epoch_fail_open: number;
      events: Record<string, number>;
    };
    pipelines: Array<{
      name: string;
      calls: number;
      errors: number;
      degraded_fallbacks: number;
      p95_ms: number | null;
      sample_trace_ref: string | null;
    }>;
  };
  rag: {
    caches: {
      l1: { hits?: number; misses?: number; size?: number };
      l2: { hits?: number; misses?: number; size?: number };
      combined_hit_rate_pct: number | null;
    };
    retrieval: { calls: number; errors: number; p95_ms: number | null };
    rerank: {
      counts: Record<string, number>;
      total: number;
      degraded_rate_pct: number | null;
      refused_rate_pct: number | null;
    };
    index_coverage: {
      total_chunks: number;
      embedded_chunks: number;
      vector_coverage_pct: number | null;
      documents_by_status: Record<string, number>;
      pending_index_docs: number;
      failed_index_docs: number;
    };
    miss_count: number;
    miss_samples: Array<{
      id: number;
      query_preview: string;
      domain: string;
      rerank_mode: string;
      chunks_returned: number;
      coverage_or_score: number | null;
      duration_ms: number | null;
      reason: string;
      trace_ref: string | null;
      created_at: string | null;
    }>;
  };
}

export interface SystemStabilityData {
  generated_at: string; window_days: number; available_models?: string[];
  http: {
    total_requests: number;
    count_4xx: number;
    count_5xx: number;
    count_403: number;
    count_429: number;
    availability_pct: number | null;
    p95_ms: number | null;
    p99_ms: number | null;
    slowest_routes: Array<{ route: string; requests: number; p95_ms: number }>;
  };
  concurrency: {
    active_study_turns: number;
    global_limit: number;
    workspace_limit: number;
    peak_active_study_turns: number;
    study_capacity_429: number;
    rate_limit_429: { read: number; write: number; llm: number };
    active_rate_buckets: number;
  };
  database: {
    pool_size: number | null;
    checked_out: number | null;
    checked_in: number | null;
    overflow: number | null;
    pg_active_conns: number | null;
    pg_idle_conns: number | null;
    lock_waits: number;
  };
  host: {
    process_rss_mb: number | null;
    host_ram_budget_mb: number;
    uptime_seconds: number | null;
    event_loop_lag: { samples: number; p50_ms: number | null; p95_ms: number | null; max_ms: number | null };
  };
  queues_and_alerts: {
    queues: Record<string, { counts: Record<string, number>; oldest_pending_seconds: number }>;
    worker: { alive: boolean; age_seconds: number | null; last_seen: string | null };
    alerts: {
      active_firing: number;
      total_monitors: number;
      monitors: Array<{ monitor: string; observation: string; incident_state: string; reason: string }>;
    };
  };
  edge_fleet: {
    online_devices: number;
    avg_rtt_ms: number | null;
    pending_rpcs: number;
    recent_error_count?: number;
    recent_errors?: Array<{ id: number; error_code: string | null; headline: string; created_at: string | null }>;
  };
  providers: Array<{
    provider: string;
    top_models: string[];
    calls: number;
    success_rate_pct: number | null;
    ttft_p95_ms: number | null;
    errors: Record<string, number>;
    sample_trace_ref: string | null;
  }>;
  mcp_breakers: Array<{ name: string; state: string; failure_count: number; failure_threshold: number }>;
  storage: { retention_days: number; total_mb: number; tables: Record<string, { total_mb?: number; rows_est?: number }> };
  spend_fuse: { spent_cny?: number | null; daily_limit_cny?: number | null; today_cny?: number | null; limit_cny?: number | null; day?: string; reason?: string | null; tripped?: boolean | null; degraded_features?: string[]; };
  security_guardrails: {
    degraded_no_llm_count: number;
    secret_redacted_count: number;
    outbound_blocked_count: number;
    budget_blocked_count: number;
    http_403_count: number;
  };
}
