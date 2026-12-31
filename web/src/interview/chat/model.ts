import type {
  MessagePart,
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

interface PromptAssemblyLayer0Block {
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

interface PromptAssemblyToolPull {
  tool?: string;
  name?: string;
  tokens?: number;
  summary?: string;
}

interface PromptAssemblySnapshot {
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

interface PromptDebugSegment {
  key: "system" | "memory" | "history" | "tools" | "attachments" | string;
  label_zh: string;
  label_en: string;
  tokens: number;
  pct: number;
}

interface PromptDebugMemoryItem {
  memory_id?: number | string | null;
  mtype: string;
  tier?: string;
  score?: number | null;
  content: string;
  provenance?: string;
}

interface PromptDebugFilteredMemory {
  memory_id?: number | string | null;
  mtype: string;
  score?: number | null;
  reason?: string;
  content: string;
}

interface PromptDebugReactStep {
  step: number;
  tool_name: string;
  status: string;
  duration_ms?: number | null;
  args_preview?: string;
  result_preview?: string;
}

interface PromptDebugPayload {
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
  parts?: MessagePart[];
  parts_meta?: ProcessMeta | null;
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

type ContextAttachmentKind =
  | "file"
  | "local_folder"
  | "url"
  | "question"
  | "project"
  | "exam"
  | "exam_question"
  | "jd"
  | "note";

export interface ContextAttachmentMeta {
  exam_id?: number;
  order_no?: number | null;
  rubric_criterion?: string | null;
  score?: number | null;
  exam_title?: string;
}

export interface ContextAttachment {
  id: string;
  kind: ContextAttachmentKind;
  ref_id?: string | number;
  label: string;
  subtitle?: string;
  url?: string;
  content_preview?: string;
  meta?: ContextAttachmentMeta;
  pinned?: boolean;
  unpin?: boolean;
  isImage?: boolean;
  sizeBytes?: number;
}

export function makeExamAttachment(
  examId: number,
  title?: string | null,
  score?: number | null,
  english = false,
): ContextAttachment {
  const cleanTitle = (title || "").trim();
  const shortTitle = cleanTitle.length > 26 ? `${cleanTitle.slice(0, 26)}…` : cleanTitle;
  const scorePart = typeof score === "number" && Number.isFinite(score) ? ` (${score.toFixed(1)}%)` : "";
  const label = shortTitle
    ? `${shortTitle}${scorePart}`
    : english
      ? `Exam Report${scorePart}`
      : `考试报告${scorePart}`;
  return {
    id: `exam:${examId}`,
    kind: "exam",
    ref_id: examId,
    label,
    subtitle: cleanTitle || undefined,
    meta: {
      exam_id: examId,
      ...(typeof score === "number" && Number.isFinite(score) ? { score } : {}),
      ...(cleanTitle ? { exam_title: cleanTitle } : {}),
    },
    pinned: false,
  };
}

export function makeExamQuestionAttachment(
  examId: number,
  orderNo: number,
  options?: {
    questionTitle?: string | null;
    examTitle?: string | null;
    rubricCriterion?: string | null;
    english?: boolean;
  },
): ContextAttachment {
  const english = Boolean(options?.english);
  const qTitle = (options?.questionTitle || "").trim();
  const shortQ = qTitle.length > 22 ? `${qTitle.slice(0, 22)}…` : qTitle;
  const prefix = english ? `Q${orderNo}` : `第 ${orderNo} 题`;
  const label = shortQ ? `${prefix} · ${shortQ}` : prefix;
  const rubric = (options?.rubricCriterion || "").trim() || null;
  return {
    id: `exam-q:${examId}:${orderNo}`,
    kind: "exam_question",
    ref_id: `${examId}:${orderNo}`,
    label,
    subtitle: [options?.examTitle?.trim(), qTitle, rubric ? (english ? `Rubric: ${rubric}` : `评分项：${rubric}`) : ""]
      .filter(Boolean)
      .join(" · ") || undefined,
    meta: {
      exam_id: examId,
      order_no: orderNo,
      ...(rubric ? { rubric_criterion: rubric } : {}),
      ...(options?.examTitle?.trim() ? { exam_title: options.examTitle.trim() } : {}),
    },
    pinned: false,
  };
}

interface PressureControlPayload {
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

export type SessionActiveMode = "free" | "interview" | "mock" | "voice_mock";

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

export interface StudyQuoteCodeRef {
  repo?: string | null;
  path: string;
  symbol?: string | null;
  start_line?: number | null;
  end_line?: number | null;
}

export interface StudyQuoteMeta {
  note_id?: number | null;
  note_title?: string | null;
  active_section_id?: string | null;
  section_title?: string | null;
  selected_excerpt: string;
  code_ref?: StudyQuoteCodeRef | null;
  action?: "ask_excerpt" | "explain_with_live_source" | "ask_diagram_node" | string | null;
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
interface WorkflowMessageScope {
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

interface ToolProposalDiffField {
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
    | "play_podcast"
    | string;
  value?: unknown;
  enabled?: boolean;
  episode_id?: number;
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

interface ConfigCardPayload {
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

type MessageFeedbackPositiveReason =
  | "clear_explanation"
  | "accurate_review"
  | "great_visual"
  | "practical_script";

type MessageFeedbackReason =
  | MessageFeedbackNegativeReason
  | MessageFeedbackPositiveReason;

export type ExamReviewMode = "direct" | "socratic" | "interviewer";

export interface MessageFeedbackData {
  rating: "up" | "down";
  reason_tag?: MessageFeedbackReason | null;
  note?: string | null;
  updated_at?: string | null;
}

type MemoryTier = "core" | "long_term" | "short_term";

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

interface ChatAttachmentMeta {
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

interface ImportStagingCommittedSummary {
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

interface GrillStageItem {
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
  skill_params?: Record<string, string> | null;
  skill_params_map?: Record<string, Record<string, string>> | null;
  pressure_control?: PressureControlPayload | null;
  project_import?: ProjectImportPayload | null;
  config_cards?: ConfigCardPayload[] | null;
  policy_cards?: PolicyDecisionCardPayload[] | null;
  client_effects?: ClientEffect[] | null;
  secret_redacted?: { detected_kinds?: string[]; suggested_card_kind?: string | null } | null;
  study_quote?: StudyQuoteMeta | null;
  context_attachments?: ContextAttachment[] | null;
  nl_bound_project?: { id: number; name: string } | null;
  exam_review?: Record<string, unknown> | null;
  agent_question_id?: number | null;
  question_id?: number | null;
  parts?: MessagePart[] | null;
  parts_meta?: ProcessMeta | null;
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
  id: number; parent_session_id?: number | null; side_thread_count?: number;
  title: string;
  status: "active" | "ended";
  active_mode?: SessionActiveMode;
  grill_state?: GrillSessionState | null;
  conditional_workflow?: MockConditionalState | null;
  context: {
    archived_message_count?: number;
    interview_workflow?: WorkflowRun;
    interview_import?: ImportStagingState;
    grill_state?: GrillSessionState | null;
    project_id?: number | null;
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

export {
  formatSourcePreviewText,
  memoryTypeLabel,
  parseCitationSource,
  presentReply,
  replyProgress,
  toolDisplayName,
} from "./citationPresentation";
