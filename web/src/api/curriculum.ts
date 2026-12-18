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

export interface StudySectionMeta {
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

export interface CurriculumCardSeedInput {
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

export interface CurriculumImportResultItem {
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

export interface StudyCardItem {
  id: number;
  note_id: number;
  version_id: number;
  question: string;
  answer?: string;
  knowledge_point: string;
  status: string;
  next_review_at: string | null;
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

  listStudyCards(status?: "ACTIVE" | "DUE" | "CANDIDATE" | "SKIPPED"): Promise<{ items: StudyCardItem[] }> {
    const query = status ? `?status=${encodeURIComponent(status)}` : "";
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

export function masteryStatusLabel(status: MasteryStatus | undefined, english: boolean): string {
  switch (status) {
    case "MASTERED":
      return english ? "Mastered" : "已通关";
    case "IN_PROGRESS":
      return english ? "In Progress" : "精读中";
    case "NEEDS_REVIEW":
      return english ? "Needs Review" : "待复习";
    default:
      return english ? "Unstarted" : "未开始";
  }
}
