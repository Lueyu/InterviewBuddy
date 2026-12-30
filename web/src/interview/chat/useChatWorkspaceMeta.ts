import { useEffect, useMemo } from "react";
import type { OnboardingStatePayload } from "../../api/auth";
import { api } from "../../api/client";
import { isLiveDevice } from "../../api/devices";
import type { PackSummary } from "../../api/packs";
import { useAppQuery } from "../../query/client";
import {
  chatHeroQuery,
  devicesListQuery,
  packsListQuery,
  queryKeys,
  settingsAuthoredSkillsQuery,
  STALE_TIMES,
} from "../../query/keys";
import { usePackCapabilities } from "../packCapabilities";
import {
  authoredSkillToBuiltinSpec,
  BUILTIN_SKILLS,
  mergeCoreAndPackSkills,
  packSkillToBuiltinSpec,
} from "./builtinSkills";
import {
  deriveHeroStageSummary,
  resolveActivePack,
  type HeroStageSummary,
} from "./chatWorkspaceHelpers";
import type { Session } from "./model";

export function useChatWorkspaceMeta({
  sessionId,
  session,
}: {
  sessionId?: number;
  session?: Session;
}) {
  const packsQuery = useAppQuery(packsListQuery());
  const chatOnboardQuery = useAppQuery({
    queryKey: queryKeys.onboardingState(),
    queryFn: ({ signal }) => api.get<OnboardingStatePayload>("/onboarding/state", signal),
    staleTime: STALE_TIMES.meta,
  });
  const heroQuery = useAppQuery({
    ...chatHeroQuery(),
    enabled: !sessionId,
  });
  const authoredSkillsQuery = useAppQuery(settingsAuthoredSkillsQuery());
  const refetchAuthoredSkills = authoredSkillsQuery.refetch;

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onCtxChange = () => {
      void refetchAuthoredSkills();
    };
    window.addEventListener("interview-context-changed", onCtxChange);
    return () => window.removeEventListener("interview-context-changed", onCtxChange);
  }, [refetchAuthoredSkills]);

  const packCatalog: PackSummary[] = useMemo(
    () => (Array.isArray(packsQuery.data?.packs) ? packsQuery.data.packs : []),
    [packsQuery.data],
  );
  const defaultPackId = packsQuery.data?.default_pack_id || "ai-engineering";
  const heroWs = heroQuery.data?.dash?.workspace;
  const onboardWs = chatOnboardQuery.data?.workspace;
  const workspacePackHint: { packId?: string; industryKey?: string } = {
    packId: (heroWs?.pack_id ?? onboardWs?.pack_id ?? undefined) || undefined,
    industryKey: (heroWs?.industry_key ?? onboardWs?.industry_key ?? undefined) || undefined,
  };
  const sessionPackIdRaw = (session?.context as Record<string, unknown> | undefined)
    ?.pinned_pack_id;
  const sessionPackId =
    typeof sessionPackIdRaw === "string" && sessionPackIdRaw ? sessionPackIdRaw : undefined;
  const activePack = resolveActivePack(
    packCatalog,
    sessionPackId ?? workspacePackHint.packId,
    workspacePackHint.industryKey,
    defaultPackId,
  );
  const availableSkills = useMemo(
    () =>
      mergeCoreAndPackSkills(
        BUILTIN_SKILLS,
        (activePack?.skills ?? []).map((ps) =>
          packSkillToBuiltinSpec({ ...ps, pack_id: activePack?.id }),
        ),
        (authoredSkillsQuery.data?.items ?? []).map((wsSkill) =>
          authoredSkillToBuiltinSpec(wsSkill),
        ),
      ),
    [activePack, authoredSkillsQuery.data?.items],
  );

  const heroStage: HeroStageSummary = useMemo(
    () => deriveHeroStageSummary(heroQuery.data),
    [heroQuery.data],
  );

  const caps = usePackCapabilities({
    onboarding: chatOnboardQuery.data,
    packId: sessionPackId ?? workspacePackHint.packId,
    industryKey: workspacePackHint.industryKey,
  });
  const repoScanAllowed = caps.canRepoScan;
  const devicesQuery = useAppQuery({
    ...devicesListQuery(),
    enabled: caps.hydrated && repoScanAllowed,
  });
  const liveDevices = useMemo(
    () => (repoScanAllowed ? (devicesQuery.data?.items ?? []).filter(isLiveDevice) : []),
    [devicesQuery.data?.items, repoScanAllowed],
  );
  const liveDeviceOnline = liveDevices.length > 0;

  return {
    onboardWs,
    availableSkills,
    heroStage,
    caps,
    repoScanAllowed,
    liveDevices,
    liveDeviceOnline,
  };
}
