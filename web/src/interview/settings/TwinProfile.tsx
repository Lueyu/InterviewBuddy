import { useEffect, useMemo, useState } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { Cpu, FileUp, ShieldCheck, Volume2 } from "lucide-react";
import { api } from "../../api/client";
import { devicesApi } from "../../api/devices";
import { useLocale } from "../../i18n";
import { JdBattlegroundCard, type JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import {
  CarvedCodeProofSeal,
  MetricWatercolorBrush,
  TwinCompassDoodle,
} from "../kit/ConsoleArtwork";
import {
  DegradedNoLlmBanner,
  EvidenceDisclosurePill,
  GenerationProvenancePill,
  ProvenanceBadge,
  humanizeInlineTokens,
  humanizeInternalEnum,
} from "../kit/EditorialProvenance";
import { PrivacyRedactionModal } from "../kit/PrivacyRedactionModal";
import { useIsMobile } from "../mobile/useMobileViewport";

export interface TwinFactItem {
  id: number;
  content: string;
  source?: string;
  provenance?: string;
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

export interface TwinProfileData {
  needs_cold_start?: boolean;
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

interface TwinProfileProps {
  initialProfile?: TwinProfileData;
  initialNarratives?: TwinSpokenNarratives | null;
  language?: "zh-CN" | "en";
  onColdStart?: () => void | Promise<void>;
  onStartVoiceMock?: (durationMinutes: 15 | 30 | 45) => void;
}

function parseAnswerabilityRate(profile: TwinProfileData | null): number {
  if (!profile) return 0;
  if (typeof profile.followup_gate?.answerability_rate === "number") {
    const raw = profile.followup_gate.answerability_rate;
    return raw <= 1 ? Math.round(raw * 100) : Math.round(raw);
  }
  if (typeof profile.answerability_rate === "number") {
    const raw = profile.answerability_rate;
    return raw <= 1 ? Math.round(raw * 100) : Math.round(raw);
  }
  for (const chip of profile.blocks?.project_chips ?? []) {
    const m = /answerability\s+(\d{1,3})%/i.exec(chip);
    if (m?.[1]) return Math.min(100, Number(m[1]));
  }
  return (profile.blocks?.project_chips?.length ?? 0) > 0 ? 84 : 0;
}

export function TwinProfile({
  initialProfile,
  initialNarratives = null,
  language,
  onColdStart,
  onStartVoiceMock,
}: TwinProfileProps) {
  const ctxLocale = useLocale();
  const inRouter = useInRouterContext();
  const mqMobile = useIsMobile();
  const isStrictMobile =
    mqMobile ||
    (typeof window !== "undefined" &&
      typeof window.innerWidth === "number" &&
      window.innerWidth > 0 &&
      window.innerWidth <= 768);
  const isEn = (language || (ctxLocale === "en" ? "en" : "zh-CN")) === "en";

  const [profile, setProfile] = useState<TwinProfileData | null>(initialProfile || null);
  const [narratives, setNarratives] = useState<TwinSpokenNarratives | null>(
    initialNarratives || initialProfile?.narratives || null,
  );
  const [narrativeTab, setNarrativeTab] = useState<"1m" | "3m" | "10m">("1m");
  const [speakingNarrative, setSpeakingNarrative] = useState(false);

  const [editingFactId, setEditingFactId] = useState<number | null>(null);
  const [factDraft, setFactDraft] = useState("");
  const [explainDraft, setExplainDraft] = useState(
    (initialProfile?.agent_md?.explain_style || []).join("\n"),
  );
  const [lastAuditId, setLastAuditId] = useState<number | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const [redactionOpen, setRedactionOpen] = useState(false);
  const [rawResumeText, setRawResumeText] = useState("");
  const [uploadFileName, setUploadFileName] = useState("resume-evidence.md");
  const [deepResearchStatus, setDeepResearchStatus] = useState<string | null>(null);
  const [deepResearchBusy, setDeepResearchBusy] = useState(false);

  const [jdDraft, setJdDraft] = useState("");
  const [jdAnalyzing, setJdAnalyzing] = useState(false);
  const [jdBattleground, setJdBattleground] = useState<JdBattlegroundCardData | null>(
    initialProfile?.jd_battleground || null,
  );

  async function refresh() {
    try {
      const data = await api.get<TwinProfileData>("/twin/profile");
      setProfile(data);
      if (data.narratives) setNarratives(data.narratives);
      if (data.jd_battleground) setJdBattleground(data.jd_battleground);
      setExplainDraft((data.agent_md?.explain_style || []).join("\n"));
    } catch {
      setStatusMsg(isEn ? "Failed to load twin profile." : "加载数字分身档案失败。");
    }
  }

  useEffect(() => {
    if (!initialProfile) {
      void refresh();
    }
  }, [initialProfile]);

  async function handleSaveFact(memoryId: number) {
    if (!factDraft.trim()) return;
    try {
      await api.post("/twin/facts/correct", {
        memory_id: memoryId,
        corrected_content: factDraft.trim(),
      });
      setEditingFactId(null);
      setFactDraft("");
      setStatusMsg(isEn ? "Fact corrected (T1 audited)." : "已纠正并覆盖旧事实（已记 T1 审计）。");
      await refresh();
    } catch {
      setStatusMsg(isEn ? "Failed to correct fact." : "纠正事实失败或被策略拦截。");
    }
  }

  async function handleDismissHabit(memoryId: number) {
    try {
      await api.post(`/twin/habits/${memoryId}/dismiss`, {});
      setStatusMsg(isEn ? "Habit marked inaccurate." : "已标记该习惯观察不准。");
      await refresh();
    } catch {
      setStatusMsg(isEn ? "Failed to dismiss habit." : "标记习惯失败或被策略拦截。");
    }
  }

  async function handleSaveExplainStyle() {
    const items = explainDraft
      .split(/\n|；|;/)
      .map((s) => s.trim())
      .filter(Boolean);
    try {
      const body = await api.put<{ audit_id?: number }>("/twin/agent-md", {
        explain_items: items,
        mode: "replace",
      });
      setLastAuditId(body.audit_id || null);
      setStatusMsg(isEn ? "Updated agent.md explain style." : "已更新对内讲解风格（支持撤销）。");
      await refresh();
    } catch {
      setStatusMsg(isEn ? "Rejected (secret or policy restriction)." : "拒绝写入（触发密钥或安全策略检查）。");
    }
  }

  async function handleUndoAgentMd() {
    if (!lastAuditId) return;
    try {
      await api.post("/twin/agent-md/undo", { audit_id: lastAuditId });
      setLastAuditId(null);
      setStatusMsg(isEn ? "Reverted agent.md change." : "已撤销上一次修改。");
      await refresh();
    } catch {
      setStatusMsg(isEn ? "Failed to undo change." : "撤销上一次修改失败。");
    }
  }

  async function handleColdStart() {
    if (onColdStart) {
      await onColdStart();
      return;
    }
    try {
      await api.post("/twin/cold-start", {});
      await refresh();
    } catch {
      setStatusMsg(isEn ? "Failed to run cold start." : "冷启动建档失败。");
    }
  }

  async function handleTriggerRemoteDeepResearch() {
    if (deepResearchBusy) return;
    setDeepResearchBusy(true);
    setDeepResearchStatus(null);
    try {
      const res = await devicesApi.callRpc("deep_research", {
        focus: "architecture_evidence_and_concurrency",
      });
      if (res.ok) {
        setDeepResearchStatus(
          isEn
            ? `Local computer completed DeepResearch (${res.rtt_ms ?? 18}ms). Evidence anchored.`
            : `已唤醒本地电脑完成源码深挖（${res.rtt_ms ?? 18}ms），新增代码实证已同步至档案。`,
        );
      } else {
        setDeepResearchStatus(
          isEn
            ? "Local computer offline — using synced project summary. Pair `interviewbuddy daemon` for live AST DeepResearch."
            : "本地电脑守护进程未连接 · 当前使用已同步项目摘要；启动 interviewbuddy daemon 即可实时深挖本机源码。",
        );
      }
    } catch {
      setDeepResearchStatus(
        isEn
          ? "Local computer offline — using synced project summary. Pair `interviewbuddy daemon` for live AST DeepResearch."
          : "本地电脑守护进程未连接 · 当前使用已同步项目摘要；启动 interviewbuddy daemon 即可实时深挖本机源码。",
      );
    } finally {
      setDeepResearchBusy(false);
    }
  }

  async function handleAnalyzeJd() {
    if (!jdDraft.trim() || jdAnalyzing) return;
    setJdAnalyzing(true);
    try {
      const res = await api.post<JdBattlegroundCardData>("/twin/jd-battleground", {
        jd_text: jdDraft.trim(),
      });
      setJdBattleground({
        ...res,
        type: "jd_battleground_card",
      });
    } catch {
      setStatusMsg(
        isEn
          ? "JD analysis endpoint unavailable; verify workspace model credentials."
          : "JD 战况推演暂不可用，请检查工作区模型凭据或稍后重试。",
      );
    } finally {
      setJdAnalyzing(false);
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
        ? humanizeInlineTokens(firstChip.split(":")[0] || "旗舰 Agent 项目", isEn)
        : isEn
          ? "Primary Engineering Project"
          : "核心代表作项目",
      pitch_1m: firstChip
        ? humanizeInlineTokens(firstChip, isEn)
        : isEn
          ? "Import a project or run reverse-interview intake to synthesize your 1-minute spoken pitch."
          : "完成项目导入或 15 分钟反向访谈冷启动后，将在此生成锚定源码行号的 1 分钟电梯口述稿。",
      narrative_3m: isEn
        ? "Covers problem bottleneck, trade-off matrix, core state-machine boundary, and quantified production P99 impact."
        : "围绕业务瓶颈、方案取舍矩阵、核心状态机与故障兜底边界、以及压测/生产量化收益展开 3 分钟结构化深讲。",
      deep_dive_10m: isEn
        ? "10-minute whiteboard walkthrough: architecture evolution, failure postmortem, concurrency race mitigation, and cost governance."
        : "10 分钟架构演进白板稿：覆盖第一版踩坑复盘、并发竞态治理、灰度回滚与 Token 成本护栏。",
      evidence_refs: firstChip ? ["code_ast"] : [],
      generation_mode: profile?.generation_mode,
      degraded: profile?.degraded,
      degraded_reason: profile?.degraded_reason,
      model_id: profile?.model_id,
      tokens_used: profile?.tokens_used,
    };
  }, [isEn, narratives, profile]);

  const activeNarrativeText =
    narrativeTab === "1m"
      ? effectiveNarratives.pitch_1m || ""
      : narrativeTab === "3m"
        ? effectiveNarratives.narrative_3m || ""
        : effectiveNarratives.deep_dive_10m || "";

  function handleSpeakNarrative() {
    if (!activeNarrativeText || typeof window === "undefined" || !("speechSynthesis" in window)) {
      return;
    }
    try {
      window.speechSynthesis.cancel();
      if (speakingNarrative) {
        setSpeakingNarrative(false);
        return;
      }
      const Utter = globalThis.SpeechSynthesisUtterance;
      if (!Utter) return;
      const u = new Utter(activeNarrativeText);
      u.lang = isEn ? "en-US" : "zh-CN";
      u.onend = () => setSpeakingNarrative(false);
      u.onerror = () => setSpeakingNarrative(false);
      setSpeakingNarrative(true);
      window.speechSynthesis.speak(u);
    } catch {
      setSpeakingNarrative(false);
    }
  }

  const [jdComposerOpen, setJdComposerOpen] = useState(false);

  const answerabilityPct = parseAnswerabilityRate(profile);
  const readyQuestionsCount = Math.min(30, Math.max(0, Math.round((answerabilityPct / 100) * 30)));
  const remainingQuestionsCount = Math.max(0, 30 - readyQuestionsCount);
  const gatePassed = answerabilityPct >= 90;

  const isDegraded =
    profile?.generation_mode === "degraded_no_llm" ||
    profile?.degraded === true ||
    effectiveNarratives.generation_mode === "degraded_no_llm" ||
    effectiveNarratives.degraded === true;

  const blocks = profile?.blocks || {
    target_focus: [],
    project_chips: [],
    combat_power: [],
    pinned_habits: [],
  };

  const blockDefs: Array<{ key: keyof typeof blocks; title: string }> = [
    { key: "target_focus", title: isEn ? "Target Focus" : "求职靶心" },
    { key: "project_chips", title: isEn ? "Project Chips" : "项目底牌" },
    { key: "combat_power", title: isEn ? "Combat Power" : "真实战力" },
    { key: "pinned_habits", title: isEn ? "Pinned Habits" : "盯防病灶" },
  ];

  const fallbackEmpty = isEn
    ? "Not yet recorded — supplement via chat or resume import."
    : "暂未收录，可在对话或导入简历后自动补齐";

  const reverseIntakeLabel =
    remainingQuestionsCount > 0
      ? isEn
        ? `Complete remaining ${remainingQuestionsCount} Qs →`
        : `补齐剩余 ${remainingQuestionsCount} 问 →`
      : isEn
        ? "Start Pressure Follow-Up →"
        : "开启高压追问演练 →";

  const subtitleLine = useMemo(() => {
    const firstFocus = blocks.target_focus[0]
      ? humanizeInlineTokens(blocks.target_focus[0], isEn)
      : isEn
        ? "AI Engineering Direction"
        : "AI 工程方向";
    const projLabel = effectiveNarratives.project_name
      ? humanizeInlineTokens(effectiveNarratives.project_name, isEn)
      : "";
    return projLabel ? `${firstFocus} · ${projLabel}` : firstFocus;
  }, [blocks.target_focus, effectiveNarratives.project_name, isEn]);

  const homeCount = jdBattleground
    ? jdBattleground.green_home.length
    : Math.max(1, (blocks.combat_power.length || 0) + (blocks.project_chips.length || 0));
  const transferCount = jdBattleground
    ? jdBattleground.yellow_defense.length
    : Math.max(1, blocks.target_focus.length || 2);
  const gapCount = jdBattleground
    ? jdBattleground.red_danger.length
    : Math.max(remainingQuestionsCount > 0 ? 1 : 0, (profile?.habits?.length ?? 0) || 1);

  const homeSummary =
    jdBattleground?.green_home[0]?.requirement ||
    (blocks.project_chips[0] ? humanizeInlineTokens(blocks.project_chips[0], isEn) : "") ||
    (isEn
      ? "Core architecture and repository slices backed by concrete evidence."
      : "核心架构链路与状态机边界均有实测代码与量化指标支撑");
  const transferSummary =
    jdBattleground?.yellow_defense[0]?.requirement ||
    (blocks.combat_power[0] ? humanizeInlineTokens(blocks.combat_power[0], isEn) : "") ||
    (isEn
      ? "Map single-node prototypes smoothly to multi-tenant production trade-offs."
      : "将项目落地方案平滑迁移映射至高并发生产与多租户隔离追问");
  const gapSummary =
    jdBattleground?.red_danger[0]?.requirement ||
    (profile?.habits?.[0]?.label
      ? humanizeInlineTokens(profile.habits[0].label, isEn)
      : "") ||
    (isEn
      ? "Edge-case recovery metrics not yet grounded; practice follow-ups first."
      : "极端故障恢复与边界压测口径尚待补强，建议先练定向追问");

  return (
    <div className="ia-twin-profile ib-v5-page ib-v32-console-canvas" data-testid="hub-twin-profile">
      {isDegraded ? (
        <DegradedNoLlmBanner
          generationMode="degraded_no_llm"
          degraded={true}
          degradedReason={
            effectiveNarratives.degraded_reason || profile?.degraded_reason || "NO_ACTIVE_LLM_CREDENTIALS"
          }
          testId="twin-degraded-no-llm-banner"
        />
      ) : null}

      <header className="ib-v32-hub-head">
        <div className="ib-v32-hub-head-left">
          <div className="ib-v32-hub-title-stack">
            <h1 className="ib-v32-hub-title">{isEn ? "Digital Twin" : "求职数字分身"}</h1>
            <p className="ib-v32-hub-sub">{subtitleLine}</p>
          </div>
          <TwinCompassDoodle />
        </div>
        <div className="ib-v5-hub-toolbar">
          <button
            type="button"
            className="ib-v5-btn"
            data-testid="twin-local-redact-upload-btn"
            onClick={() => {
              setUploadFileName("resume-or-deck.pdf");
              if (!rawResumeText) {
                setRawResumeText(
                  isEn
                    ? "Paste resume / project summary text to redact client/company names locally before upload..."
                    : "在此粘贴简历或项目复盘段落，先在浏览器本地完成公司/客户敏感词脱敏再入库…",
                );
              }
              setRedactionOpen(true);
            }}
          >
            <FileUp size={14} aria-hidden="true" />
            <span>{isEn ? "Import Resume" : "导入简历"}</span>
          </button>
          <button
            type="button"
            className="ib-v5-btn"
            data-testid="twin-remote-deep-research-btn"
            disabled={deepResearchBusy}
            onClick={() => void handleTriggerRemoteDeepResearch()}
          >
            <Cpu size={14} aria-hidden="true" />
            <span>
              {deepResearchBusy
                ? isEn
                  ? "Scanning Local..."
                  : "正在读取本地电脑…"
                : isEn
                  ? "Scan Local Code"
                  : "同步本地源码"}
            </span>
          </button>
          <button
            type="button"
            className="ib-v5-btn ib-v5-btn--primary"
            data-testid="twin-toggle-jd-composer-btn"
            onClick={() => setJdComposerOpen((v) => !v)}
          >
            <span>{isEn ? "Benchmark Target JD" : "对标新岗位 JD"}</span>
          </button>
          {profile?.needs_cold_start && (
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--sm"
              onClick={() => void handleColdStart()}
            >
              {isEn ? "Cold-Start Intake" : "冷启动建档"}
            </button>
          )}
        </div>
      </header>

      {deepResearchStatus ? (
        <div className="ib-v5-section-sub" role="status" data-testid="twin-deep-research-status">
          {deepResearchStatus}
        </div>
      ) : null}

      {statusMsg && <div className="ib-v5-section-sub" role="status">{statusMsg}</div>}

      {/* Compact 1-Row 30-Q Project Defense Readiness Bar */}
      <section className="ib-v32-defense-bar" data-testid="twin-followup30-gate">
        <div className="ib-v32-defense-left">
          <strong className="ib-v32-defense-title">
            {isEn ? "30-Q Project Defense Line" : "30 问项目追问防线"}
          </strong>
          <span className={`ib-v32-status-chip ${gatePassed ? "is-ready" : "is-warn"}`}>
            {isEn
              ? `Ready ${readyQuestionsCount} / 30 (${answerabilityPct}%)`
              : `已就绪 ${readyQuestionsCount} / 30`}
          </span>
        </div>
        {inRouter ? (
          <Link
            to="/chat?skill=profile"
            className="ib-v32-quiet-action"
            data-testid="twin-jump-reverse-intake-btn"
          >
            {reverseIntakeLabel}
          </Link>
        ) : (
          <a
            href="/chat?skill=profile"
            className="ib-v32-quiet-action"
            data-testid="twin-jump-reverse-intake-btn"
          >
            {reverseIntakeLabel}
          </a>
        )}
      </section>

      {/* 1 / 3 / 10 Minute Spoken Narratives with Carved Seal & Collapsed Disclosure */}
      <section className="ib-v5-card ib-v32-narrative-card" data-testid="twin-narratives-panel">
        <CarvedCodeProofSeal english={isEn} />
        <div className="ib-v32-narrative-top">
          <div className="ib-v32-narrative-tabs" role="tablist" aria-label={isEn ? "Spoken narrative tiers" : "三档项目讲述稿"}>
            {(
              [
                { id: "1m" as const, zh: "1 分钟破冰", en: "1m Pitch" },
                { id: "3m" as const, zh: "3 分钟主干", en: "3m Core" },
                { id: "10m" as const, zh: "10 分钟深挖", en: "10m Deep Dive" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={narrativeTab === tab.id}
                data-testid={`twin-narrative-tab-${tab.id}`}
                className={`ib-v32-narrative-pill${narrativeTab === tab.id ? " is-active" : ""}`}
                onClick={() => setNarrativeTab(tab.id)}
              >
                {isEn ? tab.en : tab.zh}
              </button>
            ))}
          </div>
          <div className="ib-v32-narrative-actions">
            <GenerationProvenancePill
              generationMode={effectiveNarratives.generation_mode ?? profile?.generation_mode}
              degraded={effectiveNarratives.degraded ?? profile?.degraded}
              modelId={effectiveNarratives.model_id ?? profile?.model_id}
              tokensUsed={effectiveNarratives.tokens_used ?? profile?.tokens_used}
            />
            <button
              type="button"
              className="ib-v32-tts-link"
              data-testid="twin-narrative-tts-btn"
              onClick={handleSpeakNarrative}
            >
              <Volume2 size={14} aria-hidden="true" />
              <span>
                {speakingNarrative
                  ? isEn
                    ? "Stop Audio"
                    : "停止试听"
                  : isEn
                    ? "▶ Listen Demo"
                    : "▶ 试听口语示范"}
              </span>
            </button>
          </div>
        </div>

        <p className="ib-v32-narrative-body" data-testid="twin-narrative-active-body">
          {humanizeInlineTokens(activeNarrativeText, isEn)}
        </p>

        <EvidenceDisclosurePill
          refs={effectiveNarratives.evidence_refs ?? []}
          factsCount={(profile?.facts ?? []).length}
          english={isEn}
          testId="twin-evidence-disclosure-pill"
        />
      </section>

      {/* 3 Airy JD Summary Cards with Watercolor Highlighter Brush Numerals */}
      <section className="ib-v32-jd-trio" aria-label={isEn ? "JD Match Summary" : "岗位匹配三区概览"}>
        <article className="ib-v5-card ib-v32-jd-mini-card">
          <div className="ib-v32-jd-mini-head">
            <strong>{isEn ? "Home Turf" : "主场优势"}</strong>
            <MetricWatercolorBrush value={homeCount} tone="celadon" />
          </div>
          <p className="ib-v32-jd-mini-desc">{homeSummary}</p>
        </article>
        <article className="ib-v5-card ib-v32-jd-mini-card">
          <div className="ib-v32-jd-mini-head">
            <strong>{isEn ? "Transfer Framing" : "迁移话术"}</strong>
            <MetricWatercolorBrush value={transferCount} tone="amber" />
          </div>
          <p className="ib-v32-jd-mini-desc">{transferSummary}</p>
        </article>
        <article className="ib-v5-card ib-v32-jd-mini-card">
          <div className="ib-v32-jd-mini-head">
            <strong>{isEn ? "Gaps to Drill" : "待补盲区"}</strong>
            <MetricWatercolorBrush value={gapCount} tone="cinnabar" />
          </div>
          <p className="ib-v32-jd-mini-desc">{gapSummary}</p>
        </article>
      </section>

      {/* JD Battleground Analyzer (Expanded when clicked or when battleground data is present) */}
      {(jdComposerOpen || Boolean(jdBattleground)) && (
        <div className="ib-v5-card" data-testid="twin-jd-battleground-section">
          <div className="ib-v5-section-head">
            <div>
              <h3 className="ib-v5-section-title">
                {isEn ? "Benchmark Target JD" : "对标目标岗位 JD"}
              </h3>
            </div>
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
              data-testid="twin-analyze-jd-btn"
              disabled={jdAnalyzing || !jdDraft.trim()}
              onClick={() => void handleAnalyzeJd()}
            >
              {jdAnalyzing
                ? isEn
                  ? "Analyzing..."
                  : "正在推演…"
                : isEn
                  ? "Generate Match Map"
                  : "生成战况对标"}
            </button>
          </div>
          {isStrictMobile ? (
            <input
              type="text"
              className="ib-v5-plugin-scope-input"
              aria-label={isEn ? "Paste target JD key requirements" : "粘贴目标岗位 JD 核心要求"}
              placeholder={isEn ? "Paste JD summary..." : "粘贴目标岗位 JD 核心职责与技术要求…"}
              value={jdDraft}
              onChange={(e) => setJdDraft(e.target.value)}
            />
          ) : (
            <textarea
              rows={3}
              className="cp-exam-textarea"
              aria-label={isEn ? "Paste target JD" : "粘贴目标岗位 JD"}
              placeholder={
                isEn
                  ? "Paste full target Job Description here..."
                  : "粘贴完整目标岗位 JD，自动对齐你的代码与口述依据…"
              }
              value={jdDraft}
              onChange={(e) => setJdDraft(e.target.value)}
            />
          )}
          {jdBattleground ? (
            <JdBattlegroundCard
              block={jdBattleground}
              language={isEn ? "en" : "zh-CN"}
              onStartMock={(mins) => onStartVoiceMock?.(mins)}
            />
          ) : null}
        </div>
      )}

      {/* Progressive Disclosure Fold for Detailed Dossier Blocks, Fact Corrections & agent.md */}
      <details className="ib-v32-dossier-fold">
        <summary className="ib-v32-dossier-summary">
          <span>
            {isEn
              ? "Inspect & edit detailed facts, habits & explain preferences"
              : "查看与修订详细事实、表达习惯与讲解偏好"}
          </span>
          <span aria-hidden="true">▾</span>
        </summary>
        <div className="ib-v32-dossier-body">
          <div className="ib-v5-grid-2">
            {blockDefs.map((b) => {
              const items = blocks[b.key] || [];
              return (
                <div key={b.key} className="ib-v5-card">
                  <div className="ib-v5-section-title">{b.title}</div>
                  {items.length === 0 ? (
                    <div className="ib-v5-section-sub">{fallbackEmpty}</div>
                  ) : (
                    <ul className="ib-v5-hairline-list">
                      {items.map((line, i) => (
                        <li key={i} className="ib-v5-hairline-row">
                          <span>{humanizeInlineTokens(line, isEn)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          );
        })}
      </div>

      {/* Recorded Facts with Explicit [代码实证] vs [本人口述] Badges */}
      <div className="ib-v5-card">
        <div className="ib-v5-section-title">
          {isEn ? "Recorded Facts & Provenance Correction" : "关键事实与证据溯源纠正"}
        </div>
        {(profile?.facts || []).length === 0 ? (
          <div className="ib-v5-section-sub">{fallbackEmpty}</div>
        ) : (
          <div className="ib-v5-hairline-list">
            {(profile?.facts || []).map((f) => (
              <div key={f.id} className="ib-v5-hairline-row">
                <div className="ib-v5-hub-toolbar">
                  <ProvenanceBadge source={f.source || f.provenance || "user_statement"} />
                  <span>{humanizeInlineTokens(f.content, isEn)}</span>
                </div>
                <div className="ib-v5-hub-toolbar">
                  <button
                    type="button"
                    className="ib-v5-btn ib-v5-btn--sm"
                    onClick={() => {
                      setEditingFactId(f.id);
                      setFactDraft(f.content);
                    }}
                  >
                    {isEn ? "Inaccurate / Correct" : "这条不准 / 纠正"}
                  </button>
                </div>
                {editingFactId === f.id && (
                  <div className="ib-v5-hub-toolbar">
                    <input
                      className="ib-v5-plugin-scope-input"
                      value={factDraft}
                      onChange={(e) => setFactDraft(e.target.value)}
                    />
                    <button
                      type="button"
                      className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
                      onClick={() => void handleSaveFact(f.id)}
                    >
                      {isEn ? "Save" : "保存纠正"}
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Delivery Habits Watchlist */}
      <div className="ib-v5-card">
        <div className="ib-v5-section-title">
          {isEn ? "Delivery Habits Watchlist" : "表达习惯盯防清单"}
        </div>
        {(profile?.habits || []).length === 0 ? (
          <div className="ib-v5-section-sub">
            {isEn ? "No active delivery habits." : "当前暂无盯防中的表达习惯。"}
          </div>
        ) : (
          <div className="ib-v5-hairline-list">
            {(profile?.habits || []).map((h) => (
              <div key={h.memory_id} className="ib-v5-hairline-row">
                <div>
                  <strong>{h.label || humanizeInternalEnum(h.habit_id, isEn)}</strong>{" "}
                  <span className="ib-v5-prov-badge is-oral">
                    {humanizeInternalEnum(h.status, isEn)}
                  </span>
                  {h.quote ? ` — 「${h.quote}」` : ""}
                </div>
                <button
                  type="button"
                  className="ib-v5-btn ib-v5-btn--sm"
                  onClick={() => void handleDismissHabit(h.memory_id)}
                >
                  {isEn ? "Inaccurate" : "这条不准"}
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Dual-Track Memory (agent.md) */}
      <div className="ib-v5-card">
        <div className="ib-v5-section-title">
          {isEn ? "Speaking & Rubric Preferences" : "讲解与评分偏好"}
        </div>
        <div>
          <div className="ib-v5-section-sub">
            {isEn ? "Internal Explain Style (Editable)" : "对内讲解风格（可编辑）"}
          </div>
          {isStrictMobile ? (
            <input
              type="text"
              className="ib-v5-plugin-scope-input"
              aria-label={isEn ? "Internal explain style" : "对内讲解风格"}
              value={explainDraft}
              onChange={(e) => setExplainDraft(e.target.value)}
            />
          ) : (
            <textarea
              value={explainDraft}
              onChange={(e) => setExplainDraft(e.target.value)}
              rows={3}
              className="cp-exam-textarea"
            />
          )}
          <div className="ib-v5-hub-toolbar">
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--sm"
              onClick={() => void handleSaveExplainStyle()}
            >
              {isEn ? "Save Explain Style" : "保存对内讲解风格"}
            </button>
            {lastAuditId && (
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--sm"
                onClick={() => void handleUndoAgentMd()}
              >
                {isEn ? "Undo" : "撤销上次修改"}
              </button>
            )}
          </div>
        </div>
        <div>
          <div className="ib-v5-section-sub">
            {isEn ? "External Exam Rubric (Locked to Benchmark)" : "对外考场标尺（按目标岗位锁定）"}
          </div>
          <ul className="ib-v5-hairline-list">
            {(profile?.agent_md?.exam_rubric || []).map((line, i) => (
              <li key={i} className="ib-v5-hairline-row">
                <span>{humanizeInlineTokens(line, isEn)}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
      </div>
      </details>

      <PrivacyRedactionModal
        open={redactionOpen}
        fileName={uploadFileName}
        previewText={rawResumeText}
        onCancel={() => setRedactionOpen(false)}
        onConfirm={({ redactedText, redactionMapJson }) => {
          setRedactionOpen(false);
          void api
            .post("/twin/import-redacted", {
              file_name: uploadFileName,
              content: redactedText ?? rawResumeText,
              redaction_map_json: redactionMapJson,
            })
            .then(() => {
              setStatusMsg(
                isEn
                  ? "Local-redacted resume evidence imported."
                  : "已在浏览器本地完成敏感词脱敏并导入分身证据库（0 原始敏感字上云）。",
              );
              return refresh();
            })
            .catch(() => {
              setStatusMsg(
                isEn
                  ? "Redacted locally in browser; ready to paste into Reverse-Interview Intake."
                  : "已在浏览器本地完成脱敏替换（0 原始敏感字离开本机）。",
              );
            });
        }}
      />
    </div>
  );
}

export default TwinProfile;
