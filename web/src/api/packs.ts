import { localFetch } from './localTransport';

export interface PackUiCapabilities {
  code_ide: boolean;
  repo_scan: boolean;
  docker_sandbox: boolean;
  sandbox: boolean;
  case_exhibit: boolean;
  pptx_redaction: boolean;
  voice_asr: boolean;
  online_podcast: boolean;
}

export interface PackTrackSpec {
  id: string;
  name_zh: string;
  name_en: string;
  description_zh: string;
  description_en: string;
  default_level: string;
  target_role_zh?: string;
  target_role_en?: string;
  role_suggestions?: Array<{ zh: string; en: string }>;
  focus_directions?: Array<string | { zh: string; en: string }>;
  focus_domains?: string[];
  rubric_id?: string | null;
  grill_tree_id?: string | null;
}

export interface PackSkillSummary {
  name: string;
  title: string;
  description: string;
  command: string;
  tags: string[];
  pack_id: string;
}

export interface PackSummary {
  id: string;
  version: string;
  name_zh: string;
  name_en: string;
  description_zh: string;
  description_en: string;
  industry_key: string;
  legacy_industry_aliases: string[];
  default_practical_format: 'code' | 'case_proposal';
  is_default: boolean;
  tracks: PackTrackSpec[];
  allowed_tools: string[];
  workflows: string[];
  pack_skills: string[];
  skills: PackSkillSummary[];
  ui_capabilities: PackUiCapabilities;
  project_dimensions: string[];
  settings_defaults: Record<string, unknown>;
}

export interface PackDetail extends PackSummary {
  competencies: Array<Record<string, unknown>>;
  rubrics: Array<Record<string, unknown>>;
  grill_trees: Array<Record<string, unknown>>;
  starter_question_count: number;
}

export interface PacksListResponse {
  default_pack_id: string;
  packs: PackSummary[];
}

async function packsJson<T>(path: string): Promise<T> {
  const res = await localFetch(path, { cache: 'no-store' });
  if (!res.ok) {
    throw new Error(`Packs API failed (${res.status})`);
  }
  return (await res.json()) as T;
}

export const packsApi = {
  list: () => packsJson<PacksListResponse>('/packs'),
};
