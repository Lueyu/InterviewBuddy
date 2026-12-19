import { useMemo } from "react";
import type { OnboardingStatePayload, PackBindingState, PackUiCapabilities } from "../api/auth";
import type { SettingsOverview } from "../api/clientTypes";
import { useOptionalQueryClient } from "../query/client";
import { queryKeys } from "../query/keys";
import { useOnboarding } from "./onboarding/OnboardingContext";

export const AI_ENGINEERING_PACK_ID = "ai-engineering";
export const CONSULTING_PACK_ID = "management-consulting";

export function oppositeTrackRegisterPath(packId?: string | null): string {
  const target = packId === CONSULTING_PACK_ID ? AI_ENGINEERING_PACK_ID : CONSULTING_PACK_ID;
  return `/register?switch_track=1&pack=${target}`;
}

const CONSULTING_ALIASES = new Set([
  "management_consulting", "consulting", "finance_consulting", "finance",
  "product_design", "product", "marketing_sales", "corporate_functions",
  "law", "design", "healthcare_bio", "medical", "hardware_supply", "public_education",
]);

const FALLBACK_CAPS: Record<string, PackUiCapabilities> = {
  [AI_ENGINEERING_PACK_ID]: {
    code_ide: true, repo_scan: true, docker_sandbox: true, sandbox: true,
    case_exhibit: false, pptx_redaction: false, voice_asr: true, online_podcast: true,
  },
  [CONSULTING_PACK_ID]: {
    code_ide: false, repo_scan: false, docker_sandbox: false, sandbox: false,
    case_exhibit: true, pptx_redaction: true, voice_asr: true, online_podcast: true,
  },
};

const FALLBACK_NAMES: Record<string, { zh: string; en: string }> = {
  [AI_ENGINEERING_PACK_ID]: { zh: "互联网技术 / AI 工程", en: "Tech & AI Engineering" },
  [CONSULTING_PACK_ID]: { zh: "管理咨询", en: "Management Consulting" },
};

export interface PackCapabilitySource {
  onboarding?: OnboardingStatePayload | null;
  overview?: SettingsOverview | null;
  packId?: string | null;
  industryKey?: string | null;
  uiCapabilities?: Partial<PackUiCapabilities> | null;
  packBinding?: PackBindingState | null;
  showRepoConnector?: boolean | null;
}

export interface ResolvedPackCapabilities {
  hydrated: boolean;
  packId: string;
  packNameZh: string;
  packNameEn: string;
  isConsulting: boolean;
  isAiEngineering: boolean;
  canCodeIde: boolean;
  canRepoScan: boolean;
  canSandbox: boolean;
  canCaseExhibit: boolean;
  canPptxRedaction: boolean;
  canVoiceAsr: boolean;
  canOnlinePodcast: boolean;
  isPackLocked: boolean;
  packBinding: PackBindingState;
  rawCapabilities: PackUiCapabilities;
}

function inferPackId(s?: PackCapabilitySource): string {
  const direct =
    s?.packBinding?.pack_id ?? s?.overview?.pack_binding?.pack_id ??
    s?.onboarding?.pack_binding?.pack_id ?? s?.onboarding?.workspace?.pack_binding?.pack_id ??
    s?.packId ?? s?.onboarding?.workspace?.pack_id ?? s?.overview?.workspace?.pack_id;
  if (direct?.trim()) return direct.trim();

  const ind = (s?.industryKey ?? s?.onboarding?.workspace?.industry_key ?? s?.overview?.workspace?.industry_key ?? "")
    .trim().toLowerCase();
  if (ind && CONSULTING_ALIASES.has(ind)) return CONSULTING_PACK_ID;

  if ((s?.showRepoConnector ?? s?.onboarding?.workspace?.show_repo_connector) === false) {
    return CONSULTING_PACK_ID;
  }
  return AI_ENGINEERING_PACK_ID;
}

function defaultBinding(packId: string): PackBindingState {
  const meta = FALLBACK_NAMES[packId] ?? { zh: packId, en: packId };
  return {
    pack_id: packId, pack_name_zh: meta.zh, pack_name_en: meta.en,
    locked: false, locked_at: null, can_switch: true, recommended_action: null,
    message_zh: `当前已选择「${meta.zh}」，完成初始化配置或开始首次练习/考试后将自动锁定职业方向。`,
    message_en: `Currently selected: ${meta.en}. Binding locks once setup completes or you start your first practice.`,
  };
}

export function resolvePackCapabilities(source?: PackCapabilitySource): ResolvedPackCapabilities {
  const packId = inferPackId(source);
  const d = FALLBACK_CAPS[packId] ?? FALLBACK_CAPS[AI_ENGINEERING_PACK_ID];
  const inc =
    source?.uiCapabilities ?? source?.overview?.ui_capabilities ??
    source?.onboarding?.ui_capabilities ?? source?.onboarding?.workspace?.ui_capabilities ?? null;
  const rawCapabilities: PackUiCapabilities = {
    code_ide: typeof inc?.code_ide === "boolean" ? inc.code_ide : d.code_ide,
    repo_scan: typeof inc?.repo_scan === "boolean" ? inc.repo_scan : d.repo_scan,
    docker_sandbox: typeof inc?.docker_sandbox === "boolean" ? inc.docker_sandbox : d.docker_sandbox,
    sandbox: typeof inc?.sandbox === "boolean" ? inc.sandbox : typeof inc?.docker_sandbox === "boolean" ? inc.docker_sandbox : (d.sandbox ?? d.docker_sandbox),
    case_exhibit: typeof inc?.case_exhibit === "boolean" ? inc.case_exhibit : d.case_exhibit,
    pptx_redaction: typeof inc?.pptx_redaction === "boolean" ? inc.pptx_redaction : d.pptx_redaction,
    voice_asr: typeof inc?.voice_asr === "boolean" ? inc.voice_asr : d.voice_asr,
    online_podcast: typeof inc?.online_podcast === "boolean" ? inc.online_podcast : d.online_podcast,
  };
  const binding =
    source?.packBinding ?? source?.overview?.pack_binding ??
    source?.onboarding?.pack_binding ?? source?.onboarding?.workspace?.pack_binding ?? defaultBinding(packId);
  const meta = FALLBACK_NAMES[packId] ?? { zh: packId, en: packId };
  const canRepoScan = Boolean(rawCapabilities.repo_scan);
  const canCodeIde = Boolean(rawCapabilities.code_ide);
  return {
    hydrated: true, packId,
    packNameZh: binding.pack_name_zh || meta.zh, packNameEn: binding.pack_name_en || meta.en,
    isConsulting: !canRepoScan && (Boolean(rawCapabilities.case_exhibit) || packId === CONSULTING_PACK_ID),
    isAiEngineering: canRepoScan && canCodeIde,
    canCodeIde, canRepoScan,
    canSandbox: Boolean(rawCapabilities.sandbox ?? rawCapabilities.docker_sandbox),
    canCaseExhibit: Boolean(rawCapabilities.case_exhibit),
    canPptxRedaction: Boolean(rawCapabilities.pptx_redaction),
    canVoiceAsr: rawCapabilities.voice_asr !== false,
    canOnlinePodcast: rawCapabilities.online_podcast !== false,
    isPackLocked: Boolean(binding.locked), packBinding: binding, rawCapabilities,
  };
}

export function usePackCapabilities(override?: PackCapabilitySource): ResolvedPackCapabilities {
  const { provided: onboardingProvided, state: onboardingState } = useOnboarding();
  const queryClient = useOptionalQueryClient();
  const cachedOverview = queryClient?.getQueryData<SettingsOverview>(queryKeys.settingsOverview());
  const onboarding = override?.onboarding ?? onboardingState;
  const overview = override?.overview ?? cachedOverview;
  const { packId, industryKey, uiCapabilities, packBinding, showRepoConnector } = override ?? {};
  const hasWorkspaceSignal = Boolean(
    onboarding?.workspace || onboarding?.pack_binding || onboarding?.ui_capabilities ||
    overview?.pack_binding || overview?.ui_capabilities || overview?.workspace?.pack_id || overview?.workspace?.industry_key ||
    packId || industryKey || uiCapabilities || packBinding || typeof showRepoConnector === "boolean",
  );
  const hydrated = hasWorkspaceSignal || !onboardingProvided;
  return useMemo(
    () => ({ ...resolvePackCapabilities({ onboarding, overview, packId, industryKey, uiCapabilities, packBinding, showRepoConnector }), hydrated }),
    [hydrated, onboarding, overview, packId, industryKey, uiCapabilities, packBinding, showRepoConnector],
  );
}
