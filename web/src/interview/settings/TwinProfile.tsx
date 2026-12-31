import { useContext, useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import { Link, useInRouterContext, useNavigate, useSearchParams } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { WorkspaceSessionContext } from "../auth/AuthGate";
import { useLocale } from "../../i18n";
import {
  invalidateTwinAndLibrary,
  useAppQuery,
  useOptionalQueryClient,
} from "../../query/client";
import { memoryListQuery, queryKeys, twinProfileQuery } from "../../query/keys";
import type { JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import { SkeletonCard, SkeletonRows } from "../kit/MotionFeedback";
import { TwinCompassDoodle } from "../kit/ConsoleArtwork";
import { DegradedNoLlmBanner, humanizeInlineTokens } from "../kit/EditorialProvenance";
import { uploadProjectMaterial } from "../kit/safeMaterialUpload";
import { useIsMobile } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import { TwinMemoryTab } from "./TwinMemoryTab";
import { TwinOverviewTab } from "./TwinOverviewTab";
import { TwinProjectsTab } from "./TwinProjectsTab";
import { TwinResumeIntakeDrawer, type IntakeMode } from "./TwinResumeIntakeDrawer";
import {
  resolvePackDisplayLabel,
  type MemoryListResponse,
  type ResumeCommitResponse,
  type TwinProfileData,
  type TwinSpokenNarratives,
  type TwinTabId,
} from "./twinTypes";
import "../voice/voice.css";

export type {
  TwinProfileData,
  TwinSpokenNarratives,
  TwinTabId,
} from "./twinTypes";

interface IntakePreview {
  degraded_reason?: string | null;
  generation_mode?: string;
  degraded?: boolean;
  reverse_questions?: { question: string }[];
  quick_mock_questions?: { question: string }[];
}

interface TwinProfileProps {
  initialProfile?: TwinProfileData;
  initialNarratives?: TwinSpokenNarratives | null;
  initialMemory?: MemoryListResponse | null;
  initialTab?: TwinTabId;
  language?: "zh-CN" | "en";
  onColdStart?: () => void | Promise<void>;
  onStartVoiceMock?: (durationMinutes: 15 | 30 | 45) => void;
}

function TwinNavigateRegistrar({
  navRef,
  onTabParam,
}: {
  navRef: MutableRefObject<((to: string) => void) | null>;
  onTabParam: (tab: TwinTabId) => void;
}) {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  navRef.current = navigate;
  const tabParam = searchParams.get("tab");
  useEffect(() => {
    if (tabParam === "overview" || tabParam === "memory" || tabParam === "projects") {
      onTabParam(tabParam);
    }
  }, [tabParam, onTabParam]);
  return null;
}

export function TwinProfile({
  initialProfile,
  initialNarratives = null,
  initialMemory = null,
  initialTab = "overview",
  language,
  onColdStart,
  onStartVoiceMock,
}: TwinProfileProps) {
  const ctxLocale = useLocale();
  const inRouter = useInRouterContext();
  const navRef = useRef<((to: string) => void) | null>(null);
  const mqMobile = useIsMobile();
  const isStrictMobile =
    mqMobile ||
    (typeof window !== "undefined" &&
      typeof window.innerWidth === "number" &&
      window.innerWidth > 0 &&
      window.innerWidth <= 768);
  const isEn = (language || (ctxLocale === "en" ? "en" : "zh-CN")) === "en";

  const queryClient = useOptionalQueryClient();
  const profileQuery = useAppQuery({
    ...twinProfileQuery(),
    enabled: !initialProfile,
  });
  const memoryQuery = useAppQuery({
    ...memoryListQuery(),
    enabled: !initialMemory && !initialProfile,
  });

  const [activeTab, setActiveTab] = useState<TwinTabId>(initialTab);
  const profile = initialProfile || profileQuery.data || null;
  const memoryData = initialMemory || memoryQuery.data || null;
  const caps = usePackCapabilities({ packId: profile?.pack_id });

  const [narrativesOverride, setNarrativesOverride] = useState<TwinSpokenNarratives | null>(
    initialNarratives || null,
  );
  const [jdOverride, setJdOverride] = useState<JdBattlegroundCardData | null>(null);
  const [sprintOverride, setSprintOverride] = useState<TwinProfileData["sprint_timeline"]>(null);
  const narratives = narrativesOverride || profile?.narratives || null;
  const jdBattleground = jdOverride || profile?.jd_battleground || null;
  const handleJdBattlegroundChange = (next: JdBattlegroundCardData | null) => {
    setJdOverride(next);
    if (queryClient && next) {
      queryClient.setQueryData<TwinProfileData>(queryKeys.twinProfile(), (prev) =>
        prev ? { ...prev, jd_battleground: next } : prev,
      );
      void queryClient.invalidateQueries({ queryKey: queryKeys.chatHero() }, { cancelRefetch: false });
    }
  };

  const [explainDraft, setExplainDraft] = useState(
    (profile?.agent_md?.explain_style || []).join("\n"),
  );
  const syncedExplainRef = useRef<string | null>(
    profile?.agent_md?.explain_style ? profile.agent_md.explain_style.join("\n") : null,
  );
  const [lastAuditId, setLastAuditId] = useState<number | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const queryError =
    !initialProfile && profileQuery.error
      ? (() => {
          const detail = normalizeError(profileQuery.error).message;
          return isEn
            ? `Failed to load prep dossier${detail ? `: ${detail}` : "."}`
            : `加载数字分身档案失败${detail ? `：${detail}` : "。"}`;
        })()
      : null;
  const errorMsg = actionError ?? queryError;
  const setErrorMsg = setActionError;
  const wsSession = useContext(WorkspaceSessionContext);
  const isDemo = Boolean(wsSession.demoReadonly || wsSession.activeWorkspace === "demo");
  const [uploadingDirect, setUploadingDirect] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const [intake, setIntake] = useState<IntakePreview | null>(null);
  const [intakeDrawerOpen, setIntakeDrawerOpen] = useState(false);
  const [intakeDrawerMode, setIntakeDrawerMode] = useState<IntakeMode>("resume");
  const [ignitionReceipt, setIgnitionReceipt] = useState<ResumeCommitResponse | null>(null);
  const directFileInputRef = useRef<HTMLInputElement | null>(null);
  const notifyContextChanged = () => {
    if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
      window.dispatchEvent(new Event("interview-context-changed"));
    }
  };
  const openIntakeDrawer = (mode: IntakeMode = "resume") => {
    setIntakeDrawerMode(mode);
    setIntakeDrawerOpen(true);
  };

  useEffect(() => {
    const incoming = profile?.agent_md?.explain_style;
    if (!incoming) return;
    const joined = incoming.join("\n");
    if (syncedExplainRef.current !== joined) {
      syncedExplainRef.current = joined;
      setExplainDraft(joined);
    }
  }, [profile?.agent_md?.explain_style]);

  async function refreshProfile() {
    try {
      const res = await profileQuery.refetch({ cancelRefetch: false });
      const data = res.data;
      if (res.error) throw res.error;
      if (data) {
        if (data.narratives) setNarrativesOverride(data.narratives);
        if (data.jd_battleground) setJdOverride(data.jd_battleground);
        if (data.sprint_timeline) setSprintOverride(data.sprint_timeline);
        setExplainDraft((data.agent_md?.explain_style || []).join("\n"));
        setActionError(null);
      }
    } catch (err) {
      const detail = normalizeError(err).message;
      setActionError(
        isEn
          ? `Failed to load prep dossier${detail ? `: ${detail}` : "."}`
          : `加载数字分身档案失败${detail ? `：${detail}` : "。"}`,
      );
    }
  }

  async function refreshMemory() {
    try {
      await memoryQuery.refetch({ cancelRefetch: false });
    } catch {
      /* Memory store unavailable; keep graceful fallback to profile facts */
    }
  }

  async function refreshAll() {
    if (queryClient) {
      invalidateTwinAndLibrary(queryClient);
      return;
    }
    await Promise.all([refreshProfile(), refreshMemory()]);
  }

  async function handleDirectFileSelected(files: FileList | null) {
    const file = files?.[0];
    if (!file || uploadingDirect) return;
    setUploadingDirect(true);
    setIntake(null);
    setStatusMsg(null);
    setErrorMsg(null);
    try {
      await uploadProjectMaterial(file, { sourcePlatform: "resume" });
      setStatusMsg(isEn ? `Imported "${file.name}" directly into your prep dossier.` : `已直接解析并导入「${file.name}」至备战档案。`);
      notifyContextChanged();
      await refreshAll();
    } catch (err) {
      const detail = normalizeError(err).message || (isEn ? "Request failed." : "请求失败");
      setErrorMsg(isEn ? `Material import failed (not saved): ${detail}` : `资料导入失败（未保存）：${detail}`);
    } finally {
      setUploadingDirect(false);
      if (directFileInputRef.current) directFileInputRef.current.value = "";
    }
  }

  const [savingExplainStyle, setSavingExplainStyle] = useState(false);
  const [undoingAgentMd, setUndoingAgentMd] = useState(false);
  const [dismissingHabitId, setDismissingHabitId] = useState<number | null>(null);

  const effectiveOnStartVoiceMock =
    onStartVoiceMock ??
    ((mins: 15 | 30 | 45) => {
      const target = `/exam?voice=1&minutes=${mins}`;
      if (navRef.current) {
        navRef.current(target);
      } else if (typeof window !== "undefined") {
        window.location.assign(target);
      }
    });

  async function handleDismissHabit(memoryId: number) {
    if (dismissingHabitId !== null) return;
    setDismissingHabitId(memoryId);
    try {
      await api.post(`/twin/habits/${memoryId}/dismiss`, {});
      setStatusMsg(isEn ? "Habit marked inaccurate." : "已标记该习惯观察不准。");
      await refreshProfile();
    } catch {
      setErrorMsg(isEn ? "Failed to dismiss habit." : "标记习惯失败或被策略拦截。");
    } finally {
      setDismissingHabitId(null);
    }
  }

  async function handleSaveExplainStyle() {
    if (savingExplainStyle || undoingAgentMd) return;
    const items = explainDraft
      .split(/\n|；|;/)
      .map((s) => s.trim())
      .filter(Boolean);
    setSavingExplainStyle(true);
    try {
      const body = await api.put<{ audit_id?: number }>("/twin/agent-md", {
        explain_items: items,
        mode: "replace",
      });
      setLastAuditId(body.audit_id || null);
      setStatusMsg(
        isEn ? "Updated coaching explain style." : "已更新讲解风格（支持撤销）。",
      );
      await refreshProfile();
    } catch {
      setErrorMsg(
        isEn
          ? "Rejected (secret or policy restriction)."
          : "拒绝写入（触发密钥或安全策略检查）。",
      );
    } finally {
      setSavingExplainStyle(false);
    }
  }

  async function handleUndoAgentMd() {
    if (!lastAuditId || undoingAgentMd || savingExplainStyle) return;
    setUndoingAgentMd(true);
    try {
      await api.post("/twin/agent-md/undo", { audit_id: lastAuditId });
      setLastAuditId(null);
      setStatusMsg(isEn ? "Reverted coaching style change." : "已撤销上一次修改。");
      await refreshProfile();
    } catch {
      setErrorMsg(isEn ? "Failed to undo change." : "撤销上一次修改失败。");
    } finally {
      setUndoingAgentMd(false);
    }
  }

  async function handleColdStart() {
    if (preparing) return;
    setPreparing(true);
    setStatusMsg(null);
    setErrorMsg(null);
    setIntake(null);
    try {
      if (onColdStart) {
        await onColdStart();
        return;
      }
      const result = await api.post<IntakePreview>("/twin/cold-start", {});
      if (!result?.reverse_questions?.length && !result?.quick_mock_questions?.length) {
        setErrorMsg(isEn ? "No questions returned. Check your project details." : "未返回问题，请检查项目资料。");
        return;
      }
      setIntake(result);
      await refreshAll();
    } catch (error) {
      const detail = normalizeError(error).message;
      setErrorMsg(detail || (isEn ? "Could not prepare questions." : "未能整理项目问题，请稍后重试。"));
    } finally {
      setPreparing(false);
    }
  }

  const effectiveNarratives: TwinSpokenNarratives = useMemo(() => {
    if (narratives) {
      return {
        ...narratives,
        pitch_1m: narratives.pitch_1m || narratives.one_min?.script || "",
        narrative_3m: narratives.narrative_3m || narratives.three_min?.script || "",
        deep_dive_10m: narratives.deep_dive_10m || narratives.ten_min?.script || "",
        evidence_refs:
          narratives.evidence_refs ||
          narratives.one_min?.evidence_refs ||
          narratives.three_min?.evidence_refs ||
          narratives.ten_min?.evidence_refs ||
          [],
      };
    }
    const firstChip = profile?.blocks?.project_chips?.[0];
    return {
      project_name: firstChip
        ? humanizeInlineTokens(firstChip.split(":")[0] || "", isEn)
        : isEn
          ? "Primary Project"
          : "核心代表作项目",
      pitch_1m: isEn ? "No narrative generated yet." : "尚未生成口述稿。",
      narrative_3m: isEn ? "No narrative generated yet." : "尚未生成口述稿。",
      deep_dive_10m: isEn ? "No narrative generated yet." : "尚未生成口述稿。",
      evidence_refs: [],
    };
  }, [isEn, narratives, profile]);

  const domains = profile?.competency_domains ?? [];
  const dueRetests = profile?.due_retests ?? [];
  const dueNowCount = dueRetests.filter((r) => r.is_due).length;
  const coveredDomainsCount = domains.filter((d) => (d.independent_count ?? 0) > 0).length;

  const memoryItems = memoryData?.items ?? [];
  const pendingCandidates =
    memoryData?.pending_candidates ?? memoryItems.filter((m) => m.status === "CANDIDATE");
  const autoNoiseCount = Math.max(
    memoryData?.auto_generated_count ?? 0,
    memoryData?.legacy_noise_count ?? 0,
    memoryItems.filter(
      (m) =>
        m.status !== "DISMISSED" &&
        m.status !== "SUPERSEDED" &&
        (m.is_auto_generated || m.is_legacy_noise),
    ).length,
  );
  const memoryBadgeActive = autoNoiseCount > 0 || pendingCandidates.length > 0;

  const packLabel = resolvePackDisplayLabel(profile, isEn);
  const heroTitle = packLabel
    ? isEn
      ? `${packLabel} Prep Dossier`
      : `${packLabel} 备战档案`
    : isEn
      ? "Prep Dossier"
      : "备战档案";

  const subtitleParts: string[] = [];
  const firstFocus = profile?.blocks?.target_focus?.[0]
    ? humanizeInlineTokens(profile.blocks.target_focus[0], isEn)
    : "";
  if (firstFocus) subtitleParts.push(firstFocus);
  subtitleParts.push(
    isEn ? `${dueNowCount} due retests today` : `今日到期复测 ${dueNowCount} 项`,
  );
  if (domains.length > 0) {
    subtitleParts.push(
      isEn
        ? `Independent evidence ${coveredDomainsCount}/${domains.length} domains`
        : `独立证据覆盖 ${coveredDomainsCount} / ${domains.length} 能力域`,
    );
  }
  if (profile?.resume_dossier) {
    const pCount = profile.projects?.length ?? profile.resume_dossier.projects?.length ?? 0;
    subtitleParts.push(
      isEn ? `Resume synced (${pCount} projects)` : `简历已建档（${pCount} 个项目）`,
    );
  }

  const isDegraded =
    profile?.generation_mode === "degraded_no_llm" ||
    profile?.degraded === true ||
    effectiveNarratives.generation_mode === "degraded_no_llm" ||
    effectiveNarratives.degraded === true;

  const isColdLoading = !initialProfile && !profile && profileQuery.isPending && !errorMsg;
  if (isColdLoading) {
    return (
      <div
        className="ia-twin-profile ib-v5-page ib-v5-twin-rail"
        data-testid="hub-twin-profile"
        aria-busy="true"
      >
        <div
          className="cp-skeleton-stage"
          role="status"
          aria-busy="true"
          aria-label={isEn ? "Loading prep dossier…" : "正在加载备战档案…"}
        >
          <div className="cp-skeleton-block cp-skeleton-hero-title" aria-hidden="true" />
          <div className="cp-skeleton-line" style={{ width: "52%" }} aria-hidden="true" />
          <div style={{ display: "flex", gap: 8 }} aria-hidden="true">
            <div className="cp-skeleton-block cp-skeleton-top-pill" />
            <div className="cp-skeleton-block cp-skeleton-top-pill" />
            <div className="cp-skeleton-block cp-skeleton-top-pill" />
          </div>
          <SkeletonCard lines={2} />
          <SkeletonRows
            rows={3}
            compact
            label={isEn ? "Loading competency rows…" : "正在加载能力与复测条目…"}
          />
        </div>
      </div>
    );
  }

  return (
    <div
      className="ia-twin-profile ib-v5-page ib-v5-twin-rail"
      data-testid="hub-twin-profile"
    >
      {inRouter ? <TwinNavigateRegistrar navRef={navRef} onTabParam={setActiveTab} /> : null}
      <input
        ref={directFileInputRef}
        type="file"
        hidden
        data-testid="twin-direct-upload-input"
        aria-label={caps.canRepoScan ? (isEn ? "Import resume, project, or notes" : "导入简历、项目文档或面经") : (isEn ? "Import resume, business case, or notes" : "导入简历、商业案例文档或面经")}
        accept={caps.canRepoScan ? ".md,.markdown,.txt,.pdf,.docx,.pptx,.zip" : ".md,.markdown,.txt,.pdf,.docx,.pptx"}
        onChange={(e) => void handleDirectFileSelected(e.target.files)}
      />
      {isDegraded ? (
        <DegradedNoLlmBanner
          generationMode="degraded_no_llm"
          degraded={true}
          degradedReason={effectiveNarratives.degraded_reason || profile?.degraded_reason || "NO_ACTIVE_LLM_CREDENTIALS"}
          testId="twin-degraded-no-llm-banner"
        />
      ) : null}

      <header className="ib-v5-twin-hero">
        <div className="ib-v5-twin-hero-left">
          <div className="ib-v5-twin-title-row">
            <h1 className="ib-v5-twin-title" data-testid="twin-hero-title">{heroTitle}</h1>
            <TwinCompassDoodle />
          </div>
          <p className="ib-v5-twin-sub" data-testid="twin-hero-sub">{subtitleParts.join(" · ")}</p>
        </div>

        <div className="ib-v5-twin-hero-actions">
          {profile?.needs_cold_start && (
            profile.has_active_project === false && !onColdStart ? (
              inRouter ? (
                <Link className="ib-v5-btn" to="/library/projects">{caps.canRepoScan ? (isEn ? "Add project" : "添加项目") : (isEn ? "Add case" : "添加案例经历")}</Link>
              ) : (
                <a className="ib-v5-btn" href="/library/projects">{caps.canRepoScan ? (isEn ? "Add project" : "添加项目") : (isEn ? "Add case" : "添加案例经历")}</a>
              )
            ) : (
              <button type="button" className="ib-v5-btn" data-testid="twin-cold-start-btn" onClick={() => void handleColdStart()} disabled={preparing || uploadingDirect}>
                {preparing ? (isEn ? "Preparing…" : "整理中…") : caps.canRepoScan ? (isEn ? "Project questions" : "整理项目追问") : (isEn ? "Case questions" : "整理案例追问")}
              </button>
            )
          )}
          {inRouter ? <Link to="/exam" className="ib-v5-btn ib-v5-twin-exam-btn">{isEn ? "Focused Exam" : "专项测评"}</Link> : <a href="/exam" className="ib-v5-btn ib-v5-twin-exam-btn">{isEn ? "Focused Exam" : "专项测评"}</a>}
          <button
            type="button"
            className="ib-v5-btn ib-v5-btn--primary ib-v5-twin-import-btn"
            data-testid="twin-header-import-btn"
            disabled={uploadingDirect || preparing}
            onClick={() => openIntakeDrawer("resume")}
          >
            {uploadingDirect ? (isEn ? "Importing…" : "解析中…") : isStrictMobile ? (isEn ? "Import" : "导入资料") : caps.canRepoScan ? (isEn ? "Import Resume / Docs" : "导入简历 / 项目 / 面经") : (isEn ? "Import Resume / Cases" : "导入简历 / 案例 / 面经")}
          </button>
        </div>
      </header>

      {/* Editorial Underline Sub-Tabs (Zero Box Borders) */}
      <nav
        className="ib-v5-twin-tabs"
        role="tablist"
        aria-label={isEn ? "Prep dossier sections" : "备战档案视图切换"}
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "overview"}
          className={`ib-v5-twin-tab${activeTab === "overview" ? " is-active" : ""}`}
          data-testid="twin-tab-overview"
          onClick={() => setActiveTab("overview")}
        >
          {isEn ? "Overview" : "备战总览"}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "memory"}
          className={`ib-v5-twin-tab${activeTab === "memory" ? " is-active" : ""}`}
          data-testid="twin-tab-memory"
          onClick={() => {
            setActiveTab("memory");
            if (!memoryData && !initialMemory) {
              void refreshMemory();
            }
          }}
        >
          <span>{isEn ? "Memory & Dossier" : isStrictMobile ? "记忆与档案" : "记忆与核心档案"}</span>
          {memoryBadgeActive ? (
            <span
              className="ib-v5-dot is-seal"
              data-testid="twin-tab-memory-dot"
              aria-label={isEn ? "Items need attention" : "有待处理记忆条目"}
            />
          ) : null}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "projects"}
          className={`ib-v5-twin-tab${activeTab === "projects" ? " is-active" : ""}`}
          data-testid="twin-tab-projects"
          onClick={() => setActiveTab("projects")}
        >
          {caps.canRepoScan
            ? isEn ? "Resume & Projects" : "简历与项目"
            : isEn ? "Resume & Cases" : "简历与案例"}
        </button>
      </nav>

      {statusMsg ? (
        <div className="ib-v5-inline-status" role="status" data-testid="twin-status-msg">
          {statusMsg}
        </div>
      ) : null}
      {errorMsg ? (
        <div className="ib-v5-inline-error" role="alert" data-testid="twin-error-msg">
          {errorMsg}
        </div>
      ) : null}

      {intake && (
        <section className="ib-v5-twin-intake" data-testid="twin-intake-result">
          <p role="status">
            {intake.generation_mode === "llm" && !intake.degraded
              ? isEn ? "Questions for your latest project" : "已根据最近的项目整理追问"
              : intake.degraded_reason === "NO_ACTIVE_LLM_CREDENTIALS"
                ? isEn ? "Offline checklist. No model connected." : "未连接模型，以下是离线自检问题。"
                : isEn ? "Model output incomplete. Includes offline prompts." : "模型生成不完整，以下包含离线提示。"}
          </p>
          {[intake.reverse_questions, intake.quick_mock_questions].map((items, index) =>
            items?.length ? (
              <details key={index} open={index === 0}>
                <summary>
                  {index === 0 ? isEn ? "Follow-ups" : "待补充的项目细节" : isEn ? "Practice" : "练习题"}
                  {" · "}{items.length}
                </summary>
                <ol>
                  {items.map((item, n) => <li key={n}>{humanizeInlineTokens(item.question, isEn)}</li>)}
                </ol>
              </details>
            ) : null,
          )}
        </section>
      )}

      {activeTab === "overview" ? (
        <TwinOverviewTab
          domains={domains}
          dueRetests={dueRetests}
          sprintTimeline={sprintOverride ?? profile?.sprint_timeline}
          autoNoiseCount={autoNoiseCount}
          pendingCandidatesCount={pendingCandidates.length}
          isEn={isEn}
          isDemo={isDemo}
          onOpenMemoryTab={() => setActiveTab("memory")}
          onSprintTimelineUpdated={setSprintOverride}
        />
      ) : null}

      {activeTab === "memory" ? (
        <TwinMemoryTab
          memoryItems={memoryItems}
          pendingCandidates={pendingCandidates}
          autoNoiseCount={autoNoiseCount}
          fallbackFacts={profile?.facts ?? []}
          explainDraft={explainDraft}
          onExplainDraftChange={setExplainDraft}
          onSaveExplainStyle={handleSaveExplainStyle}
          savingExplainStyle={savingExplainStyle}
          lastAuditId={lastAuditId}
          onUndoAgentMd={handleUndoAgentMd}
          undoingAgentMd={undoingAgentMd}
          examRubric={profile?.agent_md?.exam_rubric ?? []}
          isEn={isEn}
          isStrictMobile={isStrictMobile}
          onRefreshAll={refreshAll}
        />
      ) : null}

      {activeTab === "projects" ? (
        <TwinProjectsTab
          profile={profile}
          narratives={narratives}
          effectiveNarratives={effectiveNarratives}
          jdBattleground={jdBattleground}
          onJdBattlegroundChange={handleJdBattlegroundChange}
          onNarrativesGenerated={(next) => {
            setNarrativesOverride(next);
            void refreshAll();
          }}
          onStatusMsg={setStatusMsg}
          onOpenIntake={openIntakeDrawer}
          ignitionReceipt={ignitionReceipt}
          onDismissReceipt={() => setIgnitionReceipt(null)}
          onResumeDeleted={async () => {
            setIgnitionReceipt(null);
            setStatusMsg(isEn ? "Cleared resume snapshot (projects preserved)." : "已清除简历快照（项目底牌已保留）。");
            notifyContextChanged();
            await refreshAll();
          }}
          onDismissHabit={handleDismissHabit}
          dismissingHabitId={dismissingHabitId}
          onStartVoiceMock={effectiveOnStartVoiceMock}
          isDemo={isDemo}
          isEn={isEn}
          isStrictMobile={isStrictMobile}
          canRepoScan={caps.canRepoScan}
        />
      ) : null}

      <TwinResumeIntakeDrawer
        open={intakeDrawerOpen}
        initialMode={intakeDrawerMode}
        isEn={isEn}
        isDemo={isDemo}
        canRepoScan={caps.canRepoScan}
        existingProjects={profile?.projects ?? []}
        onClose={() => setIntakeDrawerOpen(false)}
        onResumeCommitted={async (receipt) => {
          notifyContextChanged(); await refreshAll();
          setIgnitionReceipt(receipt); setActiveTab("projects"); setStatusMsg(null); setErrorMsg(null);
          navRef.current?.("/twin?tab=projects");
        }}
        onProjectImported={async (msg) => {
          notifyContextChanged(); await refreshAll();
          setActiveTab("projects"); setStatusMsg(msg); setErrorMsg(null);
          navRef.current?.("/twin?tab=projects");
        }}
        onNotesImported={async (_batchId, msg) => {
          setStatusMsg(msg); setErrorMsg(null); await refreshAll();
        }}
      />
    </div>
  );
}

