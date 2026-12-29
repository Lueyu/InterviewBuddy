import { api } from "./client";
import { apiBaseUrl, localFetch } from "./localTransport";

type CurriculumContentFormat = "markdown" | "html_explorable";

export interface StudyCodeRef {
  repo?: string;
  path: string;
  symbol?: string;
  start_line?: number;
  end_line?: number;
}

export interface StudyTocItem {
  id: string;
  title: string;
}

interface StudySectionMeta {
  section_id: string;
  title: string;
  level: number;
  start_line: number;
  end_line: number;
  char_count: number;
}

export interface StudyContextPayload {
  note_id: number;
  active_section_id?: string | null;
  toc_outline?: StudyTocItem[];
  selected_excerpt?: string | null;
  code_ref?: StudyCodeRef | null;
  action?: "ask_excerpt" | "explain_with_live_source" | "ask_diagram_node" | null;
}

export type MasteryStatus = "UNSTARTED" | "IN_PROGRESS" | "NEEDS_REVIEW" | "MASTERED" | string;

export interface CurriculumLessonSummary {
  id: number;
  note_id: number;
  external_key: string | null;
  title: string;
  domain_id: string | null;
  topic_id: string | null;
  order_no: number | null;
  source_repo: string | null;
  content_format?: CurriculumContentFormat;
  mastery_status: MasteryStatus;
  last_study_session_id: number | null;
  has_personal_notes: boolean;
  section_count: number;
  due_cards_count: number;
  total_cards_count: number;
  mastered_cards_count: number;
  version_id: number;
  updated_at: string;
}

export interface CurriculumListResponse {
  items: CurriculumLessonSummary[];
  total_due_cards: number;
}

export interface NoteMasteryExamSummary {
  exam_id: number;
  title: string;
  phase: "pre" | "post" | null;
  status: string;
  score: number | null;
  question_count: number;
  completed_at: string | null;
  started_at: string | null;
  zero_rubric_holes?: number;
}

export interface NoteMasteryGapItem {
  exam_id: number;
  phase: "pre" | "post" | null;
  order_no: number;
  question_title: string;
  verdict: string;
  points: number;
  max_points: number;
  missed_points: string[];
  zero_criteria: string[];
  critical_errors: string[];
  advice: string;
}

export interface NoteMasteryLoopSummary {
  note_id: number;
  attempt_count: number;
  completed_count: number;
  active_exam: NoteMasteryExamSummary | null;
  pre_exam: NoteMasteryExamSummary | null;
  post_exam: NoteMasteryExamSummary | null;
  latest_completed_exam: NoteMasteryExamSummary | null;
  hake_gain: number | null;
  hake_status: "pending" | "baseline_full" | "negative" | "in_progress" | "mastered" | string;
  passed: boolean;
  zero_rubric_holes: number;
  latest_gaps: NoteMasteryGapItem[];
  recommended_action: "start_pre" | "resume_exam" | "tutor_gaps" | "start_post" | "patch_and_retest" | "mastered" | string;
}

export interface CurriculumNoteDetail {
  id: number;
  version_id: number;
  note_id: number;
  title: string;
  body: string;
  content_format?: CurriculumContentFormat;
  explorable_url?: string | null;
  kind: "session_note" | "curriculum" | string;
  external_key?: string | null;
  domain_id?: string | null;
  topic_id?: string | null;
  order_no?: number | null;
  source_repo?: string | null;
  mastery_status?: MasteryStatus;
  last_study_session_id?: number | null;
  personal_notes_md: string;
  personal_notes_updated_at: string | null;
  sections: StudySectionMeta[];
  due_cards_count: number;
  total_cards_count: number;
  mastery_loop?: NoteMasteryLoopSummary | null;
  updated_at: string;
}

interface CurriculumCardSeedInput {
  external_card_key: string;
  question: string;
  answer: string;
  knowledge_point: string;
  card_kind?: "concept" | "tradeoff" | "code_mechanism" | "failure_mode" | "metric";
  requires_dimensions?: string[];
}

export interface CurriculumLessonInput {
  external_key: string;
  title: string;
  domain_id?: string | null;
  topic_id?: string | null;
  order_no?: number | null;
  source_repo?: string | null;
  content_format?: CurriculumContentFormat;
  body_markdown?: string;
  body_html?: string;
  cards?: CurriculumCardSeedInput[];
}

interface CurriculumImportResultItem {
  external_key: string;
  note_id: number;
  version_id: number;
  content_format?: CurriculumContentFormat;
  status: "imported" | "updated" | "unchanged" | string;
  cards_created: number;
  cards_updated: number;
  section_count: number;
}

export interface CurriculumImportResponse {
  imported: number;
  updated: number;
  unchanged: number;
  items: CurriculumImportResultItem[];
}

export interface PersonalNotesPatchResponse {
  id: number;
  personal_notes_md: string;
  personal_notes_updated_at: string | null;
}

export interface SynthesizeNoteResponse {
  markdown: string;
  model?: string | null;
  message_count: number;
  focus_message_id?: number | null;
  generation_mode: string;
  tokens_used: number;
}

export interface ClearSessionMessagesResponse {
  session_id: number;
  deleted_messages: number;
}

interface StudyCardIntervalPreview {
  next_stage: number;
  interval_days: number;
  delay_minutes: number;
}

export interface StudyCardItem {
  id: number;
  note_id: number;
  version_id: number;
  external_card_key?: string | null;
  topic_id?: string | null;
  card_kind?: string;
  question: string;
  answer?: string;
  knowledge_point: string;
  status: string;
  stage?: number;
  interval_days?: number;
  lapses?: number;
  streak?: number;
  requires_dimensions?: string[];
  weak_tags?: string[];
  last_reviewed_at?: string | null;
  next_review_at: string | null;
  is_due?: boolean;
  is_mastered?: boolean;
  next_intervals?: Record<"again" | "hard" | "good", StudyCardIntervalPreview>;
  note_title?: string | null;
}

interface StudyMasteryDimension {
  key: string;
  label_zh: string;
  label_en: string;
  covered?: boolean;
  verbatim_quote?: string;
  gap?: string;
}

export interface StudyMasteryVerdict {
  run_id: string;
  generation_mode: "llm" | "degraded_no_llm" | "error" | string;
  llm_calls: number;
  tokens_used: number;
  model?: string | null;
  raw_score: number | null;
  final_score: number | null;
  capped: boolean;
  capped_reasons: string[];
  missing_dimensions: string[];
  peeked: boolean;
  verdict: "good" | "hard" | "again" | "manual_self_check_required" | string;
  passed: boolean;
  dimensions: StudyMasteryDimension[];
  weak_tags: string[];
  summary: string;
  evaluated_at: string;
}

interface StudyMasteryTurn {
  round_no: number;
  question_text: string;
  user_answer: string;
  probe_focus?: string;
  source_fact_checked?: boolean;
  recorded_at?: string;
}

export interface StudyMasteryState {
  active: boolean;
  status: "in_progress" | "completed" | "aborted" | "degraded_no_llm" | string;
  run_id: string;
  revision: number;
  started_at: string;
  ended_at?: string | null;
  note_id: number;
  note_title: string;
  source_repo?: string | null;
  card_ids: number[];
  primary_card_id?: number | null;
  pack_id?: string;
  questions_per_gate: number;
  pass_score: number;
  missing_dimension_score_cap: number;
  required_dimensions: StudyMasteryDimension[];
  current_round: number;
  peeked: boolean;
  peeked_at?: string | null;
  turns: StudyMasteryTurn[];
  ready_for_verdict?: boolean;
  last_verdict?: StudyMasteryVerdict | null;
}

interface CurriculumProgressSummary {
  total_lessons: number;
  mastered_lessons: number;
  in_progress_lessons: number;
  unstarted_lessons: number;
  completion_rate: number;
  total_cards: number;
  active_cards: number;
  due_cards: number;
  mastered_cards: number;
  weak_cards_count: number;
}

interface CurriculumProgressLesson {
  note_id: number;
  external_key: string | null;
  title: string;
  domain_id: string | null;
  topic_id: string | null;
  order_no: number | null;
  mastery_status: MasteryStatus;
  last_study_session_id: number | null;
  total_cards_count: number;
  due_cards_count: number;
  mastered_cards_count: number;
  last_reviewed_at: string | null;
  weak_tags: string[];
}

interface CurriculumWeakTag {
  tag: string;
  count: number;
  card_ids: number[];
  note_ids: number[];
}

export interface CurriculumProgressResponse {
  summary: CurriculumProgressSummary;
  lessons: CurriculumProgressLesson[];
  weak_tags: CurriculumWeakTag[];
  weak_cards: StudyCardItem[];
}

export interface CloudSourcePolicyState {
  allow_cloud_source_transfer: boolean;
  topology_default: boolean;
  effective_allowed: boolean;
  is_demo: boolean;
  requires_local_cli_scope_grant: boolean;
  max_slice_lines: number;
}

export type CurriculumAuthorMode = "create" | "update" | "concept_cloud";
export type CurriculumAuthorRunnerType =
  | "builtin"
  | "cli_adapter"
  | "mcp_pull"
  | "task_pack"
  | "cloud_concept";

export interface CurriculumAuthorRunnerInfo {
  runner_id: string;
  runner_type: CurriculumAuthorRunnerType;
  name: string;
  available: boolean;
  requires_edge_wss: boolean;
  supports_modes: CurriculumAuthorMode[];
  reason?: string;
  enabled?: boolean;
  detected?: boolean;
}

export interface CurriculumAuthorRunnersResponse {
  online_wss: boolean;
  managed_repos: string[];
  authorized_roots: string[];
  runners: CurriculumAuthorRunnerInfo[];
}

interface CurriculumAuthorTaskLogEntry {
  ts?: string;
  stage?: string;
  message?: string;
}

interface CurriculumAuthorValidationReport {
  ok?: boolean;
  errors?: string[];
  warnings?: string[];
  stats?: Record<string, unknown>;
}

export interface CurriculumAuthorTaskSummary {
  task_id: number;
  workspace_id: number;
  note_id: number | null;
  session_id?: number | null;
  project_id?: number | null;
  mode: CurriculumAuthorMode;
  content_format?: CurriculumContentFormat;
  status: "QUEUED" | "CLAIMED" | "RUNNING" | "VALIDATING" | "COMPLETED" | "FAILED" | "CANCELLED" | string;
  runner_type: CurriculumAuthorRunnerType;
  runner_id: string;
  external_key: string;
  topic: string;
  domain_id: string | null;
  topic_id: string | null;
  order_no: number | null;
  source_repo: string | null;
  focus_paths: string[];
  user_instructions: string;
  stage: string;
  message?: string;
  progress_pct: number;
  logs: Array<string | CurriculumAuthorTaskLogEntry>;
  claimed_by: string | null;
  lease_until?: string | null;
  validation: CurriculumAuthorValidationReport | null;
  stale_memory_proposals: Array<Record<string, unknown>>;
  result: {
    submitted_by?: string;
    import_result?: {
      note_id?: number;
      version_id?: number;
      status?: string;
      cards_created?: number;
      cards_updated?: number;
      section_count?: number;
    };
    telemetry?: Record<string, unknown>;
    proposal_invocation_ids?: number[];
    source_redacted?: boolean;
  } | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string | null;
  started_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
  personalization_packet?: Record<string, unknown> | null;
}

export interface NoteExamPatchPlan {
  note_id: number;
  note_title: string;
  content_format: CurriculumContentFormat;
  has_source_repo: boolean;
  device_online: boolean;
  recommended_runner_type: CurriculumAuthorRunnerType;
  exam_id: number;
  exam_phase: "pre" | "post" | null;
  exam_score: number | null;
  hake_gain: number | null;
  zero_rubric_holes: number;
  gap_count: number;
  gaps: NoteMasteryGapItem[];
  user_instructions: string;
}

export interface CurriculumAuthorTaskCreateInput {
  mode: CurriculumAuthorMode;
  content_format?: CurriculumContentFormat;
  topic?: string;
  external_key?: string | null;
  note_id?: number | null;
  session_id?: number | null;
  project_id?: number | null;
  domain_id?: string | null;
  topic_id?: string | null;
  order_no?: number | null;
  source_repo?: string | null;
  focus_paths?: string[];
  user_instructions?: string;
  runner_type: CurriculumAuthorRunnerType;
  runner_id: string;
}

export interface CurriculumAuthorTaskCreateResponse {
  ok: boolean;
  task: CurriculumAuthorTaskSummary;
  task_pack_markdown?: string;
  error_code?: string;
  message?: string;
}

export interface CurriculumAuthorTaskSubmitInput {
  lesson: Record<string, unknown>;
  stale_memory_proposals?: Array<Record<string, unknown>>;
  telemetry?: Record<string, unknown>;
  submitted_by?: string;
}

export interface CurriculumAuthorTaskSubmitResponse {
  ok: boolean;
  task: CurriculumAuthorTaskSummary;
  validation: CurriculumAuthorValidationReport;
  import_result?: Record<string, unknown>;
  stale_memory_proposals?: Array<Record<string, unknown>>;
}

export interface CurriculumAuthorTaskPackResponse {
  task_id: number;
  task_pack_markdown: string;
}

export interface AuthorTaskEventHandlers {
  onUpdate: (task: CurriculumAuthorTaskSummary) => void;
  onError?: (err: Error) => void;
}

const TERMINAL_AUTHOR_STATUSES = new Set(["COMPLETED", "FAILED", "CANCELLED"]);

export function isTerminalAuthorStatus(status: string | undefined): boolean {
  return TERMINAL_AUTHOR_STATUSES.has((status || "").toUpperCase());
}

export function subscribeAuthorTaskEvents(
  taskId: number,
  handlers: AuthorTaskEventHandlers,
): () => void {
  const controller = new AbortController();
  let stopped = false;
  let pollTimer: ReturnType<typeof setTimeout> | null = null;
  let consecutivePollErrors = 0;

  const schedulePoll = (delayMs = 2200) => {
    if (stopped || pollTimer) return;
    pollTimer = setTimeout(async () => {
      pollTimer = null;
      if (stopped) return;
      try {
        const latest = await curriculumApi.getAuthorTask(taskId);
        if (stopped) return;
        consecutivePollErrors = 0;
        handlers.onUpdate(latest);
        if (!isTerminalAuthorStatus(latest.status)) {
          schedulePoll(2200);
        }
      } catch (err) {
        if (stopped) return;
        consecutivePollErrors += 1;
        if (consecutivePollErrors < 5) {
          const backoffMs = Math.min(15000, Math.round(2200 * Math.pow(1.6, consecutivePollErrors)));
          schedulePoll(backoffMs);
        } else if (handlers.onError) {
          handlers.onError(err instanceof Error ? err : new Error(String(err)));
        }
      }
    }, delayMs);
  };

  void (async () => {
    try {
      const res = await localFetch(`/study/curriculum/author-tasks/${taskId}/events`, {
        method: "GET",
        headers: { Accept: "text/event-stream" },
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        schedulePoll();
        return;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      while (!stopped) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let sepIdx = buffer.indexOf("\n\n");
        while (sepIdx >= 0) {
          const rawBlock = buffer.slice(0, sepIdx);
          buffer = buffer.slice(sepIdx + 2);
          const dataLines: string[] = [];
          for (const line of rawBlock.split(/\r?\n/)) {
            if (line.startsWith("data:")) {
              dataLines.push(line.slice(5).trim());
            }
          }
          if (dataLines.length > 0) {
            try {
              const parsed = JSON.parse(dataLines.join("\n")) as CurriculumAuthorTaskSummary;
              if (parsed && typeof parsed === "object" && typeof parsed.task_id === "number") {
                handlers.onUpdate(parsed);
                if (isTerminalAuthorStatus(parsed.status)) {
                  stopped = true;
                  controller.abort();
                  return;
                }
              }
            } catch {
              /* ignore keepalive or malformed ping frame */
            }
          }
          sepIdx = buffer.indexOf("\n\n");
        }
      }
      if (!stopped) schedulePoll();
    } catch (err) {
      if (stopped || (err instanceof DOMException && err.name === "AbortError")) return;
      schedulePoll();
    }
  })();

  return () => {
    stopped = true;
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    controller.abort();
  };
}

export const curriculumApi = {
  listLessons(): Promise<CurriculumListResponse> {
    return api.get<CurriculumListResponse>("/study/curriculum");
  },

  getProgress(): Promise<CurriculumProgressResponse> {
    return api.get<CurriculumProgressResponse>("/study/curriculum/progress");
  },

  startMasteryGate(
    sessionId: number,
    noteId: number,
    cardId?: number | null,
  ): Promise<{ ok: boolean; status: string; state: StudyMasteryState }> {
    return api.post(`/study/sessions/${sessionId}/mastery-gate/start`, {
      note_id: noteId,
      ...(cardId ? { card_id: cardId } : {}),
    });
  },

  peekMasteryGate(
    sessionId: number,
    cardId?: number | null,
  ): Promise<{ ok: boolean; status: string; peeked: boolean; state: StudyMasteryState }> {
    return api.post(`/study/sessions/${sessionId}/mastery-gate/peek`, {
      ...(cardId ? { card_id: cardId } : {}),
    });
  },

  abortMasteryGate(
    sessionId: number,
    reason?: string,
  ): Promise<{ ok: boolean; status: string; state: StudyMasteryState | null }> {
    return api.post(`/study/sessions/${sessionId}/mastery-gate/abort`, {
      reason: reason ?? "",
    });
  },

  getNoteDetail(noteId: number): Promise<CurriculumNoteDetail> {
    return api.get<CurriculumNoteDetail>(`/study/notes/${noteId}`);
  },

  importLessons(
    payload: CurriculumLessonInput | { items: CurriculumLessonInput[] },
  ): Promise<CurriculumImportResponse> {
    return api.post<CurriculumImportResponse>("/study/curriculum/import", payload);
  },

  savePersonalNotes(
    noteId: number,
    personalNotesMd: string,
    expectedUpdatedAt?: string | null,
  ): Promise<PersonalNotesPatchResponse> {
    return api.patch<PersonalNotesPatchResponse>(`/study/notes/${noteId}/personal-notes`, {
      personal_notes_md: personalNotesMd,
      expected_updated_at: expectedUpdatedAt ?? null,
    });
  },

  synthesizeNoteFromChat(
    sessionId: number,
    opts?: { noteId?: number | null; focusMessageId?: number | null },
  ): Promise<SynthesizeNoteResponse> {
    return api.post<SynthesizeNoteResponse>(`/study/sessions/${sessionId}/synthesize-note`, {
      note_id: opts?.noteId ?? null,
      focus_message_id: opts?.focusMessageId ?? null,
    });
  },

  clearSessionMessages(sessionId: number): Promise<ClearSessionMessagesResponse> {
    return api.del<ClearSessionMessagesResponse>(`/study/sessions/${sessionId}/messages`);
  },

  listStudyCards(
    status?: "ACTIVE" | "DUE" | "CANDIDATE" | "SKIPPED",
    noteId?: number | null,
  ): Promise<{ items: StudyCardItem[] }> {
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    if (noteId && noteId > 0) params.set("note_id", String(noteId));
    const query = params.toString() ? `?${params.toString()}` : "";
    return api.get<{ items: StudyCardItem[] }>(`/study/cards${query}`);
  },

  revealStudyCard(cardId: number): Promise<StudyCardItem & { answer: string }> {
    return api.post<StudyCardItem & { answer: string }>(`/study/cards/${cardId}/reveal`, {});
  },

  reviewStudyCard(
    cardId: number,
    rating: "again" | "hard" | "good",
    requestId: string,
  ): Promise<StudyCardItem> {
    return api.post<StudyCardItem>(`/study/cards/${cardId}/review`, {
      rating,
      request_id: requestId,
    });
  },

  getCloudSourcePolicy(): Promise<CloudSourcePolicyState> {
    return api.get<CloudSourcePolicyState>("/devices/source-policy");
  },

  updateCloudSourcePolicy(allow: boolean): Promise<CloudSourcePolicyState> {
    return api.patch<CloudSourcePolicyState>("/devices/source-policy", {
      allow_cloud_source_transfer: allow,
    });
  },

  listAuthorRunners(): Promise<CurriculumAuthorRunnersResponse> {
    return api.get<CurriculumAuthorRunnersResponse>("/study/curriculum/author-runners");
  },

  listAuthorTasks(opts?: { status?: string; limit?: number }): Promise<{ items: CurriculumAuthorTaskSummary[] }> {
    const params = new URLSearchParams();
    if (opts?.status) params.set("status", opts.status);
    if (opts?.limit) params.set("limit", String(opts.limit));
    const query = params.toString() ? `?${params.toString()}` : "";
    return api.get<{ items: CurriculumAuthorTaskSummary[] }>(`/study/curriculum/author-tasks${query}`);
  },

  createAuthorTask(payload: CurriculumAuthorTaskCreateInput): Promise<CurriculumAuthorTaskCreateResponse> {
    return api.post<CurriculumAuthorTaskCreateResponse>("/study/curriculum/author-tasks", payload);
  },

  getAuthorTask(taskId: number, includeSnapshot = false): Promise<CurriculumAuthorTaskSummary> {
    const query = includeSnapshot ? "?include_snapshot=true" : "";
    return api.get<CurriculumAuthorTaskSummary>(`/study/curriculum/author-tasks/${taskId}${query}`);
  },

  getAuthorTaskPack(taskId: number): Promise<CurriculumAuthorTaskPackResponse> {
    return api.get<CurriculumAuthorTaskPackResponse>(`/study/curriculum/author-tasks/${taskId}/pack`);
  },

  submitAuthorTaskArtifact(
    taskId: number,
    payload: CurriculumAuthorTaskSubmitInput,
  ): Promise<CurriculumAuthorTaskSubmitResponse> {
    return api.post<CurriculumAuthorTaskSubmitResponse>(`/study/curriculum/author-tasks/${taskId}/submit`, payload);
  },

  cancelAuthorTask(taskId: number): Promise<{ ok: boolean; task: CurriculumAuthorTaskSummary }> {
    return api.post<{ ok: boolean; task: CurriculumAuthorTaskSummary }>(
      `/study/curriculum/author-tasks/${taskId}/cancel`,
      {},
    );
  },

  getNotePatchPlan(noteId: number, examId?: number | null): Promise<NoteExamPatchPlan> {
    const qs = examId && examId > 0 ? `?exam_id=${examId}` : "";
    return api.get<NoteExamPatchPlan>(`/study/curriculum/notes/${noteId}/patch-plan${qs}`);
  },

  createNotePatchTask(
    noteId: number,
    payload: {
      exam_id?: number | null;
      runner_type?: CurriculumAuthorRunnerType | null;
      runner_id?: string | null;
      extra_instructions?: string;
      session_id?: number | null;
    } = {},
  ): Promise<{
    task: CurriculumAuthorTaskCreateResponse;
    patch_plan: {
      exam_id: number;
      exam_phase: "pre" | "post" | null;
      exam_score: number | null;
      gap_count: number;
      zero_rubric_holes: number;
      runner_type: CurriculumAuthorRunnerType;
    };
  }> {
    return api.post(`/study/curriculum/notes/${noteId}/patch-from-exam`, payload);
  },
};

export function resolveExplorableFrameUrl(
  explorableUrl: string | null | undefined,
  theme: "light" | "dark",
): string | null {
  const clean = (explorableUrl || "").trim();
  if (!clean.startsWith("/api/v1/study/notes/")) return null;
  const originBase = apiBaseUrl().replace(/\/api\/v1\/?$/, "");
  const sep = clean.includes("?") ? "&" : "?";
  return `${originBase}${clean}${sep}theme=${theme === "dark" ? "dark" : "light"}`;
}

export function cleanCurriculumLessonTitle(title: string): string {
  const trimmed = (title || "").trim();
  if (!trimmed) return "";
  return trimmed
    .replace(/^(?:第\s*\d+\s*讲|Lesson\s*\d+|L\d+)\s*[·:：\-–—]\s*/i, "")
    .replace(/^\d{1,3}\s*[·:：\-–—]\s*/, "")
    .trim();
}

export function formatCurriculumOrderCode(orderNo: number | null | undefined, fallbackIdx?: number): string {
  const n = typeof orderNo === "number" && Number.isFinite(orderNo) ? orderNo : fallbackIdx;
  if (typeof n !== "number" || !Number.isFinite(n)) return "—";
  return n >= 0 && n < 10 ? `0${n}` : String(n);
}

export function formatCurriculumLessonHeading(
  title: string,
  orderNo: number | null | undefined,
  english: boolean,
): string {
  const clean = cleanCurriculumLessonTitle(title);
  if (typeof orderNo === "number" && Number.isFinite(orderNo)) {
    return english ? `Lesson ${orderNo} · ${clean}` : `第 ${orderNo} 讲 · ${clean}`;
  }
  return clean || title.trim();
}

export function masteryStatusLabel(status: MasteryStatus | undefined, english: boolean): string {
  switch (status) {
    case "MASTERED":
      return english ? "Mastered" : "已通关";
    case "IN_PROGRESS":
      return english ? "In Progress" : "学习中";
    case "NEEDS_REVIEW":
      return english ? "Needs Review" : "待复习";
    default:
      return english ? "Unstarted" : "未开始";
  }
}
