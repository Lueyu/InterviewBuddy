import type { JdBattlegroundCardData } from "../chat/JdBattlegroundCard";

export interface TwinPackMeta {
  pack_id: string;
  name_zh?: string;
  name_en?: string;
  domain_count?: number;
}

export interface TwinCompetencyDomain {
  key: string;
  name_zh: string;
  name_en: string;
  weight_pct?: number;
  target_level?: number;
  status: "verified" | "estimated" | "weak" | "unknown" | string;
  independent_count: number;
  score_estimate: number | null;
  calibrated: boolean;
  recent_misses?: string[];
  dimensions?: string[];
}

export interface TwinDueRetest {
  task_id: number;
  title: string;
  due_at?: string | null;
  is_due: boolean;
  skill_id?: number | null;
  domain_key?: string | null;
  source_exam_id?: number | null;
  source_question_id?: number | null;
  status?: string;
}

export interface TwinSprintMilestone {
  date?: string | null;
  stage: string;
  title: string;
  kind?: string;
  status?: string;
}

export interface TwinSprintTimeline {
  start_date?: string;
  target_date?: string;
  days_remaining?: number;
  daily_minutes?: number;
  schedule_profile?: string | null;
  sprint_start_date?: string | null;
  pace_status?: string;
  completed_count?: number;
  total_count?: number;
  overdue_count?: number;
  due_retest_count?: number;
  upcoming_retest_count?: number;
  milestones?: TwinSprintMilestone[];
}

export interface TwinFactItem {
  id: number;
  mtype?: string;
  content: string;
  source?: string;
  provenance?: string;
  updated_at?: string | null;
}

export interface TwinHabitItem {
  memory_id: number;
  habit_id: string;
  label?: string;
  status: string;
  quote?: string;
  streak?: number;
  opportunity_streak_clean?: number;
}

export interface TwinSpokenNarrativeTier {
  duration_minutes?: number;
  script?: string;
  bullet_outline?: string[];
  evidence_refs?: string[];
}

export interface TwinSpokenNarratives {
  project_id?: number | string;
  project_name?: string;
  pitch_1m?: string;
  narrative_3m?: string;
  deep_dive_10m?: string;
  one_min?: TwinSpokenNarrativeTier;
  three_min?: TwinSpokenNarrativeTier;
  ten_min?: TwinSpokenNarrativeTier;
  evidence_refs?: string[];
  generation_mode?: string | null;
  degraded?: boolean | null;
  degraded_reason?: string | null;
  model_id?: string | null;
  tokens_used?: number | null;
}

export interface TwinFollowupGateSummary {
  total_questions?: number;
  answerable_count?: number;
  answerability_rate?: number;
  gate_passed?: boolean;
  generation_mode?: string | null;
  degraded?: boolean | null;
  degraded_reason?: string | null;
}

export interface TwinLatestVoiceReport {
  exam_id: number;
  session_id?: number | null;
  title?: string;
  generation_mode?: string | null;
  overall_score?: number | null;
  readiness_level?: string | null;
  executive_summary?: string | null;
  skill_assessments?: {
    skill_key: string;
    skill_name: string;
    observed_level: number;
    verdict: string;
  }[];
  agent_sync?: {
    synced?: boolean;
    memories_synced?: number;
    rag_docs_linked?: number;
    tasks_created?: number;
  } | null;
  completed_at?: string | null;
}

export interface TwinProfileData {
  workspace_id?: number;
  pack_id?: string | null;
  pack_meta?: TwinPackMeta | null;
  competency_domains?: TwinCompetencyDomain[];
  due_retests?: TwinDueRetest[];
  sprint_timeline?: TwinSprintTimeline | null;
  needs_cold_start?: boolean;
  has_active_project?: boolean;
  empty_block_count?: number;
  token_count?: number;
  generation_mode?: string | null;
  degraded?: boolean | null;
  degraded_reason?: string | null;
  model_id?: string | null;
  tokens_used?: number | null;
  answerability_rate?: number;
  narratives?: TwinSpokenNarratives | null;
  followup_gate?: TwinFollowupGateSummary | null;
  jd_battleground?: JdBattlegroundCardData | null;
  latest_voice_report?: TwinLatestVoiceReport | null;
  blocks: {
    target_focus: string[];
    project_chips: string[];
    combat_power: string[];
    pinned_habits: string[];
  };
  facts?: TwinFactItem[];
  habits?: TwinHabitItem[];
  agent_md?: {
    content?: string;
    version?: number;
    explain_style?: string[];
    exam_rubric?: string[];
  };
}

export interface MemoryItemRecord {
  id: number;
  mtype: string;
  content: string;
  tier?: string;
  source?: string;
  source_ref?: string | null;
  is_auto_generated?: boolean;
  status: string;
  revision?: number;
  freshness?: string;
  is_legacy_noise?: boolean;
  noise_reason?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  confirmed_at?: string | null;
}

export interface MemoryListResponse {
  items: MemoryItemRecord[];
  active_items?: MemoryItemRecord[];
  pending_candidates?: MemoryItemRecord[];
  auto_generated_count?: number;
  legacy_noise_count?: number;
  core_budget?: {
    used_tokens: number;
    limit_tokens: number;
  };
}

export interface CleanupAutoPreviewItem {
  id: number;
  mtype: string;
  tier?: string;
  status: string;
  source?: string;
  content: string;
  reason?: string;
}

export interface CleanupAutoResponse {
  dry_run: boolean;
  matched_count: number;
  archived_count: number;
  archived_ids: number[];
  preview_items: CleanupAutoPreviewItem[];
  remaining_active_count: number;
}

export type TwinTabId = "overview" | "memory" | "projects";

/** Dynamically resolve the pack title without hardcoding any single industry/pack name. */
export function resolvePackDisplayLabel(
  profile: TwinProfileData | null | undefined,
  isEn: boolean,
): string {
  const meta = profile?.pack_meta;
  if (meta) {
    const picked = isEn ? meta.name_en || meta.name_zh : meta.name_zh || meta.name_en;
    if (picked && picked.trim()) return picked.trim();
  }
  return "";
}

/** Format domain heading strictly from the loaded domain count (never hardcode "六大能力域"). */
export function formatDomainSectionTitle(count: number, isEn: boolean): string {
  if (count <= 0) {
    return isEn ? "Capability Domains" : "能力域概览";
  }
  return isEn ? `${count} Capability Domains` : `${count} 个能力域`;
}

/** Format ISO date string into compact MM-DD for calm timeline labels. */
export function formatShortMonthDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const m = /^\d{4}-(\d{2})-(\d{2})/.exec(iso.trim());
  return m ? `${m[1]}-${m[2]}` : iso.trim();
}
