import { apiBaseUrl, localFetch } from './localTransport';

export type AuthMethod = 'password' | 'oauth' | 'pat';
export type AccountTier = 'standard' | 'developer';

export interface AuthAccountInfo {
  id: number;
  username: string;
  display_name: string;
  is_owner: boolean;
  account_tier?: AccountTier;
  has_password: boolean;
  workspace_id: number;
  workspace_slug: string;
  workspace_name: string;
}

export interface DeveloperTokenItem {
  id: number;
  token?: string;
  token_prefix: string;
  bound_account_id: number | null;
  bound_username?: string | null;
  note: string;
  status: 'ACTIVE' | 'REVOKED' | 'EXPIRED' | string;
  created_at: string | null;
  expires_at: string | null;
  last_used_at?: string | null;
  revoked_at?: string | null;
}

export interface AuthWorkspaceInfo {
  id?: number;
  slug: string;
  name?: string;
  title?: string;
  kind?: string;
  is_demo?: boolean;
}

export interface LinkedIdentity {
  provider: 'google' | 'wechat' | 'github' | string;
  provider_name?: string | null;
  provider_email?: string | null;
  avatar_url?: string | null;
  linked_at?: string | null;
}

export interface OAuthProviderOption {
  id: 'google' | 'wechat' | 'github';
  name: string;
  flow: 'redirect' | 'qr';
  enabled: boolean;
}

export interface AuthProvidersResponse {
  session_cookie_present?: boolean;
  registration_enabled: boolean;
  has_any_account: boolean;
  require_account?: boolean;
  demo_readonly?: boolean;
  invite_code_enabled?: boolean;
  invite_code_required?: boolean;
  oauth: OAuthProviderOption[];
  password_rules: {
    min_length: number;
    max_length: number;
    require_mixed_classes: boolean;
  };
}

export interface AuthSessionResponse {
  authenticated: boolean;
  auth_method: AuthMethod;
  is_owner: boolean;
  account: AuthAccountInfo | null;
  workspace: AuthWorkspaceInfo;
  identities?: LinkedIdentity[];
  recovery_code?: string;
  requires_onboarding?: boolean;
  require_account?: boolean;
  demo_readonly?: boolean;
}

export interface OAuthStartPayload {
  provider: string;
  authorize_url: string;
  state: string;
  expires_in: number;
  flow: 'redirect' | 'qr';
}

export interface LlmPresetModel {
  id: string;
  label?: string;
  input_cny_per_million?: number;
  output_cny_per_million?: number;
}

export interface LlmPresetItem {
  id: string;
  name?: string;
  name_en?: string;
  label?: string;
  provider: string;
  base_url: string;
  default_model: string;
  key_placeholder?: string;
  models: LlmPresetModel[];
  docs_url?: string;
  custom?: boolean;
}

export interface IndustryRoleSuggestion {
  zh: string;
  en: string;
}

export interface IndustryCategoryItem {
  key: string;
  zh_name: string;
  en_name: string;
  zh_desc: string;
  en_desc: string;
  default_practical_format: 'code' | 'case_proposal';
  show_repo_connector: boolean;
  role_suggestions: IndustryRoleSuggestion[];
  focus_directions: IndustryRoleSuggestion[];
}

export interface SeniorityLevelItem {
  id: string;
  zh: string;
  en: string;
  target_level: number;
}

export interface WorkspaceSkillItem {
  id: number;
  skill_id: number;
  key: string;
  name: string;
  description?: string | null;
  weight_pct: number;
  target_level: number;
  sort_order: number;
  is_custom: boolean;
}

export interface StarterPackQuestionItem {
  id: number;
  short_code: string;
  title: string;
  qtype: string;
  format: string;
  difficulty: number;
  skill_key?: string | null;
  skill_name?: string | null;
}

export interface StarterPackPayload {
  status: 'idle' | 'ready' | 'llm_unconfigured' | string;
  cached?: boolean;
  generated_count: number;
  items: StarterPackQuestionItem[];
  message?: string;
}

export interface OnboardingStatePayload {
  onboarding: {
    version: number;
    total_steps?: number;
    steps_status?: Record<string, boolean>;
    wizard_completed_at: string | null;
    wizard_skipped_at: string | null;
    tour_completed_at: string | null;
    tour_skipped_at: string | null;
    checklist_dismissed: boolean;
    focus_domains: string[];
    custom_level_label?: string | null;
    jd_excerpt?: string | null;
    starter_pack_status?: string;
    starter_pack_count?: number;
    should_show_wizard: boolean;
    should_show_tour: boolean;
    show_checklist: boolean;
    account_registered?: boolean;
    experience_imported?: boolean;
    device_paired?: boolean;
    pairing_code?: string | null;
    pairing?: import('./devices').StartPairingResponse;
  };
  workspace: {
    id: number;
    slug: string;
    name: string;
    pack_id?: string;
    industry_key?: string;
    default_practical_format?: 'code' | 'case_proposal';
    show_repo_connector?: boolean;
    target_role: string;
    target_level: string;
    custom_level_label?: string | null;
    is_demo: boolean;
    has_existing_profile: boolean;
  };
  workspace_skills?: WorkspaceSkillItem[];
  industries?: IndustryCategoryItem[];
  seniority_levels?: SeniorityLevelItem[];
  llm: {
    configured: boolean;
    source: 'byok' | 'owner_default' | 'shared' | 'none' | string;
    provider: string | null;
    base_url: string | null;
    model: string | null;
    daily_limit_cny?: string | null;
    preset_id: string;
    presets: LlmPresetItem[];
  };
  checklist: {
    role_configured: boolean;
    model_ready: boolean;
    first_practice_done: boolean;
    material_or_competency_checked: boolean;
    completed_count: number;
    total_count: number;
  };
}

export interface WorkspaceLlmConfigPayload {
  active: boolean;
  source: 'byok' | 'owner_default' | 'shared' | 'none' | string;
  has_byok: boolean;
  provider: string | null;
  base_url: string | null;
  model: string | null;
  api_key_set: boolean;
  preset_id: string;
  presets: LlmPresetItem[];
  sharing_enabled: boolean;
  daily_limit_cny: string;
}

export interface WorkspaceLlmTestResponse {
  ok: boolean;
  saved: boolean;
  latency_ms: number;
  model?: string | null;
  error?: string;
  config?: WorkspaceLlmConfigPayload;
}

export interface LlmSharingPayload {
  enabled: boolean;
  per_workspace_daily_limit_cny?: string;
}

export class AuthRequestError extends Error {
  status: number;
  retryAfterSeconds?: number;
  requestId?: string;
  code?: string;

  constructor(
    status: number,
    message: string,
    opts?: { retryAfterSeconds?: number; requestId?: string; code?: string },
  ) {
    super(message);
    this.name = 'AuthRequestError';
    this.status = status;
    this.retryAfterSeconds = opts?.retryAfterSeconds;
    this.requestId = opts?.requestId;
    this.code = opts?.code;
  }
}

async function authJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await localFetch(path, {
    cache: 'no-store',
    ...init,
    headers: {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...init.headers,
    },
  });
  const requestId = res.headers.get('x-request-id') || undefined;
  const retryHdr = res.headers.get('retry-after');
  const retryFromHeader = retryHdr ? Number.parseInt(retryHdr, 10) : undefined;

  if (!res.ok) {
    let message = `请求失败 (${res.status})`;
    let retryAfterSeconds = Number.isFinite(retryFromHeader) ? retryFromHeader : undefined;
    let code: string | undefined;
    try {
      const payload = await res.json();
      if (typeof payload?.detail === 'string') {
        message = payload.detail;
      } else if (payload?.detail && typeof payload.detail === 'object') {
        message = payload.detail.message || message;
        code = payload.detail.code;
        if (typeof payload.detail.retry_after_seconds === 'number') {
          retryAfterSeconds = payload.detail.retry_after_seconds;
        }
      } else if (payload?.error && typeof payload.error === 'object') {
        message = payload.error.message || message;
        code = payload.error.code;
        if (typeof payload.error.retry_after_seconds === 'number') {
          retryAfterSeconds = payload.error.retry_after_seconds;
        }
      }
    } catch {
      /* fallback message */
    }
    throw new AuthRequestError(res.status, message, { retryAfterSeconds, requestId, code });
  }
  return (await res.json()) as T;
}

export const authApi = {
  providers: () => authJson<AuthProvidersResponse>('/auth/providers'),
  me: async () => {
    const me = await authJson<AuthSessionResponse>('/auth/me');
    if (me?.authenticated !== true || !me.workspace?.slug?.trim()) {
      throw new Error('Invalid session response');
    }
    return me;
  },
  register: (body: {
    username: string;
    password: string;
    display_name?: string;
    remember_me?: boolean;
    account_tier?: AccountTier;
    developer_token?: string;
    invite_code?: string;
  }) => authJson<AuthSessionResponse>('/auth/register', { method: 'POST', body: JSON.stringify(body) }),
  login: (body: { username: string; password: string; remember_me?: boolean; developer_token?: string }) =>
    authJson<AuthSessionResponse>('/auth/login', { method: 'POST', body: JSON.stringify(body) }),
  patLogin: (body: { workspace: string; token: string }) =>
    authJson<AuthSessionResponse>('/auth/pat-login', { method: 'POST', body: JSON.stringify(body) }),
  claimOwner: (apiToken: string) =>
    authJson<AuthSessionResponse>('/auth/claim-owner', {
      method: 'POST',
      body: JSON.stringify({ api_token: apiToken }),
    }),
  recover: (body: { username: string; recovery_code: string; new_password: string; developer_token?: string }) =>
    authJson<AuthSessionResponse>('/auth/recover', { method: 'POST', body: JSON.stringify(body) }),
  issueDeveloperToken: (body: { note?: string; days?: number; for_username?: string }) =>
    authJson<DeveloperTokenItem>('/auth/developer-tokens', { method: 'POST', body: JSON.stringify(body) }),
  listDeveloperTokens: () => authJson<{ items: DeveloperTokenItem[] }>('/auth/developer-tokens'),
  revokeDeveloperToken: (tokenId: number) =>
    authJson<{ id: number; token_prefix: string; status: string; revoked_at: string }>(
      `/auth/developer-tokens/${encodeURIComponent(String(tokenId))}/revoke`,
      { method: 'POST' },
    ),
  logout: () => authJson<{ signed_out: boolean }>('/auth/logout', { method: 'POST' }),
  changePassword: (body: { current_password?: string; new_password: string }) =>
    authJson<{ updated: boolean; recovery_code?: string | null }>('/auth/password', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  identities: () =>
    authJson<{ linked: LinkedIdentity[]; providers: OAuthProviderOption[] }>('/auth/identities'),
  unlinkIdentity: (provider: string) =>
    authJson<{ unlinked: boolean; provider: string }>(`/auth/identities/${encodeURIComponent(provider)}`, {
      method: 'DELETE',
    }),
  startOAuthJson: (provider: string, intent: 'login' | 'link' = 'login', redirectTo = '/chat') =>
    authJson<OAuthStartPayload>(
      `/auth/oauth/${encodeURIComponent(provider)}/start?format=json&intent=${encodeURIComponent(intent)}&redirect_to=${encodeURIComponent(redirectTo)}`,
    ),
  oauthRedirectUrl: (provider: string, intent: 'login' | 'link' = 'login', redirectTo = '/chat') =>
    `${apiBaseUrl()}/auth/oauth/${encodeURIComponent(provider)}/start?intent=${encodeURIComponent(intent)}&redirect_to=${encodeURIComponent(redirectTo)}`,

  // Onboarding
  onboardingState: () => authJson<OnboardingStatePayload>('/onboarding/state'),
  patchOnboarding: (body: {
    action:
      | 'save_profile'
      | 'mark_experience_imported'
      | 'init_device_pair'
      | 'skip_device_pair'
      | 'complete_wizard'
      | 'skip_wizard'
      | 'complete_tour'
      | 'skip_tour'
      | 'dismiss_checklist'
      | 'mark_competency_visited'
      | 'replay_wizard'
      | 'replay_tour'
      | 'reset_all';
    industry_key?: string;
    pack_id?: string;
    track_id?: string;
    target_role?: string;
    target_level?: string;
    custom_level_label?: string | null;
    jd_excerpt?: string | null;
    focus_domains?: string[];
  }) => authJson<OnboardingStatePayload>('/onboarding/state', {
    method: 'PATCH',
    body: JSON.stringify(body),
    // A visit can end before the server has received this small progress marker.
    keepalive: body.action === 'mark_competency_visited',
  }),
  packs: () => fetchDomainPacksCatalog(),
  starterPack: () => authJson<StarterPackPayload>('/onboarding/starter-pack'),
  generateStarterPack: (body: { count?: number; force?: boolean } = {}) =>
    authJson<StarterPackPayload>('/onboarding/starter-pack/generate', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // Dual-track Workspace LLM
  workspaceLlm: () => authJson<WorkspaceLlmConfigPayload>('/settings/workspace-llm'),
  updateWorkspaceLlm: (body: { provider: string; base_url: string; model: string; api_key: string }) =>
    authJson<WorkspaceLlmConfigPayload>('/settings/workspace-llm', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  deleteWorkspaceLlm: () =>
    authJson<WorkspaceLlmConfigPayload>('/settings/workspace-llm', { method: 'DELETE' }),
  testWorkspaceLlm: (body: {
    provider?: string;
    base_url?: string;
    model?: string;
    api_key?: string;
    save_on_success?: boolean;
  }) =>
    authJson<WorkspaceLlmTestResponse>('/settings/workspace-llm/test', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  llmSharing: () => authJson<LlmSharingPayload>('/settings/llm-sharing'),
  updateLlmSharing: (body: LlmSharingPayload) =>
    authJson<LlmSharingPayload>('/settings/llm-sharing', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
};

export interface PackUiCapabilities {
  code_ide: boolean;
  repo_scan: boolean;
  docker_sandbox: boolean;
  sandbox?: boolean;
  case_exhibit: boolean;
  pptx_redaction: boolean;
  voice_asr: boolean;
  online_podcast: boolean;
}

export interface PackTrackItem {
  id: string;
  name: string;
  zh_name?: string;
  en_name?: string;
  description?: string;
  zh_desc?: string;
  en_desc?: string;
  role_suggestions?: IndustryRoleSuggestion[];
  focus_directions?: string[];
}

export interface DomainPackItem {
  id: string;
  name: string;
  zh_name?: string;
  en_name?: string;
  description?: string;
  zh_desc?: string;
  en_desc?: string;
  industry_key: string;
  legacy_industry_aliases?: string[];
  default_practical_format: 'code' | 'case_proposal';
  is_default?: boolean;
  tracks: PackTrackItem[];
  workflows?: string[];
  pack_skills?: string[];
  project_dimensions?: string[];
  ui_capabilities: PackUiCapabilities;
}

export interface PacksCatalogResult {
  packs: DomainPackItem[];
  activePackId: string | null;
  fromApi: boolean;
}

export const FALLBACK_DOMAIN_PACKS: ReadonlyArray<DomainPackItem> = [
  {
    id: 'ai-engineering',
    name: 'AI 工程与系统研发',
    zh_name: '互联网技术 / AI',
    en_name: 'Tech & AI Engineering',
    zh_desc: '后端、全栈、AI Agent、大模型应用、数据与算法研发',
    en_desc: 'Backend, Full-stack, AI Agent, LLM apps, Data & ML',
    industry_key: 'tech_ai',
    legacy_industry_aliases: ['general'],
    default_practical_format: 'code',
    is_default: true,
    tracks: [
      {
        id: 'ai_agent',
        name: 'AI Agent 应用开发工程师',
        zh_name: 'AI Agent 应用开发工程师',
        en_name: 'AI Agent Application Engineer',
        focus_directions: ['Agent 编排与工具调用', 'RAG 与知识检索架构', '评估体系与线上可观测'],
      },
      {
        id: 'backend_distributed',
        name: '后端 / 分布式系统工程师',
        zh_name: '后端 / 分布式系统工程师',
        en_name: 'Backend & Distributed Systems Engineer',
        focus_directions: ['系统架构与高并发设计', '核心代码实现与工程质量', '生产稳定性与故障排障'],
      },
      {
        id: 'fullstack',
        name: '全栈 / 前端研发工程师',
        zh_name: '全栈 / 前端研发工程师',
        en_name: 'Full-Stack / Frontend Engineer',
        focus_directions: ['核心代码实现与工程质量', '系统架构与高并发设计', '生产稳定性与故障排障'],
      },
    ],
    workflows: ['exam', 'grill', 'mock', 'import', 'ingest', 'project_deep_dive'],
    pack_skills: ['sysdesign', 'repo'],
    ui_capabilities: {
      code_ide: true,
      repo_scan: true,
      docker_sandbox: true,
      sandbox: true,
      case_exhibit: false,
      pptx_redaction: false,
      voice_asr: true,
      online_podcast: true,
    },
  },
  {
    id: 'management-consulting',
    name: '管理咨询与战略商分',
    zh_name: '管理咨询',
    en_name: 'Management Consulting',
    zh_desc: '战略与管理咨询、MECE 商业案例拆解、市场规模测算、财务经营分析与高管汇报',
    en_desc: 'Strategy & Management Consulting, MECE Case Structuring, Market Sizing & Executive Synthesis',
    industry_key: 'management_consulting',
    legacy_industry_aliases: [
      'consulting',
      'finance_consulting',
      'finance',
      'product_design',
      'product',
      'marketing_sales',
      'corporate_functions',
      'law',
      'design',
      'healthcare_bio',
      'medical',
      'hardware_supply',
      'public_education',
    ],
    default_practical_format: 'case_proposal',
    is_default: false,
    tracks: [
      {
        id: 'consulting_upgrade',
        name: '管理咨询（MBB / 精品战略咨询）',
        zh_name: '管理咨询顾问',
        en_name: 'Management Consultant',
        focus_directions: ['MECE 商业案例拆解', '市场规模测算 (Sizing)', '高管汇报与金字塔表达'],
      },
      {
        id: 'tech_strategy_ba',
        name: '大厂战略 / 商业分析（Strategy & BA）',
        zh_name: '战略与商业分析顾问',
        en_name: 'Strategy & Business Analyst',
        focus_directions: ['商业尽调与增长诊断', '行业竞争格局与终局研判', '财务三表与估值建模'],
      },
    ],
    workflows: ['exam', 'grill', 'mock', 'import', 'ingest', 'case'],
    pack_skills: ['case', 'pei'],
    project_dimensions: ['问题定义', '假设树', '分析方法', '关键发现', '建议与落地', '客户影响', '个人角色'],
    ui_capabilities: {
      code_ide: false,
      repo_scan: false,
      docker_sandbox: false,
      sandbox: false,
      case_exhibit: true,
      pptx_redaction: true,
      voice_asr: true,
      online_podcast: true,
    },
  },
];

const _LEGACY_PACK_BY_INDUSTRY: Record<string, string> = {
  tech_ai: 'ai-engineering',
  general: 'ai-engineering',
  management_consulting: 'management-consulting',
  consulting: 'management-consulting',
  finance_consulting: 'management-consulting',
  finance: 'management-consulting',
  product_design: 'management-consulting',
  product: 'management-consulting',
  marketing_sales: 'management-consulting',
  corporate_functions: 'management-consulting',
  law: 'management-consulting',
  design: 'management-consulting',
  healthcare_bio: 'management-consulting',
  medical: 'management-consulting',
  hardware_supply: 'management-consulting',
  public_education: 'management-consulting',
};

function normalizePackRecord(raw: unknown): DomainPackItem | null {
  if (!raw || typeof raw !== 'object') return null;
  const obj = raw as Record<string, unknown>;
  const id = typeof obj.id === 'string' ? obj.id.trim() : '';
  if (!id) return null;
  const fallback = FALLBACK_DOMAIN_PACKS.find((p) => p.id === id) ?? FALLBACK_DOMAIN_PACKS[0];
  const rawCaps =
    obj.ui_capabilities && typeof obj.ui_capabilities === 'object'
      ? (obj.ui_capabilities as Record<string, unknown>)
      : {};
  const rawTracks = Array.isArray(obj.tracks) ? obj.tracks : fallback.tracks;
  const tracks: PackTrackItem[] = rawTracks
    .filter((t): t is Record<string, unknown> => Boolean(t && typeof t === 'object'))
    .map((t) => {
      const tZh = typeof t.name_zh === 'string' && t.name_zh.trim()
        ? t.name_zh.trim()
        : typeof t.zh_name === 'string' && t.zh_name.trim()
          ? t.zh_name.trim()
          : undefined;
      const tEn = typeof t.name_en === 'string' && t.name_en.trim()
        ? t.name_en.trim()
        : typeof t.en_name === 'string' && t.en_name.trim()
          ? t.en_name.trim()
          : undefined;
      const tDesc = typeof t.description_zh === 'string' && t.description_zh.trim()
        ? t.description_zh.trim()
        : typeof t.description === 'string'
          ? t.description
          : undefined;
      return {
        id: String(t.id || ''),
        name: String(tZh || t.name || t.id || ''),
        zh_name: tZh,
        en_name: tEn,
        description: tDesc,
        focus_directions: Array.isArray(t.focus_directions)
          ? t.focus_directions.filter((x): x is string => typeof x === 'string')
          : undefined,
      };
    })
    .filter((t) => Boolean(t.id));

  const apiZhName =
    typeof obj.name_zh === 'string' && obj.name_zh.trim()
      ? obj.name_zh.trim()
      : typeof obj.zh_name === 'string' && obj.zh_name.trim()
        ? obj.zh_name.trim()
        : '';
  const apiEnName =
    typeof obj.name_en === 'string' && obj.name_en.trim()
      ? obj.name_en.trim()
      : typeof obj.en_name === 'string' && obj.en_name.trim()
        ? obj.en_name.trim()
        : '';
  const apiDescZh =
    typeof obj.description_zh === 'string' && obj.description_zh.trim()
      ? obj.description_zh.trim()
      : typeof obj.zh_desc === 'string' && obj.zh_desc.trim()
        ? obj.zh_desc.trim()
        : typeof obj.description === 'string'
          ? obj.description
          : '';
  const apiDescEn =
    typeof obj.description_en === 'string' && obj.description_en.trim()
      ? obj.description_en.trim()
      : typeof obj.en_desc === 'string' && obj.en_desc.trim()
        ? obj.en_desc.trim()
        : '';
  const apiName = typeof obj.name === 'string' && obj.name.trim() ? obj.name.trim() : apiZhName;
  return {
    ...fallback,
    id,
    name: apiName || fallback.name,
    zh_name: apiZhName || apiName || fallback.zh_name,
    en_name: apiEnName || fallback.en_name,
    description: apiDescZh || fallback.description,
    zh_desc: apiDescZh || fallback.zh_desc,
    en_desc: apiDescEn || fallback.en_desc,
    industry_key:
      typeof obj.industry_key === 'string' && obj.industry_key.trim()
        ? obj.industry_key.trim()
        : fallback.industry_key,
    legacy_industry_aliases: Array.isArray(obj.legacy_industry_aliases)
      ? obj.legacy_industry_aliases.filter((x): x is string => typeof x === 'string')
      : fallback.legacy_industry_aliases,
    default_practical_format:
      obj.default_practical_format === 'case_proposal' || obj.default_practical_format === 'code'
        ? obj.default_practical_format
        : fallback.default_practical_format,
    is_default: typeof obj.is_default === 'boolean' ? obj.is_default : fallback.is_default,
    tracks: tracks.length > 0 ? tracks : fallback.tracks,
    workflows: Array.isArray(obj.workflows)
      ? obj.workflows.filter((x): x is string => typeof x === 'string')
      : fallback.workflows,
    pack_skills: Array.isArray(obj.pack_skills)
      ? obj.pack_skills.filter((x): x is string => typeof x === 'string')
      : fallback.pack_skills,
    project_dimensions: Array.isArray(obj.project_dimensions)
      ? obj.project_dimensions.filter((x): x is string => typeof x === 'string')
      : fallback.project_dimensions,
    ui_capabilities: {
      code_ide:
        typeof rawCaps.code_ide === 'boolean' ? rawCaps.code_ide : fallback.ui_capabilities.code_ide,
      repo_scan:
        typeof rawCaps.repo_scan === 'boolean' ? rawCaps.repo_scan : fallback.ui_capabilities.repo_scan,
      docker_sandbox:
        typeof rawCaps.docker_sandbox === 'boolean'
          ? rawCaps.docker_sandbox
          : fallback.ui_capabilities.docker_sandbox,
      sandbox:
        typeof rawCaps.sandbox === 'boolean' ? rawCaps.sandbox : fallback.ui_capabilities.sandbox,
      case_exhibit:
        typeof rawCaps.case_exhibit === 'boolean'
          ? rawCaps.case_exhibit
          : fallback.ui_capabilities.case_exhibit,
      pptx_redaction:
        typeof rawCaps.pptx_redaction === 'boolean'
          ? rawCaps.pptx_redaction
          : fallback.ui_capabilities.pptx_redaction,
      voice_asr:
        typeof rawCaps.voice_asr === 'boolean' ? rawCaps.voice_asr : fallback.ui_capabilities.voice_asr,
      online_podcast:
        typeof rawCaps.online_podcast === 'boolean'
          ? rawCaps.online_podcast
          : fallback.ui_capabilities.online_podcast,
    },
  };
}

export function normalizePackCatalogResponse(payload: unknown): PacksCatalogResult {
  const rawList = Array.isArray(payload)
    ? payload
    : payload && typeof payload === 'object'
      ? (payload as Record<string, unknown>).items ??
        (payload as Record<string, unknown>).packs ??
        []
      : [];
  const parsed = Array.isArray(rawList)
    ? rawList.map(normalizePackRecord).filter((p): p is DomainPackItem => p !== null)
    : [];
  const obj = payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : null;
  const activePackId =
    obj && typeof obj.active_pack_id === 'string' && obj.active_pack_id.trim()
      ? obj.active_pack_id.trim()
      : obj && typeof obj.activePackId === 'string' && obj.activePackId.trim()
        ? obj.activePackId.trim()
        : null;
  if (parsed.length === 0) {
    return {
      packs: [...FALLBACK_DOMAIN_PACKS],
      activePackId,
      fromApi: false,
    };
  }
  return {
    packs: parsed,
    activePackId,
    fromApi: true,
  };
}

export async function fetchDomainPacksCatalog(): Promise<PacksCatalogResult> {
  try {
    const res = await localFetch('/packs', { cache: 'no-store' });
    if (!res.ok) {
      return { packs: [...FALLBACK_DOMAIN_PACKS], activePackId: null, fromApi: false };
    }
    const data = (await res.json()) as unknown;
    return normalizePackCatalogResponse(data);
  } catch {
    return { packs: [...FALLBACK_DOMAIN_PACKS], activePackId: null, fromApi: false };
  }
}

export function resolveActivePack(
  packs: ReadonlyArray<DomainPackItem>,
  opts: {
    packId?: string | null;
    activePackId?: string | null;
    industryKey?: string | null;
    showRepoConnector?: boolean | null;
  } = {},
): DomainPackItem {
  const list = packs.length > 0 ? packs : FALLBACK_DOMAIN_PACKS;
  for (const candidateId of [opts.packId, opts.activePackId]) {
    if (candidateId) {
      const hit = list.find((p) => p.id === candidateId);
      if (hit) return hit;
    }
  }
  const cleanInd = (opts.industryKey || '').trim().toLowerCase();
  if (cleanInd) {
    const mappedId = _LEGACY_PACK_BY_INDUSTRY[cleanInd];
    const hit =
      list.find((p) => p.industry_key === cleanInd) ??
      list.find((p) => p.legacy_industry_aliases?.includes(cleanInd)) ??
      (mappedId ? list.find((p) => p.id === mappedId) : undefined);
    if (hit) return hit;
  }
  if (opts.showRepoConnector === false) {
    const mc = list.find((p) => p.ui_capabilities.repo_scan === false || p.id === 'management-consulting');
    if (mc) return mc;
  }
  return list.find((p) => p.is_default) ?? list[0];
}
