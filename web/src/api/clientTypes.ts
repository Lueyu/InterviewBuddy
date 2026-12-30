import type { PackBindingState, PackUiCapabilities } from './auth';

interface CaseProposalSection {
  key: string;
  title: string;
  body: string;
}

export interface StructuredExamAnswer {
  choice_indices?: number[];
  blanks?: string[];
  choice_index?: number | null;
  reason?: string;
  framework?: string;
  sections?: CaseProposalSection[];
}

export interface ExamQuestionView {
  order_no: number; short_code: string; title: string; qtype: string;
  answer_format?: string | null;
  options: string[] | null; difficulty?: number; skill: string | null;
  code_snippet?: string | null;
  code_language?: string | null;
  starter_code?: string | null;
  blanks_count?: number;
  ai_live?: boolean;
  rubric_visible?: boolean;
  answer?: {
    choice_index?: number | null;
    text_answer?: string | null;
    structured_answer?: StructuredExamAnswer | null;
    transcript?: string | null;
    revision?: number;
  } | null;
}

export interface ExamDetail {
  id: number; title: string; kind: string; status: string; duration_minutes: number;
  experienced_bank_practice?: boolean;
  source?: string | null;
  selection_reason?: string | null; started_at?: string | null;
  interview_set_id?: string | null;
  questions: ExamQuestionView[];
}

interface ScoringTaskView {
  id:number;status:string;completed_count:number;total_count:number;next_retry_at?:string|null;
  can_retry:boolean;error?:{code:string;message:string}|null;
  questions:{order_no:number;status:string;error?:{code:string;message:string}|null;can_retry:boolean}[];
}
interface CriterionScore {
  criterion_id:string;title?:string;score:number;max_score:number;answer_quotes:string[];
  satisfied_anchors:string[];missing_points:string[];reasoning_summary:string;why_not_higher:string;
  judge_score?:number;
}

export interface ExamReportData {
  id: number; title: string; status: string; kind?: string; score: number | null;
  experienced_bank_practice?: boolean;
  total_points: number; gained_points: number | null;
  scoring_failed?: number[] | null;
  scoring_task?:ScoringTaskView|null;
  learning_tasks?: { id: number; title: string; source_criterion?: string; criterion_id?:string; source_exam_question_id?: number }[];
  observations?: any[];
  selection_reason?: string | null;
  summary?: { score?: number; verdicts?: { order_no: number; title: string; verdict: string }[]; judges?: { judge_v1?: number; rule_v1?: number; judge_v2?: number; rule_v2?: number }; scoring_failed?: number[] } | null;
  skill_breakdown?: {
    skill_key: string; skill_name: string; q_count: number; earned: number|null; max: number; ratio: number|null; percentage?: number|null;
    verdicts: { CORRECT: number; PARTIAL: number; WRONG: number }; order_nos: number[];
  }[];
  overall?: {
    conclusion: string; strong: string[]; mid: string[]; weak: string[];
    priority?: { skill_key: string; skill_name: string; ratio: number; current_level: number | null; status: string; advice: string } | null;
  } | null;
  diagnosis_deep?: {
    conclusion: string;
    strengths: { skill: string; why: string }[];
    weaknesses: { skill: string; why: string; gap?: string }[];
    actions: { title: string; detail: string }[];
    per_question: Record<string, { why: string; how: string }>;
    coverage: { total: number; explained: number; missing_order_nos: number[] };
    generated_at?: string; model?: string;
  } | null;
  has_deep?: boolean;
  completed_at?: string | null;
  questions: {
    exam_question_id?:number;
    order_no: number; short_code: string; title: string; qtype: string; options: string[] | null;
    code_snippet?: string | null;
    code_language?: string | null;
    starter_code?: string | null;
    blanks_count?: number;
    ai_live?: boolean;
    skill: string | null; skill_key?: string | null; reference_answer?: string | null; frozen?: any;
    frozen_rubric_summary?: {
      rubric_version?: string | null;
      max_points?: number | null;
      criteria?: { criterion_id?: string; title: string }[];
    } | null;
    correct_choice_index?: number | null;
    correct_choice_indices?: number[] | null;
    correct_blanks?: { label?: string; accepted_keywords: string[] }[] | null;
    answer?: {
      choice_index?: number | null; text_answer?: string | null; structured_answer?: StructuredExamAnswer | null; points: number | null; max_points: number;
      verdict: string | null; judge_version?: string | null;
      feedback: {
        hit_points?: (string | { title: string; keywords?: string[] })[];
        missed_points?: (string | { title: string; keywords?: string[] })[];
        advice?: string; next?: string; judge_reasoning?: string;
        strengths?: string[];
        followups?: { kind: string; label: string; question: string; why: string }[];
        error?: string;
        criterion_scores?:CriterionScore[];
        rubric_version?:string;judge_version?:string;calibration_status?:string;
        critical_errors?:{error_id:string;answer_quotes:string[];reasoning_summary:string;applied_cap?:{criterion_id?:string|null;cap_score?:number|null;cap_overall?:number|null}}[];
      };
      evidence_refs?: string[] | null;
    } | null;
  }[];
}

export interface ExamsData {
  kinds: { kind: string; title: string; desc?: string; default_minutes: number; history_count: number }[];
  history: {
    id: number; title: string; kind: string; status: string; question_count?: number;
    experienced_bank_practice?: boolean;
    score: number | null; started_at?: string | null; completed_at?: string | null;
  }[];
}

export interface ExamHistoryPage extends ExamsData {
  total_count: number;
  next_cursor: number | null;
}

export interface AsrHotwordCorrection {
  raw: string;
  replaced: string;
  hotword: string;
  reason: string;
}

export interface AsrTranscribeResult {
  text: string;
  raw_transcript?: string;
  transcript?: string;
  corrections?: AsrHotwordCorrection[];
  language?: string | null;
  provider: string;
  model: string;
  duration_ms: number;
}



export interface BankData {
  total: number;
  items: {
    id: number; short_code: string; title: string; qtype: string; topic: string;
    difficulty: number; company?: string | null; source_type: string;
    review_only?: boolean; study_session_id?: number | null;
    skill_key?: string | null; skill?: string | null; tags?: string[]; status?: string;
  }[];
  facets?: {
    companies?: { name: string; count: number }[];
    topics?: { name: string; count: number }[];
    tags?: { name: string; count: number; kind?: "pillar" | "sub" }[];
    sources?: { name: string; count: number }[];
    skills?: { key: string; name: string; count: number }[];
  };
}


interface OTelSpanItem {
  id: number;
  name: string;
  status: string;
  duration_ms: number;
  cost_cny?: number | null;
  detail?: Record<string, unknown> | null;
  otel_trace_id?: string | null;
  otel_span_id?: string | null;
  parent_span_id?: string | null;
  span_kind?: string | null;
  offset_ms?: number;
  depth?: number;
  started_at?: string | null;
  ended_at?: string | null;
  attributes?: Record<string, unknown> | null;
}

interface TraceCacheSummary {
  prompt_tokens?: number | null;
  cached_tokens?: number | null;
  cache_hit_rate?: number | null;
  cache_savings_cny?: number | null;
  healed_count?: number;
}


export interface TracesData {
  items: {
    id: number; short_code: string; otel_trace_id?: string | null; kind: string; title: string; status: string;
    duration_ms: number; cost_cny?: number|null; fail_reason?: string | null;
    started_at?: string | null; finished_at?: string | null; span_count?: number;
    cached_tokens?: number | null; cache_hit_rate?: number | null; cache_savings_cny?: number | null; healed_count?: number;
    cache_summary?: TraceCacheSummary | null;
    linked_decisions?: { id: number; short_code: string; chosen: string; alternatives?: any[]; evidence_refs?: string[]; rationale?: string | null }[];
    spans?: OTelSpanItem[];
  }[];
}

interface ImportFileMeta {
  name: string; suffix: string; ok: boolean; chars: number; error?: string; warning?: string;
}

interface SourceReview {
  version: 1;
  flags: {
    source: string;
    source_index: number;
    start: number;
    end: number;
    reason: 'instruction_override' | 'role_spoofing' | 'delimiter_closure' | 'workspace_or_approval' | 'secret_request';
  }[];
  truncated: boolean;
}

export interface ImportReview {
  id: number; short_code: string; status: string;
  meta?: {
    generation_task_id?: number;
    extracted_source_text?: string | null;
    pasted_text?: string | null;
    source_review?: SourceReview | null;
    source?: string; chars?: number; files?: ImportFileMeta[]; company?: string | null; level?: string | null;
    progress?: { step: number; total: number; note?: string }; error?: string;
  };
  items: {
    id: number; title: string; extract_confidence: number; suggested_skill_key: string;
    draft_answer?: string | null; draft_rubric?: any; is_duplicate_of?: number | null; status: string;
    has_answer?: boolean; answer_source?: string | null;
    generation_meta?: {task_id?:number; item?:unknown; source?:string; source_files?:string[]; extraction_method?:'model'|'rules'} | null;
  }[];
}

interface TeachingGuide {
  plain: string;
  analogy: string;
  steps: string[];
  flow: string[];
  table: { headers: string[]; rows: string[][] };
  example: string;
  project: { name: string; anchor: string; application: string };
  pitch: string;
  check: { question: string; answer: string };
}

export interface RelatedInteractiveLesson {
  lesson_code: string;
  note_id: number;
  title: string;
  study_session_id?: number | null;
  content_format: string;
}

export interface QuestionDetail {
  teaching_guide?: TeachingGuide | null;
  beginner_example?: string | null;
  related_lesson?: RelatedInteractiveLesson | null;
  review_only?: boolean;
  study_session_id?: number | null;
  id: number; short_code: string; title: string; qtype: string; topic: string;
  skill?: string | null; difficulty: number; options?: string[] | null;
  answer_html?: string | null; rubric?: any;
  company?: string | null; role?: string | null; level?: string | null;
  occurred_on?: string | null; source_type: string; tags?: string[]; keywords?: string[];
}

// ---------- 设置与工作空间 ----------

export interface SettingsOverview {
  account: { display_name: string | null; email: string | null };
  workspace: {
    id: number; name: string; slug: string; target_role: string; target_level: string;
    pack_id?: string | null; industry_key?: string | null;
    is_demo: boolean; created_at: string;
  };
  pack_binding?: PackBindingState | null;
  ui_capabilities?: Partial<PackUiCapabilities> | null;
  members: { display_name: string; email: string; role: string }[];
  counts: {
    evidence: number; memory: number; tasks: number; questions: number;
    imports_review: number; exams: number; drafts: number; publications: number;
  };
  connections: {
    llm: {
      active: boolean; provider: string | null; model: string | null;
      source?: string; storage?: string;
    };
    github_publish: {
      active: boolean; writes_enabled?: boolean; target_repo: string | null; base_branch: string;
      content_dir: string; auto_merge_default: boolean;
    };
  };
}



interface ShadowReviewMetrics {
  question_count: number;
  compared_count: number;
  official_total_points: number | null;
  shadow_total_points: number | null;
  max_total_points: number;
  official_score_100: number | null;
  shadow_score_100: number | null;
  mean_abs_error: number | null;
  max_abs_error: number | null;
  verdict_agreement_rate: number | null;
  within_1pt_rate: number | null;
}

interface ShadowQuestionDiff {
  order_no: number;
  exam_question_id: number;
  short_code: string;
  title: string;
  qtype: string;
  skill_name?: string | null;
  max_points: number | null;
  official_points: number | null;
  shadow_points: number | null;
  delta_points: number | null;
  official_verdict?: string | null;
  shadow_verdict?: string | null;
  verdict_agreement?: boolean | null;
  official_judge_version?: string | null;
  shadow_judge_version?: string | null;
  reasoning?: string | null;
  hit_points?: unknown[];
  missed_points?: unknown[];
  request_meta?: Record<string, unknown>;
}

export interface ShadowReviewRecord {
  review_id: string;
  mode: string;
  official_unchanged: boolean;
  exam_id: number;
  exam_title?: string;
  exam_status?: string;
  official_exam_score?: number | null;
  created_at: string;
  route: string;
  provider?: string | null;
  model?: string | null;
  judge_version?: string | null;
  prompt_version?: string | null;
  model_fingerprint?: string | null;
  config_changed_detected?: boolean;
  non_official_source?: boolean;
  trace_id?: number | null;
  metrics: ShadowReviewMetrics;
  questions: ShadowQuestionDiff[];
}

export interface ShadowReviewsResponse {
  exam_id: number;
  official_score: number | null;
  official_status: string;
  official_unchanged: boolean;
  reviews: ShadowReviewRecord[];
}

