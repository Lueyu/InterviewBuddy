import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  authApi,
  normalizePackCatalogResponse,
  resolveActivePack,
  type DomainPackItem,
} from "../../api/auth";
import type { SettingsOverview } from "../../api/clientTypes";
import { useAppQuery } from "../../query/client";
import { packsListQuery } from "../../query/keys";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { useOnboarding } from "../onboarding/OnboardingContext";
import { oppositeTrackRegisterPath, type ResolvedPackCapabilities } from "../packCapabilities";

type Label = (zh: string, en: string) => string;

export type CareerTrackCardProps = {
  overview?: SettingsOverview;
  caps: ResolvedPackCapabilities;
  english: boolean;
  label: Label;
  onPackChanged?: () => void | Promise<unknown>;
};

export function CareerTrackCard({
  overview,
  caps,
  english,
  label,
  onPackChanged,
}: CareerTrackCardProps) {
  const { state: onboardingState, refresh: refreshOnboarding } = useOnboarding();
  const canSwitchPack = caps.hydrated && !caps.isPackLocked;
  const packsQuery = useAppQuery({
    ...packsListQuery(),
    enabled: canSwitchPack,
  });
  const packCatalog = useMemo(
    () => normalizePackCatalogResponse(packsQuery.data),
    [packsQuery.data],
  );
  const [optimisticPackId, setOptimisticPackId] = useState<string | null>(null);
  const [switchingPack, setSwitchingPack] = useState(false);
  const [switchError, setSwitchError] = useState<ErrorLike>(null);

  const ovWs = overview?.workspace as Record<string, unknown> | undefined;
  const activePack = useMemo(
    () =>
      resolveActivePack(packCatalog.packs, {
        packId: optimisticPackId ?? caps.packId,
        activePackId: optimisticPackId ?? packCatalog.activePackId,
        industryKey:
          (typeof ovWs?.industry_key === "string" ? ovWs.industry_key : null) ??
          onboardingState?.workspace?.industry_key ??
          null,
        showRepoConnector: onboardingState?.workspace?.show_repo_connector ?? null,
      }),
    [
      caps.packId,
      onboardingState?.workspace?.industry_key,
      onboardingState?.workspace?.show_repo_connector,
      optimisticPackId,
      ovWs?.industry_key,
      packCatalog.activePackId,
      packCatalog.packs,
    ],
  );

  const selectablePacks = useMemo(
    () =>
      packCatalog.packs.filter(
        (pack) =>
          pack.id === "ai-engineering" ||
          pack.id === "management-consulting" ||
          pack.id === activePack.id,
      ),
    [activePack.id, packCatalog.packs],
  );

  const effectivePackId = optimisticPackId ?? caps.packId;
  const displayTrackName = caps.isPackLocked
    ? english
      ? caps.packNameEn
      : caps.packNameZh
    : english
      ? activePack.en_name || activePack.name || caps.packNameEn
      : activePack.zh_name || activePack.name || caps.packNameZh;

  async function handleSelectPack(pack: DomainPackItem) {
    if (!canSwitchPack || switchingPack || pack.id === activePack.id) return;
    setSwitchError(null);
    setOptimisticPackId(pack.id);
    setSwitchingPack(true);
    try {
      const firstTrack = pack.tracks[0];
      const defaultRole = english
        ? firstTrack?.en_name || firstTrack?.name || pack.en_name || pack.name
        : firstTrack?.zh_name || firstTrack?.name || pack.zh_name || pack.name;
      const defaultFocus = firstTrack?.focus_directions?.slice(0, 4);
      await authApi.patchOnboarding({
        action: "save_profile",
        industry_key: pack.industry_key,
        pack_id: pack.id,
        track_id: firstTrack?.id,
        target_role: defaultRole,
        target_level:
          overview?.workspace?.target_level ||
          onboardingState?.workspace?.target_level ||
          "senior_3_5",
        ...(defaultFocus && defaultFocus.length > 0 ? { focus_domains: defaultFocus } : {}),
      });
      window.dispatchEvent(
        new CustomEvent("interview-pack-changed", { detail: { packId: pack.id } }),
      );
      window.dispatchEvent(new Event("interview-context-changed"));
      await Promise.all([refreshOnboarding(), Promise.resolve(onPackChanged?.())]);
      setOptimisticPackId(null);
    } catch (err) {
      setOptimisticPackId(null);
      setSwitchError(err instanceof Error ? err : String(err));
      void refreshOnboarding();
      void packsQuery.refetch();
      void onPackChanged?.();
    } finally {
      setSwitchingPack(false);
    }
  }

  return (
    <section className="ia-settings-card" data-section="career-binding">
      <header className="ia-settings-card-head">
        <span className="ia-settings-icon" aria-hidden="true">
          <Icon name="target" size={18} />
        </span>
        <div className="ia-settings-card-title">
          <div className="ia-settings-card-title-row">
            <h2>{label("当前账号求职方向", "Account Career Track")}</h2>
            <span className="ib-v5-prov-badge is-rubric" data-testid="settings-career-binding-badge">
              {caps.isPackLocked
                ? label(`已绑定 · ${displayTrackName}`, `Bound · ${displayTrackName}`)
                : displayTrackName}
            </span>
          </div>
          <p>{label(caps.packBinding.message_zh, caps.packBinding.message_en)}</p>
        </div>
        <div className="ia-settings-card-actions">
          <Link
            to={oppositeTrackRegisterPath(effectivePackId)}
            className="ia-secondary"
            data-testid="settings-switch-track-btn"
          >
            {label("换方向？新建账号 →", "Switch track? New account →")}
          </Link>
        </div>
      </header>

      <div data-testid="settings-career-binding-card" className="ia-career-binding-body">
        {canSwitchPack && (
          <div
            className="ia-career-pack-options"
            role="radiogroup"
            data-testid="settings-pack-switcher"
            aria-label={label("选择求职方向", "Choose career track")}
          >
            {selectablePacks.map((pack) => {
              const selected = pack.id === activePack.id;
              const capTag = pack.ui_capabilities.case_exhibit
                ? label("商业案例 · 市场估算 · PEI", "Cases · Market Sizing · PEI")
                : label("系统设计 · 代码实战 · 项目深挖", "Systems · Coding · Project Grill");
              return (
                <button
                  key={pack.id}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  disabled={switchingPack}
                  data-testid={`settings-pack-option-${pack.id}`}
                  className={`ia-career-pack-option${selected ? " is-selected" : ""}`}
                  onClick={() => void handleSelectPack(pack)}
                >
                  <span className="ia-career-pack-option-title">
                    <strong>{english ? pack.en_name || pack.name : pack.zh_name || pack.name}</strong>
                    {selected && <Icon name="check" size={14} />}
                  </span>
                  <small>{capTag}</small>
                </button>
              );
            })}
          </div>
        )}
        {switchError && <ErrorNotice error={switchError} compact />}
        <p className="ia-diag-muted">
          {label(
            "独立题库、能力画像与长期记忆按账号隔离，互不干扰。",
            "Question bank, competency dossier, and long-term memory stay cleanly isolated per account.",
          )}
        </p>
      </div>
    </section>
  );
}
