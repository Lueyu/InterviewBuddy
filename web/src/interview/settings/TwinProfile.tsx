import { useEffect, useMemo, useState } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { Cpu, FileUp, ShieldCheck, Volume2 } from "lucide-react";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { JdBattlegroundCard, type JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import {
  MetricWatercolorBrush,
  TwinCompassDoodle,
} from "../kit/ConsoleArtwork";
import {
  DegradedNoLlmBanner,
  GenerationProvenancePill,
  ProvenanceBadge,
  humanizeInlineTokens,
  humanizeInternalEnum,
} from "../kit/EditorialProvenance";
import { PrivacyRedactionModal } from "../kit/PrivacyRedactionModal";
import { buildSafeEphemeralUploadForm } from "../kit/safeMaterialUpload";
import { useIsMobile } from "../mobile/useMobileViewport";
import "../voice/voice.css";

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
  latest_voice_report?: {
    exam_id: number;
    session_id?: number | null;
    title?: string;
    generation_mode?: string | null;
    overall_score?: number | null;
    readiness_level?: string | null;
    executive_summary?: string | null;
    skill_assessments?: { skill_key: string; skill_name: string; observed_level: number; verdict: string }[];
    agent_sync?: { synced?: boolean; memories_synced?: number; rag_docs_linked?: number; tasks_created?: number } | null;
    completed_at?: string | null;
  } | null;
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

  function handleTriggerRemoteDeepResearch() {
    setDeepResearchStatus(isEn
      ? "Code sync is not available from this page. Import an approved project card in Library. Existing records remain readable."
      : "此页面暂不支持源码同步。请在资料库导入已授权的项目卡；已有记录仍可查看。");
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
      pitch_1m: isEn ? "No narrative generated yet." : "尚未生成口述稿。",
      narrative_3m: isEn ? "No narrative generated yet." : "尚未生成口述稿。",
      deep_dive_10m: isEn ? "No narrative generated yet." : "尚未生成口述稿。",
      evidence_refs: [],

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

  const reverseIntakeLabel = isEn ? "Add project context →" : "补充项目事实 →";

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

  const homeCount = jdBattleground ? jdBattleground.green_home.length : null;
  const transferCount = jdBattleground ? jdBattleground.yellow_defense.length : null;
  const gapCount = jdBattleground ? jdBattleground.red_danger.length : null;
  const unknownSummary = isEn ? "No analysis available." : "尚无分析结果。";
  const homeSummary = jdBattleground?.green_home[0]?.requirement || unknownSummary;
  const transferSummary = jdBattleground?.yellow_defense[0]?.requirement || unknownSummary;
  const gapSummary = jdBattleground?.red_danger[0]?.requirement || unknownSummary;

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
            onClick={() => void handleTriggerRemoteDeepResearch()}
          >
            <Cpu size={14} aria-hidden="true" />
            <span>
              {isEn ? "Code sync availability" : "查看源码同步说明"}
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
          <span className={`ib-v32-status-chip is-warn`}>
            {isEn ? "Readiness not assessed" : "答题就绪情况未验证"}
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

      {profile?.latest_voice_report && profile.latest_voice_report.generation_mode === "llm" ? (
        <section className="ib-v5-card vp-twin-voice-card" data-testid="twin-latest-voice-report">
          <div className="vp-twin-voice-head">
            <div>
              <span className="vp-pill is-pass">
                {isEn ? "✓ Voice Mock Synced to Agent" : "✓ 真人语音面能力已同步至 Agent"}
              </span>
              <h2 className="ib-v5-section-title" style={{ marginTop: 8 }}>
                {profile.latest_voice_report.title || (isEn ? "Latest Voice Interview" : "最近一次真人语音面")}
                {typeof profile.latest_voice_report.overall_score === "number" ? (
                  <span className="cp-tabular" style={{ marginLeft: 10 }}>
                    {profile.latest_voice_report.overall_score} / 100
                  </span>
                ) : null}
              </h2>
            </div>
            <div className="ib-v5-hub-toolbar">
              {inRouter ? (
                <>
                  <Link className="ib-v5-btn" to={`/exam/${profile.latest_voice_report.exam_id}/report`}>
                    {isEn ? "View full report" : "查看完整战报"}
                  </Link>
                  <Link
                    className="ib-v5-btn ib-v5-btn--primary"
                    to={`/chat?report=${profile.latest_voice_report.exam_id}&prompt=${encodeURIComponent(
                      isEn
                        ? "Coach me on the weak skills synced from my latest voice interview using my study materials and projects."
                        : "请基于我最近一次真人语音面同步的能力短板，结合我的知识库资料和项目档案，由浅入深一对一辅导我。",
                    )}`}
                  >
                    {isEn ? "Coach weak spots →" : "让 Agent 针对辅导 →"}
                  </Link>
                </>
              ) : (
                <a className="ib-v5-btn" href={`/exam/${profile.latest_voice_report.exam_id}/report`}>
                  {isEn ? "View full report" : "查看完整战报"}
                </a>
              )}
            </div>
          </div>
          {profile.latest_voice_report.executive_summary ? (
            <p className="ib-v5-section-sub">{profile.latest_voice_report.executive_summary}</p>
          ) : null}
          {profile.latest_voice_report.skill_assessments && profile.latest_voice_report.skill_assessments.length > 0 ? (
            <div className="vp-twin-skill-pills">
              {profile.latest_voice_report.skill_assessments.slice(0, 5).map((sa) => (
                <span
                  key={sa.skill_key}
                  className={`vp-pill is-${sa.verdict === "STRONG" ? "pass" : sa.verdict === "WEAK" ? "seal" : "amber"}`}
                >
                  {sa.skill_name} · {Number(sa.observed_level).toFixed(1)}/5
                </span>
              ))}
            </div>
          ) : null}
        </section>
      ) : null}

      {/* 1 / 3 / 10 Minute Spoken Narratives with Carved Seal & Collapsed Disclosure */}
      <section className="ib-v5-card ib-v32-narrative-card" data-testid="twin-narratives-panel">
        <span>{isEn ? "Project materials · source requires verification" : "项目材料 · 来源需核对"}</span>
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
              generationMode={effectiveNarratives.generation_mode}
              degraded={effectiveNarratives.degraded}
              modelId={effectiveNarratives.model_id}
              tokensUsed={effectiveNarratives.tokens_used}
            />
            <button
              type="button"
              className="ib-v32-tts-link"
              data-testid="twin-narrative-tts-btn"
              disabled={!narratives}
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

        {(effectiveNarratives.evidence_refs ?? []).length > 0 ? (
          <details data-testid="twin-evidence-disclosure-pill">
            <summary>{isEn ? "Recorded source references (not independently verified)" : "记录的来源引用（未经独立核实）"}</summary>
            <ul data-testid="twin-evidence-disclosure-pill-list">{effectiveNarratives.evidence_refs?.map((ref, index) => (
              <li key={`${ref}-${index}`}>{ref === "code_ast" ? (isEn ? "Legacy source label; location unknown" : "历史来源标签，具体位置未知") : /^(?:ProjectCard:|card_|#)/i.test(ref) ? (isEn ? `Project card material ${index + 1}` : `项目卡材料 ${index + 1}`) : /^Memory:/i.test(ref) ? (isEn ? "Recorded memory" : "历史记忆记录") : ref}</li>
            ))}</ul>
          </details>
        ) : <p>{isEn ? "No traceable source recorded." : "尚无可追溯来源。"}</p>}

      </section>

      {/* 3 Airy JD Summary Cards with Watercolor Highlighter Brush Numerals */}
      <section className="ib-v32-jd-trio" aria-label={isEn ? "JD Match Summary" : "岗位匹配三区概览"}>
        <article className="ib-v5-card ib-v32-jd-mini-card">
          <div className="ib-v32-jd-mini-head">
            <strong>{isEn ? "Home Turf" : "主场优势"}</strong>
            {homeCount == null ? <span>{isEn ? "Unknown" : "未知"}</span> : <MetricWatercolorBrush value={homeCount} tone="celadon" />}
          </div>
          <p className="ib-v32-jd-mini-desc">{homeSummary}</p>
        </article>
        <article className="ib-v5-card ib-v32-jd-mini-card">
          <div className="ib-v32-jd-mini-head">
            <strong>{isEn ? "Transfer Framing" : "迁移话术"}</strong>
            {transferCount == null ? <span>{isEn ? "Unknown" : "未知"}</span> : <MetricWatercolorBrush value={transferCount} tone="amber" />}
          </div>
          <p className="ib-v32-jd-mini-desc">{transferSummary}</p>
        </article>
        <article className="ib-v5-card ib-v32-jd-mini-card">
          <div className="ib-v32-jd-mini-head">
            <strong>{isEn ? "Gaps to Drill" : "待补盲区"}</strong>
            {gapCount == null ? <span>{isEn ? "Unknown" : "未知"}</span> : <MetricWatercolorBrush value={gapCount} tone="cinnabar" />}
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
        binaryOriginalUpload
        onCancel={() => setRedactionOpen(false)}
        onConfirm={({ redactedText }) => {
          setRedactionOpen(false);
          const confirmedText = (redactedText ?? rawResumeText).trim();
          if (!confirmedText) {
            setStatusMsg(isEn ? "Nothing to import." : "没有可导入的文本内容。");
            return;
          }
          const syntheticFile = new File([confirmedText], "confirmed-resume.txt", {
            type: "text/plain;charset=utf-8",
          });
          const form = buildSafeEphemeralUploadForm(syntheticFile, {
            redactedText: confirmedText,
            sourcePlatform: "resume",
          });
          void api
            .upload<{ imported?: boolean }>("/projects/scan-ephemeral-upload", form)
            .then((res) => {
              if (res?.imported !== true) {
                throw new Error(isEn ? "Server did not confirm persistence." : "服务器未返回持久化确认。");
              }
              setStatusMsg(
                isEn
                  ? "Local-redacted resume text imported (0 raw sensitive terms or rule maps uploaded)."
                  : "已在浏览器本地完成脱敏并保存至分身证据库（未上传原始敏感字、原文件名或替换规则）。",
              );
              if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
                window.dispatchEvent(new Event("interview-context-changed"));
              }
              return refresh();
            })
            .catch((err) => {
              const detail = normalizeError(err).message || (isEn ? "Request failed." : "请求失败");
              setStatusMsg(
                isEn
                  ? `Resume import failed (not saved): ${detail}`
                  : `简历导入失败（未保存）：${detail}`,
              );
            });
        }}
      />
    </div>
  );
}

export default TwinProfile;
