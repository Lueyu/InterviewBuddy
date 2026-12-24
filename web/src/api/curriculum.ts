import { api } from "./client";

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

export interface CurriculumNoteDetail {
  id: number;
  version_id: number;
  note_id: number;
  title: string;
  body: string;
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
  body_markdown: string;
  cards?: CurriculumCardSeedInput[];
}

interface CurriculumImportResultItem {
  external_key: string;
  note_id: number;
  version_id: number;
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
};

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
