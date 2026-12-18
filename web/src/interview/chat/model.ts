import { fromMarkdown } from "mdast-util-from-markdown";
import { reviewCitation } from "./reviewCitation";
import type {
  ProcessMeta,
  ProcessTimelineItem,
  StructuredError,
} from "../../api/client";
import type { TeachingBlock } from "../teaching/teachingTypes";
import type { StudyMasteryState } from "../../api/curriculum";
import sharedIntentSpec from "./intent_routing_v1.json";

export const roles = [
  { id: "interviewer", name: "面试官", detail: "模拟面试和作答评估" },
  { id: "exam", name: "考官", detail: "组卷和正式考试" },
  { id: "coach", name: "教练", detail: "讲解、学习计划和练习" },
  { id: "analyst", name: "分析师", detail: "能力证据和岗位差距" },
  { id: "resume", name: "简历顾问", detail: "岗位匹配和项目表达" },
  { id: "collect", name: "素材管家", detail: "检索题库和导入面经" },
] as const;

export const workflows = [
  {
    id: "mock",
    name: "完整模拟面试",
    role: "interviewer",
    prompt:
      "先给我完整模拟面试的大纲，说明每个环节考察什么。准备好后从自我介绍开始，一次只问一个问题。",
  },
] as const;

export type Role = (typeof roles)[number]["id"];
export type Workflow = (typeof workflows)[number]["id"];
export type InterviewerPressure = "gentle" | "realistic" | "stress";

interface MessageTraceSpan {
  id?: number | string;
  otel_trace_id?: string | null;
  otel_span_id?: string | null;
  parent_span_id?: string | null;
  span_kind?: string | null;
  name: string;
  status: string;
  duration_ms: number;
  offset_ms?: number;
  cost_cny?: number | null;
  depth?: number;
  attributes?: Record<string, unknown> | null;
  detail?: Record<string, unknown> | null;
}

export interface MessageTraceStep {
  label: string;
  stage?: string;
  durationMs?: number;
}

export interface PromptAssemblyLayer0Block {
  kind: string;
  label: string;
  tokens: number;
  cache_stable?: boolean;
}

export interface PromptAssemblyLayer1Item {
  kind: string;
  label: string;
  tokens: number;
  score?: number | null;
  source_id?: string | null;
  mtype?: string;
  tier?: MemoryTier | string;
  attachment_kind?: string;
  pinned?: boolean;
}

export interface PromptAssemblySkippedBlock {
  kind: string;
  label: string;
  reason: string;
  saved_tokens: number;
  source_id?: string | null;
}

export interface PromptAssemblyToolPull {
  tool?: string;
  name?: string;
  tokens?: number;
  summary?: string;
}

export interface PromptAssemblySnapshot {
  total_tokens: number;
  prefix_cache_tokens: number;
  prefix_sha256?: string;
  turn_profile?: string;
  layer0_blocks?: PromptAssemblyLayer0Block[];
  layer1_injected?: PromptAssemblyLayer1Item[];
  layer2_available_tools?: string[];
  layer2_tool_pulls?: PromptAssemblyToolPull[];
  skipped_blocks?: PromptAssemblySkippedBlock[];
}

export interface PromptDebugSegment {
  key: "system" | "memory" | "history" | "tools" | "attachments" | string;
  label_zh: string;
  label_en: string;
  tokens: number;
  pct: number;
}

export interface PromptDebugMemoryItem {
  memory_id?: number | string | null;
  mtype: string;
  tier?: string;
  score?: number | null;
  content: string;
  provenance?: string;
}

export interface PromptDebugFilteredMemory {
  memory_id?: number | string | null;
  mtype: string;
  score?: number | null;
  reason?: string;
  content: string;
}

export interface PromptDebugReactStep {
  step: number;
  tool_name: string;
  status: string;
  duration_ms?: number | null;
  args_preview?: string;
  result_preview?: string;
}

export interface PromptDebugPayload {
  version: string;
  payload_bytes?: number;
  budget_bytes?: number;
  truncated?: boolean;
  call_summary?: {
    provider?: string | null;
    requested_model?: string | null;
    reported_model?: string | null;
    tier?: string | null;
    thinking_mode?: string | null;
    context_window?: number;
    output_limit?: number;
    prompt_tokens_est?: number;
    prompt_tokens_actual?: number | null;
    completion_tokens_actual?: number | null;
    cached_tokens?: number | null;
    cache_hit_rate?: number | null;
    elapsed_ms?: number | null;
    ttft_ms?: number | null;
    finish_reason?: string | null;
    outcome?: string | null;
    headroom_guard_triggered?: boolean;
    tools_pruned_reason?: string | null;
  };
  token_breakdown?: {
    total_tokens: number;
    estimated_total_tokens?: number;
    context_window?: number;
    utilization_pct?: number | null;
    segments: PromptDebugSegment[];
  };
  system_prompt?: {
    text: string;
    tokens: number;
    full_chars?: number;
    truncated?: boolean;
    active_skills?: string[];
    role?: string | null;
  };
  memories?: {
    injected_count: number;
    injected: PromptDebugMemoryItem[];
    filtered_out_count: number;
    filtered_threshold?: number | null;
    filtered_samples?: PromptDebugFilteredMemory[];
  };
  history?: {
    turn_count: number;
    collapsed_earlier_count: number;
    pinned_facts_count?: number;
    has_rolling_summary?: boolean;
    turns?: Array<{ role: string; chars: number; preview: string }>;
  };
  tools?: {
    active_count: number;
    total_available_count: number;
    active_names: string[];
    skipped_count: number;
    skipped_reason?: string | null;
    tokens: number;
    saved_tokens_est?: number;
    schemas_preview?: Array<{ name: string; description?: string; param_count?: number }>;
  };
  attachments?: Array<{ kind: string; label: string; chars: number; tokens: number; preview?: string }>;
  react_steps?: PromptDebugReactStep[];
  raw_messages?: Array<{ role: string; chars: number; content: string; truncated?: boolean }>;
}

export type ThinkingMode = "enabled" | "disabled";

export interface MessageTrace {
  stage?: string;
  model?: string;
  reasoning?: string;
  error_kind?: string;
  duration_ms?: number;
  totalMs?: number;
  trace_db_id?: number;
  trace_short_code?: string;
  otel_trace_id?: string;
  active_skill?: string;
  prompt_debug?: PromptDebugPayload | null;
  prompt_assembly_snapshot?: PromptAssemblySnapshot | null;
  prefix_cache?: {
    prompt_tokens?: number | null;
    cached_tokens?: number | null;
    cache_hit_rate?: number | null;
    cache_savings_cny?: number | null;
  };
  latency?: {
    first_visible_body_ms?: number;
    gather_sources_ms?: number;
    [key: string]: unknown;
  };
  spans?: MessageTraceSpan[];
  steps?: MessageTraceStep[];
  live_tool_steps?: Array<{
    tool: string;
    status: string;
    round?: number;
    elapsed_ms?: number | null;
    duration_ms?: number | null;
    args_summary?: string;
    result_summary?: string;
  }>;
  process_timeline?: ProcessTimelineItem[];
  process_meta?: ProcessMeta | null;
  [key: string]: unknown;
}

export interface ModelCapabilities {
  vision: boolean;
  native_pdf: boolean;
  reasoning: boolean;
}

export interface ModelOption {
  id: string;
  model: string;
  label: string;
  provider_id?: string;
  provider?: string;
  provider_name?: string;
  enabled?: boolean;
  has_key?: boolean;
  shared?: boolean;
  capabilities: ModelCapabilities;
}

export type ContextAttachmentKind =
  | "file"
  | "url"
  | "question"
  | "project"
  | "exam"
  | "jd"
  | "note";

export interface ContextAttachment {
  id: string;
  kind: ContextAttachmentKind;
  ref_id?: string | number;
  label: string;
  subtitle?: string;
  url?: string;
  content_preview?: string;
  pinned?: boolean;
  unpin?: boolean;
  isImage?: boolean;
  sizeBytes?: number;
}

export interface PressureControlPayload {
  open_widget: boolean;
  requested_mode?: InterviewerPressure | null;
  rule_id?: string;
}
export type Intent =
  | "exam"
  | "plan"
  | "practice"
  | "quiz"
  | "benchmark"
  | "jd"
  | "import"
  | "questions"
  | "flashcard"
  | "history";
export type WorkflowOperation =
  | { operation: "start"; workflow: Workflow }
  | { operation: "pause" | "resume" | "skip" | "advance" | "converge" }
  | { operation: "change"; step?: number; label: string };

export type SessionActiveMode = "free" | "interview" | "mock" | "project" | "voice_mock";

export interface MockConditionalState {
  mode?: "mock_adaptive" | string;
  step: number;
  transition?:
    | "STAGE_INIT"
    | "HOLD_FOR_CLARIFICATION"
    | "GIVE_SCAFFOLD_HINT"
    | "PROBE_DEEP_FOLLOWUP"
    | "STAGE_CAP_REACHED"
    | "CONVERGE_TO_REPORT"
    | "READY_NEXT_STAGE"
    | string;
  badge_code?: string;
  signal_source?: string;
  title_zh: string;
  title_en: string;
  reason_zh: string;
  reason_en: string;
  coach_title_zh?: string;
  coach_title_en?: string;
  coach_reason_zh?: string;
  coach_reason_en?: string;
  followup_count?: number;
  hints_given?: number;
  clarify_count?: number;
  allow_same_stage_reanswer?: boolean;
  can_converge?: boolean;
  signals?: Record<string, unknown>;
  _debug?: {
    transition?: string;
    badge_code?: string;
    signal_source?: string;
    signals?: Record<string, unknown>;
  };
}

export interface ProjectSubagentState {
  mode?: "project_subagent" | string;
  revision?: number;
  project_id?: number | null;
  transition?:
    | "REQUIRE_PROJECT_BINDING"
    | "LOCATE_ENTRY_SYMBOLS"
    | "TRACE_CALL_CHAIN"
    | "PROPOSE_GAP_REMEDIATION"
    | "SYNTHESIZE_STAR_DEFENSE"
    | string;
  badge_code?: string;
  signal_source?: string;
  title_zh: string;
  title_en: string;
  reason_zh: string;
  reason_en: string;
  coach_title_zh?: string;
  coach_title_en?: string;
  coach_reason_zh?: string;
  coach_reason_en?: string;
  signals?: Record<string, unknown>;
  _debug?: {
    transition?: string;
    badge_code?: string;
    signal_source?: string;
    signals?: Record<string, unknown>;
  };
}

export interface WorkflowRun {
  id: Workflow;
  revision: number;
  current: number;
  status: "running" | "paused" | "completed";
  steps: string[];
  skipped: number[];
  run_id?: string;
  step_revision?: number;
  boundary_message_id?: number;
  completed_steps?: number[];
  conditional_state?: MockConditionalState;
}

export type MockPurpose = "mock_question" | "mock_answer" | "mock_report";
export interface WorkflowMessageScope {
  run_id: string;
  step: number;
  step_revision: number;
  revision?: number;
  boundary_message_id?: number;
  purpose: MockPurpose;
}

export interface ChatSource {
  kind: string;
  id: number | string;
  label: string;
  text?: string;
  provenance?: string;
  source_authority?: string;
  untrusted?: boolean;
}

export interface LibraryInventory {
  total: number;
  language: "zh-CN" | "en";
  items: {
    id: number;
    title: string;
    difficulty: number;
    topic: string;
    tags: string[];
  }[];
}

export interface ToolProposalPreviewField {
  label: string;
  value: string;
}

export interface ToolProposalDiffField {
  label: string;
  before: string;
  after: string;
}

export interface ToolProposalFileDiff {
  file_path: string;
  resource_kind?: "skill" | "pack" | "profile_doc" | string;
  op?: "create" | "update" | string;
  before?: string | null;
  after: string;
  before_version?: number | null;
  after_version?: number | null;
  truncated?: boolean;
}

export interface ClientEffect {
  type:
    | "refresh_context"
    | "refresh_session"
    | "set_theme"
    | "set_locale"
    | "set_tactile_sound"
    | "set_session_model"
    | "set_interviewer_pressure"
    | "switch_workspace"
    | "toggle_question_favorite"
    | "navigate"
    | "highlight"
    | string;
  value?: unknown;
  enabled?: boolean;
  model_id?: string;
  mode?: InterviewerPressure | "normal";
  interrupt_enabled?: boolean;
  slug?: string;
  short_code?: string;
  favorited?: boolean;
  target?: string;
  route?: string;
  path?: string;
  to?: string;
  highlight?: string;
  section?: string;
  scroll_to?: string;
}

export interface GithubRepoItem {
  full_name: string;
  name: string;
  html_url: string;
  private?: boolean;
  language?: string;
  description?: string;
  default_branch?: string;
  stars?: number;
  updated_at?: string | null;
}

export interface ConfigCardPayload {
  kind?:
    | "status_card"
    | "secret_form"
    | "github_connect"
    | "upload_handoff"
    | "audit_receipt"
    | "guarded_link"
    | "receipt"
    | "diff_approve"
    | "confirm_phrase"
    | "deny"
    | "deny_with_link"
    | string;
  card_kind?:
    | "receipt"
    | "audit_receipt"
    | "diff_approve"
    | "confirm_phrase"
    | "secret_form"
    | "deny"
    | "deny_with_link"
    | "guarded_link"
    | "status_card"
    | "github_connect"
    | "upload_handoff"
    | string;
  domain?: string;
  title?: string;
  summary?: string;
  message?: string;
  reason_code?: string | null;
  setting_path?: string;
  risk_tier?: "T0" | "T1" | "T2" | "T3" | string;
  can_approve?: boolean;
  approval_channel?: "web" | string | null;
  confirm_phrase?: string | null;
  diff_fields?: ToolProposalDiffField[];
  file_path?: string | null;
  file_diff?: ToolProposalFileDiff | null;
  ui_navigate?: string | null;
  secret_field?: "llm_api_key" | "asr_credentials" | "github_pat" | string | null;
  invocation_id?: number | null;
  items?: Array<{ label: string; value: string }>;
  details?: Array<{ label: string; value: string }>;
  link_to?: string;
  link_label?: string;
  audit_id?: number | null;
  resource_ref?: string;
  before_summary?: string;
  after_summary?: string;
  undone?: boolean;
  undo_supported?: boolean;
  client_effects?: ClientEffect[] | null;
  secret_target?: "llm_provider" | "asr_provider" | "github_pat" | "gitcode_pat" | string;
  preset?: string;
  base_url?: string;
  model?: string;
  is_owner?: boolean;
  connected?: boolean;
  source?: string;
  github_login?: string | null;
  token_hint?: string;
  oauth_available?: boolean;
  can_use_oauth?: boolean;
  oauth_start_url?: string;
  repos?: GithubRepoItem[];
  error?: string | null;
  upload_target?: "knowledge_document" | "ephemeral_project_upload" | "interview_notes" | string;
  accept?: string;
  topic?: string;
}

export type PolicyDecisionCardPayload = ConfigCardPayload;

export interface ToolProposalBlock {
  type?: "tool_proposal";
  invocation_id: number;
  session_id?: number | null;
  message_id?: number | null;
  tool_name: string;
  side_effect_level: "PROPOSAL_WRITE" | string;
  idempotency_key: string;
  status: "PENDING_APPROVAL" | "APPROVED" | "EXECUTED" | "REJECTED" | "FAILED";
  title: string;
  summary: string;
  preview_fields?: ToolProposalPreviewField[];
  diff_fields?: ToolProposalDiffField[];
  file_path?: string | null;
  file_diff?: ToolProposalFileDiff | null;
  risk_tier?: "T1" | "T2" | "T3" | string;
  required_role?: "owner" | string | null;
  confirm_phrase?: string | null;
  audit_id?: number | null;
  undone?: boolean;
  undo_supported?: boolean;
  client_effects?: ClientEffect[];
  arguments?: Record<string, unknown>;
  result?: Record<string, unknown> | null;
  reject_reason?: string | null;
  revision: number;
}

export type MessageFeedbackNegativeReason =
  | "inaccurate"
  | "off_topic"
  | "too_slow"
  | "bad_format"
  | "context_lost"
  | "ux_friction";

export type MessageFeedbackPositiveReason =
  | "clear_explanation"
  | "accurate_review"
  | "great_visual"
  | "practical_script";

export type MessageFeedbackReason =
  | MessageFeedbackNegativeReason
  | MessageFeedbackPositiveReason;

export type ExamReviewMode = "direct" | "socratic" | "interviewer";

export interface ActiveExamFocus {
  examId: number;
  examTitle?: string;
  orderNo?: number | null;
  questionTitle?: string | null;
  verdict?: string | null;
  rubricCriterion?: string | null;
}

export interface MessageFeedbackData {
  rating: "up" | "down";
  reason_tag?: MessageFeedbackReason | null;
  note?: string | null;
  updated_at?: string | null;
}

export type MemoryTier = "core" | "long_term" | "short_term";

export interface MemoryEvent {
  memory_id: number;
  action: "created" | "updated" | "merged" | "promoted" | "forgotten" | string;
  mtype: string;
  tier: MemoryTier | string;
  slot_key?: string | null;
  content: string;
  expires_at?: string | null;
  mention_count?: number;
  superseded_id?: number | null;
  superseded_preview?: string | null;
  promoted_from?: string | null;
  reason?: string;
}

export interface ChatAttachmentMeta {
  name: string;
  kind?: "image" | "document" | string;
  mode?: "vision" | "ocr_fallback" | "doc_rich" | "text" | string;
  size_bytes?: number;
  dimensions?: string | null;
  chars?: number;
  error?: string | null;
}

export interface ImportStagingItem {
  item_id: number;
  order_no: number;
  title: string;
  suggested_skill_key?: string | null;
  is_duplicate_of?: number | null;
  teach_status: "pending" | "teaching" | "covered" | string;
  selected_to_save: boolean;
  db_status?: string;
  saved_question_id?: number | null;
  saved_short_code?: string | null;
}

export interface ImportStagingCommittedSummary {
  committed_count: number;
  merged_count: number;
  skipped_count: number;
  question_ids: number[];
  committed_at: string;
  background_enriching?: boolean;
}

export interface ImportStagingState {
  import_id: number;
  short_code?: string;
  source_label: string;
  parse_mode: "vision" | "ocr_fallback" | "doc_rich" | "text" | string;
  attachments?: ChatAttachmentMeta[];
  active_index: number;
  show_commit_card?: boolean;
  committed_at?: string | null;
  committed_summary?: ImportStagingCommittedSummary | null;
  source_review?: { flagged?: boolean; matches?: unknown[]; truncated?: boolean } | null;
  interview_notes?: string[];
  items: ImportStagingItem[];
}

export interface GrillStageItem {
  id: string;
  label_zh: string;
  label_en: string;
  hint_zh?: string;
  hint_en?: string;
}

export interface GrillSessionState {
  active: boolean;
  target: "project" | "interview_exp" | "design" | "answer" | string;
  intensity?: "deep" | "devil" | string;
  rubric_pack_id?: string;
  rubric_pack_label_zh?: string;
  rubric_pack_label_en?: string;
  stages?: GrillStageItem[];
  current_stage_index?: number;
  round_in_stage?: number;
  total_rounds?: number;
  stall_count?: number;
  stalled_this_turn?: boolean;
  project_id?: number | null;
  project_name?: string | null;
  import_id?: number | null;
  questions_progress?: {
    passed: number;
    total: number;
    current_index: number;
    source_label?: string;
    notes_count?: number;
  } | null;
}

export interface ProjectImportItem {
  id: number;
  name: string;
  provider?: string;
  platform_label?: string;
  stack?: string[];
  summary?: string;
  repo_url?: string;
  file_tree_count?: number;
  can_deep_scan?: boolean;
}

export interface ProjectImportPayload {
  imported: boolean;
  fetch_status?: string;
  source_platform?: string;
  platform_label?: string;
  source_url?: string;
  fetch_warning?: string;
  platform_guidance?: string;
  fallback_actions?: string[];
  projects?: ProjectImportItem[];
  memories_count?: number;
  deep_scan_run_id?: number | null;
  consent_required?: boolean;
}

export interface Message {
  voice_generation?: "agenda" | "llm" | "degraded_no_llm";
  workflow?: WorkflowMessageScope;
  feedback?: MessageFeedbackData | null;
  created_at?: string;
  id: number;
  role: "user" | "assistant";
  agent_role?: Role | null;
  request_id: string;
  content: string;
  status: "completed" | "failed" | "interrupted" | "generating";
  attempt: number;
  error?: string | null;
  error_detail?: StructuredError | null;
  sources?: ChatSource[];
  action?: string;
  blocks?: TeachingBlock[];
  tool_proposals?: ToolProposalBlock[];
  memory_events?: MemoryEvent[];
  attachments?: ChatAttachmentMeta[];
  library_inventory?: LibraryInventory;
  model?: string | null;
  model_id?: string | null;
  active_skill?: string | null;
  active_skills?: string[] | null;
  pressure_control?: PressureControlPayload | null;
  project_import?: ProjectImportPayload | null;
  config_cards?: ConfigCardPayload[] | null;
  policy_cards?: PolicyDecisionCardPayload[] | null;
  client_effects?: ClientEffect[] | null;
  secret_redacted?: { detected_kinds?: string[]; suggested_card_kind?: string | null } | null;
  context_attachments?: ContextAttachment[] | null;
  nl_bound_project?: { id: number; name: string } | null;
  exam_review?: Record<string, unknown> | null;
  agent_question_id?: number | null;
  question_id?: number | null;
  process_timeline?: ProcessTimelineItem[] | null;
  process_meta?: ProcessMeta | null;
  thinking_mode?: string | null;
  trace?: MessageTrace | null;
}

export interface AuthorizedFolderMeta {
  folder_name: string;
  file_count: number;
  skipped_count?: number;
  total_bytes?: number;
  sample_paths?: string[];
  authorized_at?: string;
}

export interface AuthorizedFolderPayload {
  folder_name: string;
  files: Array<{ path: string; content: string }>;
}

export interface Session {
  id: number;
  title: string;
  status: "active" | "ended";
  active_mode?: SessionActiveMode;
  grill_state?: GrillSessionState | null;
  conditional_workflow?: (MockConditionalState | ProjectSubagentState) | null;
  context: {
    archived_message_count?: number;
    interview_workflow?: WorkflowRun;
    project_subagent_state?: ProjectSubagentState;
    interview_import?: ImportStagingState;
    grill_state?: GrillSessionState | null;
    project_id?: number;
    topic?: string;
    active_exam_id?: number | null;
    active_question_order?: number | null;
    active_model_id?: string | null;
    pinned_contexts?: ContextAttachment[];
    authorized_folder?: AuthorizedFolderMeta | null;
    coach_feedback?: "on" | "off";
    study_mastery?: StudyMasteryState | null;
    llm_runtime?: { thinking_mode?: ThinkingMode | "auto" | string } | null;
  };
  messages: Message[];
  exam_reports?: number[];
}

export const changeEvent = "study-history-changed";

export function positiveId(value?: string | null): number | undefined {
  if (!value || !/^[1-9][0-9]*$/.test(value)) return undefined;
  const id = Number(value);
  return Number.isSafeInteger(id) ? id : undefined;
}

export function chatUrl(sessionId?: number, report?: number, prompt?: string) {
  const query = new URLSearchParams();
  if (report) query.set("report", String(report));
  if (prompt) query.set("prompt", prompt);
  const qs = query.toString();
  return "/chat" + (sessionId ? "/" + sessionId : "") + (qs ? "?" + qs : "");
}

export function examConfigUrl(sessionId?: number, topic?: string) {
  const query = new URLSearchParams();
  if (sessionId) query.set("session", String(sessionId));
  if (topic) query.set("topic", topic);
  return "/exam" + (query.size ? "?" + query : "");
}

const intentMatchers: readonly [Intent, RegExp, Role][] = sharedIntentSpec.intent_rules.map(
  (rule) => [rule.panel_intent as Intent, new RegExp(rule.pattern, "i"), rule.role as Role],
);

const roleMatchers: readonly [Role, RegExp][] = sharedIntentSpec.role_rules.map((rule) => [
  rule.role as Role,
  new RegExp(rule.pattern, "i"),
]);

export type ParsedPrompt =
  | { kind: "select"; role: Role; intent: Intent | null }
  | { kind: "message"; role: Role; intent: Intent | null; content: string };

export function parsePrompt(raw: string, selected: Role | null): ParsedPrompt {
  const command = /^\/([a-z]+)(?:\s+|$)/i.exec(raw.trim());
  const manual = roles.find((role) => role.id === command?.[1].toLowerCase())?.id;
  const content = (manual ? raw.trim().slice(command?.[0].length) : raw).trim();
  if (!content && manual) {
    return { kind: "select", role: manual, intent: manual === "exam" ? "exam" : null };
  }
  const match = intentMatchers.find(([, pattern]) => pattern.test(content));
  const role =
    manual ??
    selected ??
    match?.[2] ??
    roleMatchers.find(([, pattern]) => pattern.test(content))?.[0] ??
    "coach";
  return { kind: "message", content, role, intent: match?.[0] ?? null };
}

export function requestedWorkflow(raw: string): Workflow | undefined {
  return workflows.find(
    (workflow) =>
      raw.trim() === workflow.name ||
      new RegExp(
        "^(?:请|帮我)?(?:开始|启动|继续做|运行)\\s*" + workflow.name + "[。！!\\s]*$",
      ).test(raw.trim()),
  )?.id;
}

export function workflowCommand(
  raw: string,
): Exclude<WorkflowOperation, { operation: "start" }> | undefined {
  const text = raw.trim().replace(/[。！？!?.]+$/, "");
  if (/^pause(?: interview)?$/i.test(text)) return { operation: "pause" };
  if (/^(?:resume|continue)(?: interview)?$/i.test(text)) return { operation: "resume" };
  if (/^skip(?: (?:this |current )?(?:step|stage|question))?$/i.test(text))
    return { operation: "skip" };
  if (/^(?:next(?: (?:step|stage|question))?|advance|done)$/i.test(text))
    return { operation: "advance" };
  if (/^(?:暂停|先暂停)(?:技能|流程|训练|一下)?$/.test(text)) return { operation: "pause" };
  if (/^(?:继续|恢复)(?:技能|流程|训练)?$/.test(text)) return { operation: "resume" };
  if (/^跳过(?:这|本|当前)?(?:一步|一题|步骤|题)?$/.test(text)) return { operation: "skip" };
  if (/^(?:这步完成|下一步|完成本步)$/.test(text)) return { operation: "advance" };
  const change = /^(?:把|将)(.{1,60}?)(?:换成|改为|改成)(.{1,120})$/.exec(text);
  if (change) return { operation: "change", label: change[2] };
}

export function questionSearch(content: string) {
  const topic =
    /(?:从|在)?题库(?:里|中)?\s*(?:帮我)?(?:找|挑|抽|筛选?|查)(?:\s*\d+\s*道)?\s*(.+?)(?:的?(?:几道)?题[。！!？?]?)?$/.exec(
      content,
    )?.[1];
  return topic?.trim() ?? "";
}

export function errorText(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export function examTopic(request?: string) {
  if (!request) return undefined;
  const title =
    /(?:关于|围绕|针对|聚焦|主题[：:])\s*[「“"]?([^」”"，。？！\n]{1,60}?)(?=的?(?:模拟)?(?:考试|试卷|专项)|[」”"，。？！\n]|$)/
      .exec(request)?.[1]
      .trim();
  return title || undefined;
}

export function materialText(request?: string) {
  if (!request) return undefined;
  const separator = /[：:\n]/.exec(request);
  return separator ? request.slice(separator.index + 1).trim() || undefined : undefined;
}

/**
 * Strip internal UNTRUSTED_SOURCE_V1 / provenance JSON envelopes before displaying
 * source excerpts in chat citation drawers or inline reference cards.
 */
export function formatSourcePreviewText(raw: string | null | undefined): string {
  if (typeof raw !== "string") return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";

  const tryExtractFromObject = (obj: unknown): string | null => {
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) return null;
    const rec = obj as Record<string, unknown>;
    const candidateKeys = [
      "content",
      "summary",
      "text",
      "excerpt",
      "body",
      "stem",
      "description",
      "answer",
      "user_statement",
    ];
    const parts: string[] = [];
    for (const key of candidateKeys) {
      const val = rec[key];
      if (typeof val === "string" && val.trim()) {
        parts.push(val.trim());
      }
    }
    if (parts.length > 0) return parts.join("\n\n");
    if (rec.data && typeof rec.data === "object") {
      const nested = tryExtractFromObject(rec.data);
      if (nested) return nested;
    }
    if (Array.isArray(rec.items)) {
      const itemTexts = rec.items
        .map((it) => (typeof it === "string" ? it.trim() : tryExtractFromObject(it) || ""))
        .filter(Boolean);
      if (itemTexts.length > 0) return itemTexts.join("\n");
    }
    return null;
  };

  if (trimmed.startsWith("{") && trimmed.endsWith("}")) {
    try {
      const parsed = JSON.parse(trimmed);
      const extracted = tryExtractFromObject(parsed);
      if (extracted) return extracted;
    } catch {
      // Fall through to regex extraction for truncated JSON strings.
    }
  }

  // Handle truncated or envelope-wrapped JSON strings containing `"provenance":`
  if (trimmed.startsWith("{") && /"provenance"\s*:/.test(trimmed)) {
    const contentMatch = /"(?:content|summary|text|excerpt)"\s*:\s*"((?:\\.|[^"\\])+)"/.exec(trimmed);
    if (contentMatch) {
      try {
        return JSON.parse(`"${contentMatch[1]}"`) as string;
      } catch {
        return contentMatch[1].replace(/\\n/g, "\n").replace(/\\"/g, '"');
      }
    }
    const bareMatch = /^\{\s*"((?:\\.|[^"\\])+)"\s*,\s*"provenance"\s*:/.exec(trimmed);
    if (bareMatch) {
      try {
        return JSON.parse(`"${bareMatch[1]}"`) as string;
      } catch {
        return bareMatch[1].replace(/\\n/g, "\n").replace(/\\"/g, '"');
      }
    }
  }

  return trimmed;
}

export interface ParsedCitationTag {
  label: string;
  value: string;
}

export interface ParsedCitationSource {
  kind: string;
  categoryLabel: string;
  title: string;
  body: string;
  provenanceLabel?: string;
  metaTags: ParsedCitationTag[];
}

const INTERNAL_CITATION_KEYS = new Set([
  "_debug",
  "relevance_score",
  "ce_prob",
  "ce_score",
  "dense_score",
  "dense_sim",
  "bm25_score",
  "rrf_rank",
  "score",
  "memory_id",
  "project_id",
  "source_kind",
  "source_revision",
  "question_id",
  "id",
  "revision",
  "tier",
  "provenance",
  "confirmed_at",
  "updated_at",
  "created_at",
  "source",
  "source_ref",
  "type",
  "mtype",
  "slot_key",
  "status",
]);

const MEMORY_TYPE_ZH: Record<string, string> = {
  Identity: "个人画像",
  StandingRule: "长期规则",
  CareerGoal: "求职目标",
  Preference: "个人偏好",
  LearningPreference: "学习偏好",
  ProjectDecision: "项目决策",
  ProjectUnderstanding: "项目认知",
  ProjectIssue: "项目风险",
  KnowledgeGapSignal: "薄弱信号",
  LearningObservation: "能力观察",
  WorkingFocus: "近期聚焦",
  EpisodicNote: "阶段记录",
  Feedback: "教练反馈",
};

export function memoryTypeLabel(type: string, english: boolean): string {
  if (!Object.prototype.hasOwnProperty.call(MEMORY_TYPE_ZH, type)) return "";
  return english ? type.replace(/[A-Z]/g, (letter, index) => index ? " " + letter.toLowerCase() : letter) : MEMORY_TYPE_ZH[type];
}

// Slice the original Markdown at parser offsets so fences, indentation, escapes
// and line endings survive intact. Keep link targets, references and code literal.
function replyParts(text: string): string[] {
  if (!/[`~\t]| {4}/.test(text) && !text.includes("[")) return [text];
  const tree = fromMarkdown(text);
  const parts: string[] = [];
  let cursor = 0;
  function visit(node: typeof tree | (typeof tree.children)[number]) {
    if (node.type === "code" || node.type === "inlineCode" || node.type === "link" || node.type === "image"
      || node.type === "definition" || node.type === "linkReference" || node.type === "imageReference") {
      const start = node.position?.start.offset;
      const end = node.position?.end.offset;
      if (start !== undefined && end !== undefined) {
        parts.push(text.slice(cursor, start), text.slice(start, end));
        cursor = end;
      }
    } else if ("children" in node) {
      node.children.forEach(visit);
    }
  }
  visit(tree);
  parts.push(text.slice(cursor));
  return parts;
}

function isLiteralSourceValue(text: string, start: number, end: number): boolean {
  // A definition can span several Markdown nodes. Read the original sentence,
  // including intervening field names, before interpreting an aside as a source.
  const sentence = text.slice(Math.max(0, start - 512), start).split(/[。！？；\n|]|\.\s+/).pop() || "";
  if (/枚举|字段|字符串|字面量|变量|参数|标识符|取值|常量|元组|传参|实参|\b(?:enum|field|literal|string|identifier|parameter|constant|value|tuple|argument)s?\b/i.test(sentence)) {
    return true;
  }
  // A literal can also be qualified by the instruction after the code span.
  const following = text.slice(end, end + 512).split(/[。！？\n|]|\.\s+/, 1)[0];
  if (/(?:合法|允许|可选)(?:的)?来源|\b(?:allowed|valid|accepted) source\b/i.test(sentence)
    || /原样|照抄|传入|\b(?:verbatim|unchanged|as[- ]is)\b/i.test(sentence + " " + following)) {
    return true;
  }
  return false;
}

// Accept a source label in a prose aside, never a call or part of a file name.
function memorySourceAside(before: string, after: string): boolean {
  const match = /(?:已确认的?记忆|(?:个人|用户|本人)?自述记忆|\b(?:confirmed|self-reported) memory)\**(?:[ \t]*（|[ \t]+\()[ \t*]*$/i.exec(before);
  if (!match || !/^[* \t]*[，,；;）)]/.test(after)) return false;
  const context = before.slice(0, match.index).split(/[。！？\n]|\.\s+/).pop() || "";
  const fileContext = /文件|文档|目录|路径|链接|附件|\b(?:file(?:name)?s?|path|directory|folder|link|attachment|document)\b/i;
  if (/[./\\\[]\S*$/.test(context) || fileContext.test(context) || /\bopen\b/i.test(context)) return false;
  const close = after.search(/[）)]/);
  if (close < 0) return false;
  const suffix = after.slice(close + 1);
  // Only a noun describing the name itself protects it. An instruction to
  // read another file later in the sentence is still ordinary attribution.
  const quoted = /[“‘「『《"'][^“”‘’「」『』《》"']*$/.test(context);
  const tail = suffix.split(/[。！？\n]|\.\s+/, 1)[0];
  const quoteEnd = quoted ? tail.search(/[”’」』》"']/) : -1;
  const description = tail.slice(quoteEnd + 1).replace(/^[ \t*，,]*/, "");
  const noun = description.search(fileContext);
  if (noun >= 0) {
    const relation = description.slice(0, noun).trim();
    if (quoteEnd >= 0 && (!relation || /^(?:[的是为这那该]|作为|用作)\p{Script=Han}{0,4}$/u.test(relation))) return false;
    if (quoteEnd < 0 && (/^[\p{Script=Han}\w -]{0,64}(?:[是为]|作为|用作|[这那][个份])(?:另?一?[个份])?[新旧]?$/u.test(relation)
      || /(?:名为|名叫|\bnamed)[ \t*]*$/i.test(context))) return false;
    if (/^is(?: an?| the)?$/i.test(relation)) return false;
  }
  // Chinese prose can continue directly after the closing parenthesis.
  // Keep adjacent path components literal just like filename extensions.
  if (/^\p{Script=Han}/u.test(suffix)) {
    if (/^[^\s，。！？、；：,;:!?]*[/\\]/.test(suffix)) return false;
  } else if (!/^(?:$|[\s，。！？、；：,;:!?）)*」』》”’"']|\.(?:\s|$))/.test(suffix)) return false;
  return !/^[^，。！？、；：,;:!?\n]*\.\w/.test(suffix);
}

function planReceiptIds(cards: Message["config_cards"]): Set<string> {
  const ids = new Set<string>();
  for (const card of cards ?? []) {
    if ((card.card_kind ?? card.kind) !== "receipt") continue;
    if (card.resource_ref != null) {
      if (typeof card.resource_ref !== "string") continue;
      const id = /^plan_task:([1-9]\d*)$/.exec(card.resource_ref)?.[1];
      if (id) ids.add(id);
      continue;
    }
    // Older receipts only have snapshots. A clipped JSON string is not proof.
    const before = typeof card.before_summary === "string" ? tryParseJsonObject(card.before_summary) : null;
    const after = typeof card.after_summary === "string" ? tryParseJsonObject(card.after_summary) : null;
    const id = before?.task_id ?? (after && "due_date" in after && "est_minutes" in after ? after.id : null);
    if (typeof id === "number" && Number.isSafeInteger(id) && id > 0) ids.add(String(id));
  }
  return ids;
}

// Match in one pass so earlier substitutions never shift source offsets.
const REPLY_LABELS = new RegExp([
  /([（(][ \t]*)(计划任务|学习任务|plan task|learning task|记忆|memory)[ \t]+#?([1-9]\d*)(?=[ \t]*(?:[）)]|[：:](?![ \t]*\d)|$))/.source,
  /(已确认的?记忆)[ \t]+memory:(\d+)([ \t]*[（(]类型[ \t:：]+)([A-Za-z]+)\b/.source,
  /\b[a-z]{2,32}\b/.source,
].join("|"), "gi");

// Translate diagnostic labels in assistant prose. Only resolve citations backed by this turn.
export function presentReply(
  text: string, sources: ChatSource[] | undefined, english: boolean,
  message?: Pick<Message, "config_cards" | "status">,
): string {
  if (!sources?.length && !/烈度|_|[A-Z]{6}|任务/.test(text) && !/task/i.test(text)) return text;
  const tasks = planReceiptIds(message?.config_cards);
  const memories = new Map<string, string>();
  const projects = new Set<string>();
  const exams = new Set<string>();
  for (const source of sources ?? []) {
    const id = String(source.id);
    if (!/^[1-9]\d*$/.test(id)) continue;
    if (source.kind === "project_profile") projects.add(id);
    if (source.kind === "exam_report") exams.add(id);
    if (source.kind !== "user_memory") continue;
    const raw = tryParseJsonObject(source.text || "");
    memories.set(id, String(raw?.type || raw?.mtype || ""));
  }
  const citedTypes = new Set(memories.values());
  const citedCategory = (token: string, before: string, after: string) => {
    if (!citedTypes.has(token)) return "";
    const prefix = before.slice(-64);
    // The assistant may use the cited category as a source heading. A file,
    // qualified identifier or call after the same prefix is still literal.
    const sourceHeading = /(?:^|[\s，。；：|>*-])(?:依据来源|证据来源|记忆来源|资料来源|参考来源|来源|依据|(?:memory )?source|evidence)[ \t*]*[:：·][ \t*]*$/i.test(prefix)
      && /^\**[ \t]*(?:$|[\n\r，。；、,;|）)]|\.(?:\s|$)|（已确认）|[（(][ \t]*(?:类型|type)[ \t]*[:：](?![=:]))/i.test(after);
    const selfReport = /(?:^|[\s，。；：|>*-])(?:来源[是为]?|依据|来自|源自|根据)[ \t:：]*(?:本人|用户|你|我)的?[ \t*]*$/.test(prefix)
      && /^[* \t]*(?:个人|用户|本人)?自述(?:记录|条目)?(?=$|[\s（(，。；、,;|）)]|\.(?:\s|$))/.test(after);
    const memoryAside = memorySourceAside(prefix, after.slice(0, 512));
    const isLabel = sourceHeading || selfReport || memoryAside
      || (/\bself-reported[ \t*]+$/i.test(prefix) && /^[* \t]*(?:entry|record)(?=$|[\s,;:)]|\.(?:\s|$))/i.test(after))
      || /(?:记忆(?:类型|分类|类别)|\bmemory (?:category|type))[\s:：*·-]*$/i.test(prefix)
      || /(?:已确认的?记忆|\bconfirmed memory)[ \t]*(?:[·:：-]|[（(]类型)[ \t*]*$/i.test(prefix)
      || /^[* \t]*(?:记忆|类记忆|\bmemor(?:y|ies)\b)/i.test(after)
      || (/[一二两三四五六七八九十\d]+条[ \t*]*$/.test(prefix) && /^[* \t]*(?:属于|来自|源自)/.test(after));
    return isLabel ? memoryTypeLabel(token, english) : "";
  };
  const provenance = (token: string) => english ? token.replace(/_/g, " ") : PROVENANCE_ZH[token];
  const tags = new Set((sources ?? []).map((s) => s.provenance));
  const hasScopeGap = sources?.some((s) => s.kind === "scope_gap");
  const diagnostic = (code: string) => {
    if (code === "SOURCE_DISCLOSURE_NOT_AUTHORIZED") return english ? "source access not authorized" : "源码读取未授权";
    if (code === "SOURCE_ANALYSIS_LOCAL_ONLY") return english ? "self-hosted only" : "仅限本机自托管";
    if (code === "LOCAL_REPOSITORY_CONSENT_REQUIRED") return english ? "repository permission needed on your device" : "请在本机授权访问此仓库";
    if (code === "LOCAL_ACTION_REQUIRED") return english ? "action required on your device" : "请在本机操作";
    if (code === "LOCAL_POLICY_DENIED") return english ? "blocked by local policy" : "本机策略不允许此操作";
    if (code === "DEVICE_OFFLINE") return english ? "device offline" : "设备离线";
    if (code === "PENDING_APPROVAL") return english ? "awaiting approval" : "待确认";
    if (code === "PRACTICE") return english ? "practice" : "练习";
    if (code === "UNDERSTAND") return english ? "study" : "理解";
    if (code === "RETEST") return english ? "retest" : "复测";
    if (code === "DEVICE_REQUIRED") return english ? "pair a device first" : "请先配对设备";
    return code;
  };
  // Preserve code examples. A label or result cell can also contain a Markdown code span.
  const approvalPrefix = /(?:状态|类型|目前|当前|\bstatus)(?:[ \t]*(?:[：:＝=]|是|为|is))?[ \t]*\*{0,2}[ \t]*$/i;
  const accessPrefix = /(?:错误码|错误代码|返回码|访问状态|错误|返回|拒绝|结果|\berror(?: code)?|\baccess status|\breturned|[|｜\t])(?:[ \t]*(?:[：:＝=]|是|为|is))?[ \t]*\*{0,2}[ \t]*$/i;
  const accessCode = /^(?:SOURCE_DISCLOSURE_NOT_AUTHORIZED|SOURCE_ANALYSIS_LOCAL_ONLY|DEVICE_OFFLINE|DEVICE_REQUIRED|LOCAL_REPOSITORY_CONSENT_REQUIRED|LOCAL_ACTION_REQUIRED|LOCAL_POLICY_DENIED)$/;
  const aliases: number[] = [];
  let offset = 0;
  const rendered = replyParts(text).map((part, index, parts) => {
    const start = offset;
    offset += part.length;
    if (index % 2) {
      // The model sometimes formats a cited source type alone as inline code.
      if (!/^`[A-Za-z_]+`$/.test(part)) return part;
      const token = part.slice(1, -1);
      const category = citedCategory(token, parts[index - 1], text.slice(offset));
      if (category) return isLiteralSourceValue(text, start, offset) ? part : category;
      if (accessCode.test(token) && (accessPrefix.test(parts[index - 1].slice(-64)) ||
        /^\*{0,2}[ \t]*(?:[|｜\t]|[：:][ \t]*(?:本机|设备|未授权|无权))/.test(parts[index + 1]))) {
        return diagnostic(token);
      }
      if (token === "PENDING_APPROVAL" && approvalPrefix.test(parts[index - 1])) {
        return diagnostic(token);
      }
      if (/[（(]$/.test(parts[index - 1]) && /^[）)]/.test(parts[index + 1])) {
        const label = diagnostic(token);
        if (label !== token) return label;
      }
      // Device reads may be cited in prose without a matching source card.
      if (token.includes("_") && Object.prototype.hasOwnProperty.call(PROVENANCE_ZH, token)) {
        const before = parts[index - 1].slice(-48);
        const after = parts[index + 1] || "";
        if (isLiteralSourceValue(text, start, offset)) return part;
        // A repeated label may precede a version or a separate Markdown link.
        // Defer punctuation edits so the source offsets still refer to the original.
        const aside = /[（(][ \t]*$/.exec(before);
        if (tags.has(token) && aside && /^[ \t]*[，,）)]/.test(after)) {
          const name = before.slice(0, aside.index).replace(/\*{0,2}[ \t]*$/, "").toLowerCase();
          const englishName = token.replace(/_/g, " ");
          const named = name.endsWith(englishName) && !/\w/.test(name[name.length - englishName.length - 1] || "");
          if (named || name.endsWith(PROVENANCE_ZH[token])) {
            aliases.push(index);
            return "";
          }
        }
        // A tag followed only by a path could be an argument pair. Require a
        // verified fact in prose for that shorthand, keeping tuples as written.
        const seeFile = /(?:（|(?:^|\s)\()[ \t]*$/.test(before)
          && /^[ \t]*[，,][ \t]*(?:(?:见|参见|详见)(?:该|本)?(?:文件|源码|第\s*\d+\s*行)|see (?:file|line|source)\b)/i.test(after);
        const fact = /(?:代码事实|仓库观察|代码证据|已核实|已核对|已验证)[\u3400-\u9fff]{0,12}（[ \t]*$/.test(before);
        const fileAside = fact && /^[ \t]*，[ \t]*`?[\w./-]+\.\w+(?::L?|#L)\d+\b/.test(text.slice(offset, offset + 256));
        const citation = (hasScopeGap || tags.has(token)) && (seeFile || fileAside);
        const label = /(?:来源|归因|依据|标注为|我按|\bprovenance|\bsource|\bevidence)[ \t:：（(]*$/i.test(before)
          || (tags.has(token) && /(?:^|[，,。:：|\n])[ \t]*(?:来源(?:类型|类别)[是为]?|source type(?: is)?)[ \t:：（(]*$/i.test(before));
        const cell = tags.has(token) && /(?:^|[|\n])[ \t]*$/.test(before) && /^[ \t]*(?:[|\n]|$)/.test(after);
        if (citation || label || cell) return provenance(token);
      }
      return part;
    }
    // Match against the original prose before changing its length. A field name
    // or literal instruction can be on the other side of a Markdown code span.
    const display = part
      .replace(REPLY_LABELS,
        (match, open, name, ref, title, id, separator, type, index) => {
          const end = index + match.length;
          if (open) {
            if (isLiteralSourceValue(text, start + index, start + end)) return match;
            if (/^(?:记忆|memory)$/i.test(name)) {
              if (!memories.has(ref)) return match;
              return open + (memoryTypeLabel(memories.get(ref) || "", english) || name);
            }
            // Receipts arrive after streamed text. A completed reply must match this turn.
            return tasks.has(ref) || message?.status === "generating" ? open + name : match;
          }
          if (title && memories.get(id) !== type) return match;
          if (!title && !citedTypes.has(match)) return match;
          const label = title ? memoryTypeLabel(type, english) : citedCategory(match, part.slice(0, index), text.slice(start + end));
          if (!label || isLiteralSourceValue(text, start + index, start + end)) return match;
          return title ? title + separator + label : label;
        })
      .replace(/\b[A-Z_]{8,}\b/g, (code) => accessCode.test(code) ? diagnostic(code) : code)
      .replace(/(待确认|待审批|等待批准)[（(]PENDING_APPROVAL[）)]/g, "$1")
      .replace(/(练习(?:任务)?)[（(]PRACTICE[）)]/g, "$1")
      .replace(/\bPENDING_APPROVAL\b/g, (code, offset, value) =>
        approvalPrefix.test(value.slice(Math.max(0, offset - 64), offset)) ? diagnostic(code) : code)
      .replace(/((?:状态|类型)[：:＝=] *\*{0,2} *)(PRACTICE|RETEST|UNDERSTAND)\b/g,
        (_, label, code) => label + diagnostic(code))
      .replace(/(烈度[：:＝=]\s*)devil\b/g, "$1高压追问")
      .replace(/(烈度[：:＝=]\s*)deep\b/g, "$1逐层深挖")
      .replace(/([（(])([A-Z_]+)([）)])/g, (_, open, code, close) => open + diagnostic(code) + close);
    if (!sources?.length) return display;
    return display
      .replace(
        /(语音模拟面试|语音面试|语音面|考试|试卷|报告|\bexam|\bmock interview)[ \t]*#(\d+)\b([ \t]*)/gi,
        (match, name: string, id: string, gap: string) =>
          exams.has(id) ? name + (/^[a-z]/i.test(name) ? gap : "") : match,
      )
      .replace(
        /(?:项目资料[ \t]+)?\bproject_(?:profile|id)[ \t]*(?:[#=:：][ \t]*)?(\d+)\b/gi,
        (match, id) => projects.has(id) ? (english ? "Project profile" : "项目资料") : match,
      )
      .replace(
        /(?:记忆(?:条目|记录)|\buser_memory|(?:记忆|\bmemory)[ \t]*#)[ \t]*#?(\d+(?:[ \t]*\/[ \t]*#?\d+)*)\b(?:[，,]\s*(?:类型|type)\s*([a-zA-Z_]+)|\s*\(([a-zA-Z_]+)\))?/gi,
        (match, refs: string, typed, bracketed) => {
          const ids = refs.split(/[ \t]*\/[ \t]*#?/);
          const types = new Set(ids.map((id) => memories.get(id)));
          if (types.has(undefined) || ((typed || bracketed) && !types.has(typed || bracketed))) return match;
          const display = [...types].map((type) => memoryTypeLabel(type || "", english)).filter(Boolean);
          const label = english ? "Memory" : "记忆";
          return display.length ? label + (english ? ` (${display.join(", ")})` : `（${display.join("、")}）`) : label;
        },
      )
      .replace(/( ?)\b(user_statement|repository_observation|learning_record|code_ast|scope_limitation)\b/g,
        (_, space, token, offset, line) => {
          const gap = !english && /[\u3400-\u9fff]/.test(line[offset - 1] || "") ? "" : space;
          return gap + provenance(token);
        });
  });
  for (const index of aliases) {
    if (/^[ \t]*[）)]/.test(rendered[index + 1])) {
      rendered[index - 1] = rendered[index - 1].replace(/[（(][ \t]*$/, "").trimEnd();
      rendered[index + 1] = rendered[index + 1].replace(/^[ \t]*[）)]/, "");
    } else {
      rendered[index + 1] = rendered[index + 1].replace(/^[ \t]*[，,][ \t]*/, "");
    }
  }
  return rendered.join("");
}

export function replyProgress(stage: string | null | undefined, english: boolean, fallback: string): string {
  const batch = /^parsing_vision:(\d+(?:\/\d+)?)$/.exec(stage ?? "")?.[1];
  if (batch) return english ? `Extracting questions from images (${batch})…` : `正在识图解析面经（批次 ${batch}）…`;
  switch (stage) {
    case "parsing_attachments": return english ? "Reading uploaded attachments…" : "正在读取附件内容…";
    case "extracting_questions": return english ? "Extracting interview questions…" : "正在识别面试题清单…";
    case "starting":
    case "queued": return english ? "Preparing reply…" : "正在准备回复…";
    case "routing": return english ? "Understanding the question…" : "正在理解问题…";
    case "retrieving":
    case "检索知识库": return english ? "Searching the library…" : "正在检索知识库…";
    case "generating": return english ? "Writing a reply…" : "正在生成回复…";
    default: return fallback;
  }
}

const TOOL_NAMES: Record<string, [string, string]> = {
  query_resources: ["检索资料", "Search resources"],
  get_resource: ["读取资料", "Read resource"],
  search_knowledge: ["检索知识库", "Search library"],
  load_skill: ["加载专项指导", "Load skill"],
  code_search_text: ["搜索代码", "Search code"],
  code_list_tree: ["查看目录", "List files"],
  code_read_skeletons: ["查看代码结构", "Read code structure"],
  code_read_slices: ["读取代码片段", "Read excerpts"],
  run_readonly_command: ["只读检查", "Read-only check"],
  sandbox_run: ["隔离运行", "Sandbox run"],
  run_workflow: ["执行工作流", "Run workflow"],
  propose_resource_change: ["准备变更", "Prepare change"],
  deep_dive_project_source: ["分析项目源码", "Analyze source"],
};

export function toolDisplayName(tool: string, english: boolean): string {
  return TOOL_NAMES[tool]?.[english ? 1 : 0] || (english ? "Tool call" : "工具调用");
}

const PROVENANCE_ZH: Record<string, string> = {
  scope: "检索范围",
  knowledge_document: "知识库文档",
  user_statement: "用户自述",
  repository_observation: "代码仓库观测",
  code_ast: "源码分析",
  scope_limitation: "核验范围",
  learning_record: "练习记录",
  unverified: "待核实",
  system_assessment: "评测实证",
  assessment: "评测结果",
  voice_mock_report: "语音练习报告",
  question_material: "试题材料",
  knowledge_base_rag: "知识库摘录",
  system_generated: "系统沉淀",
};

const CATEGORY_ZH: Record<string, string> = {
  user_memory: "记忆",
  project_memory: "项目记忆",
  project_profile: "项目资料",
  skill_state: "能力域状态",
  question: "题库原题",
  library_question: "题库题目",
  library_interview_set: "面经套题",
  teaching_guide: "精讲要点",
  assessment: "评测记录",
  task: "学习任务",
  goal: "备战目标",
  knowledge_document: "知识库文档",
  knowledge_doc: "知识库文档",
  library_note: "学习笔记",
};

const CATEGORY_EN: Record<string, string> = {
  user_memory: "Memory",
  project_memory: "Project Memory",
  project_profile: "Project profile",
  skill_state: "Skill State",
  question: "Question",
  library_question: "Library Question",
  library_interview_set: "Interview Set",
  teaching_guide: "Guide",
  assessment: "Assessment",
  task: "Task",
  goal: "Goal",
  knowledge_document: "Library document",
  knowledge_doc: "Knowledge Doc",
  library_note: "Study Note",
};

function cleanCitationLabel(rawLabel: string, fallback: string): string {
  const cleaned = (rawLabel || "")
    .replace(/\s*\((?:user_statement|repository_observation|learning_record|unverified|system_assessment|system_generated)\)\s*/gi, "")
    .trim();
  return cleaned || fallback;
}

function tryParseJsonObject(raw: string): Record<string, unknown> | null {
  const trimmed = raw.trim();
  if (!trimmed.startsWith("{")) return null;
  try {
    const parsed = JSON.parse(trimmed);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  } catch {
    return null;
  }
  return null;
}

function formatTagValue(val: unknown): string {
  if (val == null) return "";
  if (typeof val === "string") return val.trim();
  if (typeof val === "number" || typeof val === "boolean") return String(val);
  if (Array.isArray(val)) {
    return val
      .map((item) => (typeof item === "string" || typeof item === "number" ? String(item).trim() : ""))
      .filter(Boolean)
      .slice(0, 3)
      .join(" / ");
  }
  return "";
}

/**
 * Parse any ChatSource (including JSON-serialized backend excerpts) into a clean,
 * human-readable card view model while stripping internal retrieval/debug keys.
 */
export function parseCitationSource(source: ChatSource, english = false): ParsedCitationSource {
  const kind = String(source.kind || "reference").toLowerCase();
  const baseCategory = (english ? CATEGORY_EN[kind] : CATEGORY_ZH[kind]) || (english ? "Reference" : "参考依据");
  const rawText = typeof source.text === "string" ? source.text.trim() : "";

  let categoryLabel = baseCategory;
  let title = cleanCitationLabel(source.label || "", baseCategory);
  let body: string;
  let provenanceLabel: string | undefined;
  const metaTags: ParsedCitationTag[] = [];

  const review = reviewCitation(kind, title, source.text || "", english);
  const parsed = !review && rawText ? tryParseJsonObject(rawText) : null;
  const rawProv = String(source.provenance || (parsed?.provenance as string) || "").trim();
  if (rawProv && Object.prototype.hasOwnProperty.call(PROVENANCE_ZH, rawProv)) {
    provenanceLabel = english ? rawProv.replace(/_/g, " ") : PROVENANCE_ZH[rawProv];
  }

  if (review) return { kind, ...review, provenanceLabel };

  if (parsed) {
    if (kind === "user_memory") {
      const mtype = String(parsed.type || parsed.mtype || "").trim();
      const mappedType = memoryTypeLabel(mtype, english);
      categoryLabel = mappedType
        ? `${baseCategory} · ${mappedType}`
        : baseCategory;
      title = mappedType || baseCategory;
      body = typeof parsed.content === "string" ? parsed.content.trim() : formatSourcePreviewText(rawText);
      return { kind, categoryLabel, title, body, provenanceLabel, metaTags };
    }

    const titleCandidate =
      (typeof parsed.title === "string" && parsed.title.trim()) ||
      (typeof parsed.name === "string" && parsed.name.trim()) ||
      (typeof parsed["题目"] === "string" && String(parsed["题目"]).trim()) ||
      (typeof parsed["文档"] === "string" && String(parsed["文档"]).trim()) ||
      "";
    if (titleCandidate) {
      title = titleCandidate;
    }

    const bodyParts: string[] = [];
    for (const key of ["content", "summary", "text", "excerpt", "body", "stem", "description", "answer", "user_statement", "摘录"]) {
      const val = parsed[key];
      if (typeof val === "string" && val.trim() && val.trim() !== title) {
        bodyParts.push(val.trim());
      }
    }
    if (Array.isArray(parsed.rubric) && parsed.rubric.length > 0) {
      const points = parsed.rubric
        .map((r) => (typeof r === "string" ? r.trim() : ""))
        .filter(Boolean)
        .slice(0, 5);
      if (points.length > 0) {
        bodyParts.push(points.map((pt) => `• ${pt}`).join("\n"));
      }
    }
    body = bodyParts.join("\n\n");

    const usedBodyKeys = new Set([
      "title",
      "name",
      "题目",
      "文档",
      "content",
      "summary",
      "text",
      "excerpt",
      "body",
      "stem",
      "description",
      "answer",
      "user_statement",
      "摘录",
      "rubric",
    ]);
    for (const [k, v] of Object.entries(parsed)) {
      if (INTERNAL_CITATION_KEYS.has(k) || INTERNAL_CITATION_KEYS.has(k.toLowerCase()) || usedBodyKeys.has(k)) {
        continue;
      }
      if (k.startsWith("_")) continue;
      const valStr = formatTagValue(v);
      if (!valStr) continue;
      metaTags.push({ label: k, value: valStr.length > 60 ? valStr.slice(0, 59) + "…" : valStr });
      if (metaTags.length >= 4) break;
    }

    return { kind, categoryLabel, title, body, provenanceLabel, metaTags };
  }

  // Non-JSON or truncated JSON envelope: never dump raw braces to the user.
  const preview = formatSourcePreviewText(rawText);
  if (preview.startsWith("{") && /"\w+"\s*:/.test(preview)) {
    const kvMatches = Array.from(preview.matchAll(/"([^"]{1,30})"\s*:\s*"((?:\\.|[^"\\]){1,140})"/g));
    const extractedParts: string[] = [];
    for (const match of kvMatches) {
      const k = match[1];
      if (INTERNAL_CITATION_KEYS.has(k) || INTERNAL_CITATION_KEYS.has(k.toLowerCase()) || k.startsWith("_")) {
        continue;
      }
      extractedParts.push(match[2].replace(/\\n/g, "\n").replace(/\\"/g, '"'));
    }
    body = extractedParts.join("\n").trim();
  } else {
    body = preview;
  }

  return { kind, categoryLabel, title, body, provenanceLabel, metaTags };
}
