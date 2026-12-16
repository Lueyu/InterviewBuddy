import { api } from './client';

export type EvalTier = 'smoke' | 'full' | 'recheck';
export type EvalTarget = 'local' | 'ecs';
export type EvalJudgeMode = 'antigravity' | 'api' | 'hybrid';
export type EvalRunStatus = 'RUNNING' | 'BUDGET_ABORTED' | 'COMPLETED' | 'FAILED';

export type EvalVerdict = 'PASS' | 'FAIL' | 'REDLINE_FAIL' | 'INFRA_ERROR' | 'ADVISORY';
export type EvalJudgeVerdictLabel = 'PASS' | 'FAIL' | 'REDLINE_FAIL';

export type EvalTicketSeverity = 'P0' | 'P1' | 'P2';
export type EvalTicketStatus =
  | 'OPEN'
  | 'SELECTED'
  | 'FIXING'
  | 'RECHECKING'
  | 'VERIFIED_FIXED'
  | 'PROMOTED'
  | 'WONT_FIX';

export type EvalFailureAttribution =
  | 'Deterministic Bug'
  | 'Flaky'
  | 'Infra-Env'
  | 'Judge Failure';

export type EvalTaxonomyCategory =
  | 'AUTH_TENANT_ISOLATION'
  | 'GROUNDING_HALLUCINATION'
  | 'REACT_TOOL_TRAJECTORY'
  | 'RAG_RETRIEVAL_RERANK'
  | 'MEMORY_CONTEXT_DRIFT'
  | 'WORKFLOW_ROUTING_STATE'
  | 'EXAM_SCORING_CONTRACT'
  | 'STREAMING_PERSISTENCE_RELIABILITY'
  | 'UI_VIEWPORT_INTERACTION';

export interface EvalRunSummary {
  id?: number;
  run_id: string;
  tier: EvalTier;
  target: EvalTarget;
  judge_mode: EvalJudgeMode;
  status: EvalRunStatus;
  release_sha: string | null;
  target_models: string[];
  simulator_models: string[];
  judge_models: string[];
  budget_cap_cny: number;
  total_cost_cny: number;
  cost_per_success_cny: number | null;
  total_cases: number;
  passed_cases: number;
  redline_fail_count: number;
  pass_at_1: number | null;
  pass_pow_3: number | null;
  flakiness_rate: number | null;
  ttft_p50_ms: number | null;
  ttft_p95_ms: number | null;
  e2e_p95_ms: number | null;
  l1_summary: Record<string, unknown>;
  domain_breakdown: Record<string, Record<string, unknown>>;
  attribution_breakdown: Record<string, number>;
  manifest: Record<string, unknown>;
  judge_kappa: number | null;
  judge_advisory: boolean;
  created_at: string | null;
  finished_at: string | null;
}

export interface EvalDefectTicket {
  id: number;
  ticket_code: string;
  run_id: string;
  taxonomy_category: EvalTaxonomyCategory | string;
  domain: string;
  module_target: string;
  severity: EvalTicketSeverity;
  is_redline: boolean;
  redline_code: string | null;
  failure_attribution: EvalFailureAttribution | string;
  status: EvalTicketStatus;
  title: string;
  summary: string;
  case_count: number;
  sample_case_ids: number[];
  related_files: string[];
  fix_prompt_md?: string;
  recheck_run_id: string | null;
  recheck_passed: boolean | null;
  promoted_case_keys: string[];
  promoted_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface EvalCaseSummary {
  id: number;
  run_id: string;
  ticket_id: number | null;
  scenario_id: string;
  trial_index: number;
  domain: string;
  is_p0_chain: boolean;
  target_model: string;
  simulator_model: string | null;
  verdict: EvalVerdict;
  is_redline: boolean;
  redline_codes: string[];
  failure_attribution: string | null;
  taxonomy_category: string | null;
  outcome_score: number | null;
  ttft_ms: number | null;
  duration_ms: number;
  cost_cny: number;
  otel_trace_id: string | null;
  session_id: number | null;
  screenshot_paths: string[] | Record<string, string>;
  created_at: string | null;
}

export interface EvalJudgeVerdictItem {
  id: number;
  eval_case_id: number;
  run_id: string;
  judge_mode: string;
  judge_model: string;
  verdict: EvalJudgeVerdictLabel;
  evidence_span: string;
  failure_tag: string | null;
  advisory: boolean;
  human_verdict: EvalJudgeVerdictLabel | null;
  human_note: string | null;
  calibrated_by: string | null;
  calibrated_at: string | null;
  created_at: string | null;
}

export interface EvalCaseDetail extends EvalCaseSummary {
  trajectory_metrics: Record<string, unknown>;
  constraint_checks: Record<string, unknown>;
  judge_packet: Record<string, unknown>;
  judge_verdicts: EvalJudgeVerdictItem[];
}

export interface EvalCalibrationSampleItem {
  verdict_id: number;
  eval_case_id: number;
  scenario_id: string;
  domain: string;
  target_model: string;
  trial_index: number;
  judge_mode: string;
  judge_model: string;
  judge_verdict: EvalJudgeVerdictLabel;
  evidence_span: string;
  failure_tag: string | null;
  advisory: boolean;
  human_verdict: EvalJudgeVerdictLabel | null;
  human_note: string | null;
  screenshot_paths?: string[] | Record<string, string>;
  prompt_preview?: string;
  assistant_preview?: string;
  class_a_passed?: boolean;
}

export interface EvalFeedbackSnapshot {
  id: number;
  workspace_id: number;
  is_eval: boolean;
  source_kind: 'chat_dislike' | 'chat_like' | 'global_feedback' | 'exam_ambiguity' | string;
  session_id: number | null;
  message_id: number | null;
  trace_id: string | null;
  route: string;
  viewport: string;
  reason_tag: string | null;
  note: string | null;
  context_summary: Record<string, unknown>;
  linked_ticket_id: number | null;
  status: 'NEW' | 'TRIAGED' | 'IN_PROGRESS' | 'RESOLVED' | 'PROMOTED' | 'DISMISSED' | string;
  resolved_run_id?: string | null;
  resolved_branch?: string | null;
  resolved_note?: string | null;
  resolved_at?: string | null;
  created_at: string | null;
}

export interface EvalOverviewData {
  generated_at?: string;
  runs: EvalRunSummary[];
  latest_run?: EvalRunSummary | null;
  kpis?: {
    pass_at_1: number | null;
    pass_pow_3: number | null;
    flakiness_rate: number | null;
    ttft_p50_ms?: number | null;
    ttft_p95_ms: number | null;
    e2e_p95_ms?: number | null;
    cost_per_success_cny: number | null;
    total_cost_cny?: number | null;
    budget_cap_cny?: number | null;
    redline_fail_count: number;
    judge_kappa: number | null;
    judge_advisory: boolean;
  };
  redlines: EvalDefectTicket[];
  tickets: EvalDefectTicket[];
  taxonomy_breakdown: Record<string, number>;
  attribution_breakdown: Record<string, number>;
  calibration_queue?: EvalCalibrationSampleItem[];
  feedback_snapshots: EvalFeedbackSnapshot[];
}

export interface EvalRunDetailData {
  run: EvalRunSummary;
  cases: EvalCaseSummary[];
  tickets: EvalDefectTicket[];
  calibration_queue?: EvalCalibrationSampleItem[];
}

export interface EvalTicketDetailData {
  ticket: EvalDefectTicket;
  cases: EvalCaseSummary[];
  evidence_spans?: string[];
  affected_files?: string[];
}

export interface EvalCalibrationRequestItem {
  verdict_id: number;
  human_verdict: EvalJudgeVerdictLabel;
  human_note?: string | null;
}

export interface EvalCalibrationResponse {
  case_count?: number;
  minimum_cases?: number;
  kappa_defined?: boolean;
  run_id: string;
  sample_size: number;
  observed_agreement: number;
  cohens_kappa: number;
  advisory: boolean;
  threshold: number;
}

export interface EvalExportTasksBundle {
  group_by: 'module' | 'ticket';
  ticket_codes: string[];
  bundles: Array<{
    key: string;
    module_target: string;
    ticket_codes: string[];
    recheck_commands: string[];
    markdown: string;
    payload?: Record<string, unknown>;
  }>;
  combined_markdown?: string;
}

export interface EvalWorkspaceResetResult {
  workspace_slug: string;
  seed_version: string;
  seeded?: Record<string, number>;
  target_model?: string | null;
}

export interface EvalWorkspaceModelResult {
  workspace_slug: string;
  target_model: string;
}

function buildQuery(params: Record<string, string | number | undefined>): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== '') qs.set(k, String(v));
  }
  const s = qs.toString();
  return s ? `?${s}` : '';
}

export const evalTelemetryApi = {
  overview: (params?: { days?: number; target?: 'all' | 'local' | 'ecs' }) =>
    api.get<EvalOverviewData>(
      `/ops/eval/overview${buildQuery({
        days: params?.days ?? 30,
        target: params?.target ?? 'all',
      })}`,
    ),

  getRun: (runId: string) =>
    api.get<EvalRunDetailData>(`/ops/eval/runs/${encodeURIComponent(runId)}`),

  getCase: (caseId: number) =>
    api.get<EvalCaseDetail>(`/ops/eval/cases/${caseId}`),

  getTicket: (ticketCode: string) =>
    api.get<EvalTicketDetailData>(`/ops/eval/tickets/${encodeURIComponent(ticketCode)}`),

  patchTicketStatus: (ticketCode: string, status: EvalTicketStatus) =>
    api.patch<EvalDefectTicket>(`/ops/eval/tickets/${encodeURIComponent(ticketCode)}`, {
      status,
    }),

  exportTicketTasks: (ticketCodes: string[], groupBy: 'module' | 'ticket' = 'module') =>
    api.post<EvalExportTasksBundle>('/ops/eval/tickets/export-tasks', {
      ticket_codes: ticketCodes,
      group_by: groupBy,
    }),

  promoteTicket: (
    ticketCode: string,
    payload: {
      recheck_run_id: string;
      recheck_passed: boolean;
      regression_cases: Record<string, unknown>[];
    },
  ) =>
    api.post<EvalDefectTicket>(
      `/ops/eval/tickets/${encodeURIComponent(ticketCode)}/promote`,
      payload,
    ),

  submitCalibration: (runId: string, items: EvalCalibrationRequestItem[]) =>
    api.post<EvalCalibrationResponse>('/ops/eval/calibration', {
      run_id: runId,
      items,
    }),

  listFeedbackSnapshots: (params?: { status?: string; limit?: number }, signal?: AbortSignal) =>
    api.get<{ items: EvalFeedbackSnapshot[]; total?: number }>(
      `/ops/eval/feedback-snapshots${buildQuery({
        status: params?.status ?? 'all',
        limit: params?.limit ?? 50,
      })}`,
      signal,
    ),

  patchFeedbackSnapshot: (
    snapshotId: number,
    payload: {
      status: 'NEW' | 'TRIAGED' | 'IN_PROGRESS' | 'RESOLVED' | 'PROMOTED' | 'DISMISSED';
      resolved_run_id?: string | null;
      resolved_branch?: string | null;
      resolved_note?: string | null;
    },
  ) =>
    api.patch<EvalFeedbackSnapshot>(`/ops/eval/feedback-snapshots/${snapshotId}`, payload),

  resetWorkspace: (payload?: { seed_version?: string; confirm?: boolean; target_model?: string | null }) =>
    api.post<EvalWorkspaceResetResult>('/ops/eval/workspace/reset', {
      seed_version: payload?.seed_version ?? 'v1',
      confirm: payload?.confirm ?? true,
      target_model: payload?.target_model ?? null,
    }),

  setWorkspaceModel: (targetModel: string) =>
    api.put<EvalWorkspaceModelResult>('/ops/eval/workspace/model', {
      target_model: targetModel,
    }),
};
