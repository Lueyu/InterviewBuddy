import { queryOptions } from "@tanstack/react-query";
import {
  authApi,
  type OnboardingStatePayload,
} from "../api/auth";
import { api, type SettingsOverview } from "../api/client";
import { devicesApi, type DevicesListResponse, type TierCLocalPluginItem } from "../api/devices";
import { packsApi } from "../api/packs";
import type { PodcastLibrary } from "../api/podcasts";
import { runtimeApi, type StorageQuotaPayload } from "../api/runtime";
import type { Session } from "../interview/chat/model";
import type { MemoryListResponse, TwinProfileData } from "../interview/settings/twinTypes";

interface LibrarySummaryCounts {
  memory: number;
  core_memory: number;
  projects: number;
  questions: number;
  wrong_questions?: number;
  admitted_notes: number;
  interview_sets: number;
  notes: number;
  study_notes: number;
  curriculum_lessons?: number;
  podcasts_previewable: number;
  materials: number;
  history: number;
  dream_pending?: number;
}

interface LibrarySummarySourceItem {
  source_id: string;
  kind: "note" | "project" | "set";
  title: string;
  updated_at?: string | null;
  to?: string;
}

interface LibraryCurriculumSummary {
  total_lessons: number;
  mastered_lessons: number;
  in_progress_lessons?: number;
  due_cards: number;
  weak_cards?: number;
  next_lesson_id: number;
  next_lesson_title: string;
  next_lesson_order_no?: number | null;
  last_study_session_id?: number | null;
}

export interface LibrarySummaryResponse {
  counts: LibrarySummaryCounts;
  curriculum?: LibraryCurriculumSummary | null;
  latest_memory_preview?: string | null;
  dream_last_date?: string | null;
  recent_note_titles: string[];
  sources?: LibrarySummarySourceItem[];
  audio_capabilities: {
    tts_configured: boolean;
    asr_configured: boolean;
  };
  podcasts: PodcastLibrary;
}

export interface RecentSessionItem {
  id: number;
  title: string;
  is_generating?: boolean;
  generating_stage?: string | null;
}

export interface DashboardHeroPayload {
  workspace?: {
    target_role?: string | null;
    target_level?: string | null;
    pack_id?: string | null;
    industry_key?: string | null;
  };
  stats?: { evidence_total?: number; today_tasks?: number };
  domains?: Array<{
    name?: string;
    level?: number | null;
    target_level?: number | null;
    status?: string;
  }>;
  today_tasks?: Array<{ id: number; title: string; est_minutes?: number }>;
}

export interface ChatHeroData {
  dash: DashboardHeroPayload | null;
  projectsCount: number;
  sessionsCount: number;
}

export interface ExamAttemptSummary {
  id: number;
  created_at?: string | null;
  started_at?: string | null;
  deadline_at?: string | null;
  duration_minutes?: number | null;
  title: string;
  kind: string;
  status: string;
  score?: number | null;
  question_count?: number;
  origin_session_id?: number | null;
  source_note_id?: number | null;
  exam_phase?: "pre" | "post" | null;
  interview_agent?: boolean;
}

export interface InterviewSetSummary {
  id?: string | number;
  title?: string;
  company?: string;
  role?: string;
  question_ids?: number[];
  [key: string]: unknown;
}

export interface SettingsAgentMdPayload {
  path: string;
  exists: boolean;
  content: string;
  version: number;
  char_count: number;
  max_chars: number;
  explain_style: string[];
  exam_rubric: string[];
  default_template: string;
  readonly: boolean;
  updated_at?: string | null;
}

export interface AuthoredSkillRecord {
  name: string;
  file_path: string;
  title: string;
  description: string;
  command: string;
  tags: string[];
  version: number;
  content: string;
  updated_at?: string | null;
}

export interface SettingsAuthoredSkillsResponse {
  items: AuthoredSkillRecord[];
  readonly: boolean;
}

export interface PackOverlayModuleBadge {
  key: string;
  label_zh: string;
  label_en: string;
  tone?: "warn" | "neutral";
}

export interface SettingsPackOverlayPayload {
  pack_id: string;
  name_zh: string;
  name_en: string;
  file_path: string;
  version: number;
  has_overlay: boolean;
  readonly: boolean;
  updated_at?: string | null;
  custom_relaxed_rubric: boolean;
  relaxed_rubric_reasons: string[];
  modules: PackOverlayModuleBadge[];
  overlay: Record<string, unknown>;
  export_json: string;
  customizable_sections: string[];
  effective_summary?: Record<string, unknown>;
}

export interface SettingsWebSearchPayload {
  enabled: boolean;
  provider_configured: boolean;
  active_provider: string | null;
  spend_fuse_tripped: boolean;
  effective_enabled: boolean;
  is_demo: boolean;
  limits: {
    max_calls_per_turn: number;
    per_minute: number;
    daily: number;
    max_snippet_chars: number;
  };
}

export const STALE_TIMES = {
  /** Slowly changing workspace metadata (packs, models, overview). */
  meta: 60_000,
  /** Interactive views & dashboards (twin, library, exams, devices). */
  view: 25_000,
  /** Individual chat sessions & dynamic lists. */
  session: 15_000,
} as const;

export const queryKeys = {
  settingsOverview: () => ["settings", "overview"] as const,
  settingsModels: () => ["settings", "models"] as const,
  settingsAgentMd: () => ["settings", "agent-md"] as const,
  settingsAuthoredSkills: () => ["settings", "authored-skills"] as const,
  settingsPackOverlay: () => ["settings", "pack-overlay"] as const,
  settingsWebSearch: () => ["settings", "web-search"] as const,
  llmSharing: () => ["auth", "llm-sharing"] as const,
  storageQuota: () => ["runtime", "storage-quota"] as const,
  onboardingState: () => ["onboarding", "state"] as const,
  packsList: () => ["packs", "list"] as const,
  devicesList: () => ["devices", "list"] as const,
  devicePlugins: (deviceId: number) => ["devices", "plugins", deviceId] as const,
  recentSessions: (limit = 6) => ["study", "sessions", limit] as const,
  chatSession: (sessionId: number) => ["study", "session", sessionId] as const,
  chatHero: () => ["chat", "hero"] as const,
  examsList: () => ["exams", "list"] as const,
  interviewSets: () => ["bank", "interview-sets"] as const,
  twinProfile: () => ["twin", "profile"] as const,
  memoryList: () => ["memory", "list"] as const,
  librarySummary: () => ["library", "summary"] as const,
  resource: (path: string) => ["resource", path] as const,
} as const;

export const settingsOverviewQuery = () =>
  queryOptions({
    queryKey: queryKeys.settingsOverview(),
    queryFn: ({ signal }) => api.get<SettingsOverview>("/settings/overview", signal),
    staleTime: STALE_TIMES.meta,
  });

export const settingsModelsQuery = <T = Record<string, unknown>>() =>
  queryOptions({
    queryKey: queryKeys.settingsModels(),
    queryFn: ({ signal }) => api.get<T>("/settings/models", signal),
    staleTime: STALE_TIMES.meta,
  });

export const settingsAgentMdQuery = () =>
  queryOptions({
    queryKey: queryKeys.settingsAgentMd(),
    queryFn: ({ signal }) => api.get<SettingsAgentMdPayload>("/settings/agent-md", signal),
    staleTime: STALE_TIMES.view,
  });

export const settingsAuthoredSkillsQuery = () =>
  queryOptions({
    queryKey: queryKeys.settingsAuthoredSkills(),
    queryFn: ({ signal }) =>
      api.get<SettingsAuthoredSkillsResponse>("/settings/authored-skills", signal),
    staleTime: STALE_TIMES.view,
  });

export const settingsWebSearchQuery = () =>
  queryOptions({
    queryKey: queryKeys.settingsWebSearch(),
    queryFn: ({ signal }) => api.get<SettingsWebSearchPayload>("/settings/web-search", signal),
    staleTime: STALE_TIMES.view,
  });

export const settingsPackOverlayQuery = () =>
  queryOptions({
    queryKey: queryKeys.settingsPackOverlay(),
    queryFn: ({ signal }) => api.get<SettingsPackOverlayPayload>("/packs/overlay/active", signal),
    staleTime: STALE_TIMES.view,
  });

export const storageQuotaQuery = () =>
  queryOptions({
    queryKey: queryKeys.storageQuota(),
    queryFn: ({ signal }) => runtimeApi.storageQuota(signal) as Promise<StorageQuotaPayload>,
    staleTime: STALE_TIMES.view,
  });

export const onboardingStateQuery = () =>
  queryOptions({
    queryKey: queryKeys.onboardingState(),
    queryFn: () => authApi.onboardingState() as Promise<OnboardingStatePayload>,
    staleTime: STALE_TIMES.meta,
  });

export const packsListQuery = () =>
  queryOptions({
    queryKey: queryKeys.packsList(),
    queryFn: () => packsApi.list(),
    staleTime: STALE_TIMES.meta,
  });

export const devicesListQuery = () =>
  queryOptions({
    queryKey: queryKeys.devicesList(),
    queryFn: ({ signal }) => devicesApi.list(signal) as Promise<DevicesListResponse>,
    staleTime: STALE_TIMES.view,
  });

export const devicePluginsQuery = (deviceId: number) =>
  queryOptions({
    queryKey: queryKeys.devicePlugins(deviceId),
    queryFn: async (): Promise<TierCLocalPluginItem[]> => {
      const res = await devicesApi.listPlugins(deviceId);
      return Array.isArray(res?.items) ? res.items : [];
    },
    staleTime: STALE_TIMES.view,
  });

export const recentSessionsQuery = (limit = 6) =>
  queryOptions({
    queryKey: queryKeys.recentSessions(limit),
    queryFn: async ({ signal }) => {
      const res = await api.get<{ items?: RecentSessionItem[] }>(
        `/study/sessions?limit=${limit}`,
        signal,
      );
      return Array.isArray(res?.items) ? res.items : [];
    },
    staleTime: STALE_TIMES.session,
  });

export const chatSessionQuery = (sessionId: number) =>
  queryOptions({
    queryKey: queryKeys.chatSession(sessionId),
    queryFn: ({ signal }) => api.get<Session>(`/study/sessions/${sessionId}`, signal),
    staleTime: STALE_TIMES.session,
  });

export const chatHeroQuery = () =>
  queryOptions({
    queryKey: queryKeys.chatHero(),
    queryFn: async ({ signal }): Promise<ChatHeroData> => {
      const [dash, proj, sessList] = await Promise.all([
        api.get<DashboardHeroPayload>("/dashboard", signal).catch(() => null),
        api.get<{ items?: unknown[] }>("/projects", signal).catch(() => null),
        api.get<{ items?: unknown[] }>("/study/sessions?limit=1", signal).catch(() => null),
      ]);
      return {
        dash,
        projectsCount: Array.isArray(proj?.items) ? proj.items.length : 0,
        sessionsCount: Array.isArray(sessList?.items) ? sessList.items.length : 0,
      };
    },
    staleTime: STALE_TIMES.view,
  });

export const examsListQuery = () =>
  queryOptions({
    queryKey: queryKeys.examsList(),
    queryFn: ({ signal }) => api.get<{ history: ExamAttemptSummary[] }>("/exams", signal),
    staleTime: STALE_TIMES.view,
  });

export const interviewSetsQuery = <T = InterviewSetSummary>() =>
  queryOptions({
    queryKey: queryKeys.interviewSets(),
    queryFn: ({ signal }) => api.get<{ items: T[] }>("/bank/interview-sets", signal),
    staleTime: STALE_TIMES.view,
  });

export const twinProfileQuery = () =>
  queryOptions({
    queryKey: queryKeys.twinProfile(),
    queryFn: ({ signal }) => api.get<TwinProfileData>("/twin/profile", signal),
    staleTime: STALE_TIMES.view,
  });

export const memoryListQuery = () =>
  queryOptions({
    queryKey: queryKeys.memoryList(),
    queryFn: ({ signal }) => api.get<MemoryListResponse>("/memory", signal),
    staleTime: STALE_TIMES.view,
  });

export const librarySummaryQuery = () =>
  queryOptions({
    queryKey: queryKeys.librarySummary(),
    queryFn: ({ signal }) => api.get<LibrarySummaryResponse>("/library/summary", signal),
    staleTime: STALE_TIMES.view,
  });

export const resourceQuery = <T,>(path: string) =>
  queryOptions({
    queryKey: queryKeys.resource(path),
    queryFn: ({ signal }) => api.get<T>(path, signal),
    staleTime: STALE_TIMES.view,
  });
