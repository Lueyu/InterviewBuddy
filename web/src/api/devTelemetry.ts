import { api, downloadNativeBlob } from './client';

export interface OpsSummaryData {
  generated_at: string;
  window_days: number;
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
  recentCalls: (limit = 60, signal?: AbortSignal, scope: { days?: number; model?: string } = {}) =>
    api.get<{ items: OpsRecentCall[] }>(`/ops/metrics/recent${buildQuery({ limit, ...scope })}`, signal),
  health: (signal?: AbortSignal) => api.get<OpsHealthData>('/ops/health', signal),
  httpErrors: (signal?: AbortSignal) => api.get<OpsHttpErrorsData>('/ops/http-errors', signal),
  alerts: (signal?: AbortSignal) => api.get<OpsAlertsData>('/ops/alerts', signal),
  analytics: (
    params: { days: number; model?: string; category?: string },
    signal?: AbortSignal,
  ) =>
    api.get<DiagnosticsAnalyticsData>(`/ops/diagnostics/analytics${buildQuery(params)}`, signal),
  listDiagnostics: (
    params: {
      days: number;
      category?: string;
      outcome?: string;
      error_code?: string;
      model?: string;
      search?: string;
      limit?: number;
      offset?: number;
    },
    signal?: AbortSignal,
  ) =>
    api.get<{ total: number; limit: number; offset: number; items: DiagnosticListItem[] }>(
      `/ops/diagnostics${buildQuery(params)}`,
      signal,
    ),
  getDiagnosticDetail: (id: number, signal?: AbortSignal) =>
    api.get<DiagnosticDetailData>(`/ops/diagnostics/${id}`, signal),
  exportBundleText: async (params: {
    format: 'markdown' | 'json';
    days: number;
    include?: string;
    template?: ExportTemplateId;
    model?: string;
    category?: string;
  }): Promise<string> => {
    const blob = await downloadNativeBlob(`/ops/diagnostics/export${buildQuery(params)}`);
    return blob.text();
  },
  exportBundleBlob: (params: {
    format: 'markdown' | 'json';
    days: number;
    include?: string;
    template?: ExportTemplateId;
    model?: string;
    category?: string;
  }): Promise<Blob> =>
    downloadNativeBlob(`/ops/diagnostics/export${buildQuery({ ...params, download: true })}`),
  exportSingleText: async (
    id: number,
    params: {
      format: 'markdown' | 'json' | 'pytest';
      layers?: string;
      include_similar?: boolean;
      include_prompt?: boolean;
    },
  ): Promise<string> => {
    const blob = await downloadNativeBlob(`/ops/diagnostics/${id}/export${buildQuery(params)}`);
    return blob.text();
  },
  exportSingleBlob: (
    id: number,
    params: {
      format: 'markdown' | 'json' | 'pytest';
      layers?: string;
      include_similar?: boolean;
      include_prompt?: boolean;
    },
  ): Promise<Blob> =>
    downloadNativeBlob(
      `/ops/diagnostics/${id}/export${buildQuery({ ...params, download: true })}`,
    ),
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
    api.get<{
      id: number;
      short_code?: string;
      otel_trace_id?: string | null;
      duration_ms?: number | null;
      spans?: Array<{
        id?: number;
        name: string;
        status: string;
        duration_ms: number;
        offset_ms?: number;
        depth?: number;
        otel_span_id?: string | null;
        parent_span_id?: string | null;
        attributes?: Record<string, unknown> | null;
        detail?: Record<string, unknown> | null;
      }>;
    }>(`/ops/traces/${encodeURIComponent(String(traceRef))}`, signal),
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
  release_sha: string | null;
  experiment_id: number | null;
  variant: string | null;
  created_at: string | null;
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
  generated_at: string;
  window_days: number;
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
}
