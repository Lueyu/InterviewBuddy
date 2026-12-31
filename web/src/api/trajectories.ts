import { api } from './client';

type TrajectoryKind = 'study_chat_react' | 'replay' | 'fork' | string;
export type TrajectoryReplayMode = 'frozen_recorded' | 'frozen_tools';
export type ToolReplayPolicy = 'frozen_only' | 'frozen_or_readonly';
export type TrajectoryDiffStepStatus = 'inherited' | 'identical' | 'diverged' | 'added' | 'removed';

interface TrajectoryToolCall {
  id: string;
  name: string;
  arguments: string;
  type?: string;
}

interface TrajectoryToolObservation {
  tool_call_id?: string;
  tool_name?: string;
  side_effect_level?: string;
  status?: string;
  error_code?: string | null;
  truncated?: boolean;
  elapsed_ms?: number;
  content?: string;
}

interface TrajectoryStepDiff {
  step_index: number;
  status: TrajectoryDiffStepStatus;
  parent_tool_calls: TrajectoryToolCall[];
  child_tool_calls: TrajectoryToolCall[];
  tool_name_changed: boolean;
  tool_args_changed: boolean;
  content_changed: boolean;
  parent_content_preview: string;
  child_content_preview: string;
}

export interface TrajectoryDiff {
  fork_from_step: number;
  first_diverged_step: number | null;
  parent_total_steps: number;
  child_total_steps: number;
  tool_sequence_match_rate: number;
  final_answer_changed: boolean;
  token_delta: number;
  stop_reason_parent?: string | null;
  stop_reason_child?: string | null;
  steps: TrajectoryStepDiff[];
}

export interface TrajectorySummary {
  id: number;
  short_code: string;
  workspace_id: number;
  trace_id: number | null;
  trace_short_code?: string | null;
  session_id: number | null;
  message_id: number | null;
  kind: TrajectoryKind;
  status: string;
  model: string | null;
  provider: string | null;
  prompt_bundle_version: string | null;
  prompt_sha256: string | null;
  tool_schema_sha256: string | null;
  parent_trajectory_id: number | null;
  fork_from_step: number | null;
  replay_mode: string | null;
  total_steps: number;
  total_tokens: number;
  stop_reason: string | null;
  final_text: string | null;
  decision_diff: TrajectoryDiff | null;
  is_eval: boolean;
  created_at: string | null;
}

export interface TrajectoryStep {
  id: number;
  trajectory_id: number;
  step_index: number;
  round_no: number;
  messages: Array<Record<string, unknown>>;
  tools: Array<Record<string, unknown>> | null;
  tool_choice: unknown;
  model: string | null;
  prompt_version: string | null;
  prompt_sha256: string | null;
  assistant_content: string | null;
  tool_calls: TrajectoryToolCall[];
  tool_observations: TrajectoryToolObservation[];
  finish_reason: string | null;
  usage: {
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens?: number;
    [key: string]: unknown;
  } | null;
  replayed_from_step_id: number | null;
  created_at: string | null;
}

export interface TrajectoryListResponse {
  items: TrajectorySummary[];
  total: number;
}

export interface TrajectoryDetailResponse {
  trajectory: TrajectorySummary;
  steps: TrajectoryStep[];
  decision_diff: TrajectoryDiff | null;
  parent: TrajectorySummary | null;
}

export interface TrajectoryReplayRequest {
  model_override?: string | null;
  provider_override?: string | null;
  system_prompt_override?: string | null;
  freeze_tools?: boolean;
  replay_mode?: TrajectoryReplayMode;
  tool_replay_policy?: ToolReplayPolicy;
}

export interface TrajectoryReplayResponse {
  trajectory: TrajectorySummary;
  steps: TrajectoryStep[];
  diff: TrajectoryDiff;
}

export interface TrajectoryForkRequest {
  fork_from_step: number;
  model_override?: string | null;
  provider_override?: string | null;
  system_prompt_override?: string | null;
  freeze_tools?: boolean;
  tool_replay_policy?: ToolReplayPolicy;
}

export interface TrajectoryForkResponse {
  parent: TrajectorySummary;
  fork: TrajectorySummary;
  steps: TrajectoryStep[];
  diff: TrajectoryDiff;
}

function buildQuery(params: Record<string, string | number | boolean | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '' || v === 'all') continue;
    sp.set(k, String(v));
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : '';
}

export const trajectoriesApi = {
  list: (
    params: {
      kind?: string;
      model?: string;
      trace_id?: number | null;
      q?: string;
      include_eval?: boolean;
      limit?: number;
      offset?: number;
    } = {},
    signal?: AbortSignal,
  ) =>
    api.get<TrajectoryListResponse>(`/ops/trajectories${buildQuery(params)}`, signal),

  getDetail: (trajectoryId: number, signal?: AbortSignal) =>
    api.get<TrajectoryDetailResponse>(`/ops/trajectories/${trajectoryId}`, signal),

  replay: (trajectoryId: number, body: TrajectoryReplayRequest = {}) =>
    api.post<TrajectoryReplayResponse>(`/ops/trajectories/${trajectoryId}/replay`, {
      freeze_tools: true,
      replay_mode: 'frozen_recorded',
      tool_replay_policy: 'frozen_only',
      ...body,
    }),

  fork: (trajectoryId: number, body: TrajectoryForkRequest) =>
    api.post<TrajectoryForkResponse>(`/ops/trajectories/${trajectoryId}/fork`, {
      freeze_tools: true,
      tool_replay_policy: 'frozen_only',
      ...body,
    }),
};
