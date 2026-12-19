import { useLocalSpeech } from "../voice/useLocalSpeech";
import { useState } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { Cpu, FileUp, Volume2 } from "lucide-react";
import { api } from "../../api/client";
import { JdBattlegroundCard, type JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import { MetricWatercolorBrush } from "../kit/ConsoleArtwork";
import {
  GenerationProvenancePill,
  humanizeInlineTokens,
  humanizeInternalEnum,
} from "../kit/EditorialProvenance";
import type {
  TwinHabitItem,
  TwinProfileData,
  TwinSpokenNarratives,
} from "./twinTypes";

interface TwinProjectsTabProps {
  profile: TwinProfileData | null;
  narratives: TwinSpokenNarratives | null;
  effectiveNarratives: TwinSpokenNarratives;
  jdBattleground: JdBattlegroundCardData | null;
  onJdBattlegroundChange: (next: JdBattlegroundCardData) => void;
  onStatusMsg: (msg: string) => void;
  onTriggerDirectUpload: () => void;
  uploadingDirect: boolean;
  onDismissHabit: (memoryId: number) => Promise<void>;
  dismissingHabitId?: number | null;
  onStartVoiceMock?: (durationMinutes: 15 | 30 | 45) => void;
  isEn: boolean;
  isStrictMobile: boolean;
  canRepoScan?: boolean;
}

export function TwinProjectsTab({
  profile,
  narratives,
  effectiveNarratives,
  jdBattleground,
  onJdBattlegroundChange,
  onStatusMsg,
  onTriggerDirectUpload,
  uploadingDirect,
  onDismissHabit,
  dismissingHabitId = null,
  onStartVoiceMock,
  isEn,
  isStrictMobile,
  canRepoScan = true,
}: TwinProjectsTabProps) {
  const inRouter = useInRouterContext();
  const [narrativeTab, setNarrativeTab] = useState<"1m" | "3m" | "10m">("1m");
  const [jdComposerOpen, setJdComposerOpen] = useState(false);
  const [jdDraft, setJdDraft] = useState("");
  const [jdAnalyzing, setJdAnalyzing] = useState(false);
  const [deepResearchStatus, setDeepResearchStatus] = useState<string | null>(null);

  const activeNarrativeText =
    narrativeTab === "1m"
      ? effectiveNarratives.pitch_1m || ""
      : narrativeTab === "3m"
        ? effectiveNarratives.narrative_3m || ""
        : effectiveNarratives.deep_dive_10m || "";

  const speech = useLocalSpeech(narratives ? humanizeInlineTokens(activeNarrativeText, isEn) : "", isEn);

  async function handleAnalyzeJd() {
    if (!jdDraft.trim() || jdAnalyzing) return;
    setJdAnalyzing(true);
    try {
      const res = await api.post<JdBattlegroundCardData>("/twin/jd-battleground", {
        jd_text: jdDraft.trim(),
      });
      onJdBattlegroundChange({
        ...res,
        type: "jd_battleground_card",
      });
    } catch {
      onStatusMsg(
        isEn
          ? "JD analysis endpoint unavailable; verify local model credentials."
          : "JD 战况推演暂不可用，请检查本地模型凭据或稍后重试。",
      );
    } finally {
      setJdAnalyzing(false);
    }
  }

  function handleTriggerRemoteDeepResearch() {
    setDeepResearchStatus(
      isEn
        ? "Code sync is not available from this page. Import an approved project card in Library. Existing records remain readable."
        : "此页面暂不支持源码同步。请在资料库导入已授权的项目卡；已有记录仍可查看。",
    );
  }

  const blocks = profile?.blocks || {
    target_focus: [],
    project_chips: [],
    combat_power: [],
    pinned_habits: [],
  };
  const habits: TwinHabitItem[] = profile?.habits || [];

  const homeCount = jdBattleground ? jdBattleground.green_home.length : null;
  const transferCount = jdBattleground ? jdBattleground.yellow_defense.length : null;
  const gapCount = jdBattleground ? jdBattleground.red_danger.length : null;
  const unknownSummary = isEn ? "No analysis available." : "尚无分析结果。";
  const homeSummary = jdBattleground?.green_home[0]?.requirement || unknownSummary;
  const transferSummary = jdBattleground?.yellow_defense[0]?.requirement || unknownSummary;
  const gapSummary = jdBattleground?.red_danger[0]?.requirement || unknownSummary;
  const reverseIntakeLabel = canRepoScan
    ? isEn ? "Add project context →" : "补充项目事实 →"
    : isEn ? "Add case context →" : "补充案例经历 →";
  const intakeUrl = "/chat?" + new URLSearchParams({
    topic: canRepoScan
      ? isEn
        ? "Help me describe a project. First ask what I was responsible for, then ask about trade-offs and results."
        : "我想补充一段项目经历。请先问我负责了什么，再逐步追问技术取舍和结果。"
      : isEn
        ? "Help me structure a business case or PEI story. Start with business context and goal, then probe my analysis, numbers, and personal role."
        : "我想补充一段商业案例或 PEI 领导力经历。请先问我业务背景与目标，再逐步追问分析方法、量化成果与个人贡献。",
  });

  const blockDefs: Array<{ key: keyof typeof blocks; title: string }> = [
    { key: "target_focus", title: isEn ? "Target Focus" : "求职靶心" },
    {
      key: "project_chips",
      title: canRepoScan
        ? isEn ? "Project Chips" : "项目底牌"
        : isEn ? "Case & Project Cards" : "商业案例底牌",
    },
    { key: "combat_power", title: isEn ? "Combat Power" : "真实战力" },
    { key: "pinned_habits", title: isEn ? "Pinned Habits" : "盯防病灶" },
  ];

  const fallbackEmpty = isEn
    ? "Not yet recorded — supplement via chat or resume import."
    : "暂未收录，可在对话或导入简历后自动补齐";

  return (
    <div className="ib-v5-twin-stack" data-testid="twin-projects-tab">
      {/* Direct Material Upload Card (Zero NDA Modal) */}
      <section className="ib-v5-focal-card ib-v5-direct-upload-card" data-testid="twin-direct-upload-card">
        <div className="ib-v5-section-head">
          <div>
            <h2 className="ib-v5-focal-title">
              {canRepoScan
                ? isEn ? "Import Resume, Project Docs, or Interview Notes" : "直接导入简历、项目文档或面经"
                : isEn ? "Import Resume, Case Decks, or Interview Notes" : "直接导入简历、商业案例文稿或面经"}
            </h2>
            <p className="ib-v5-domains-sub">
              {canRepoScan
                ? isEn
                  ? "Select a file to parse directly into your prep dossier — no redaction modal barrier."
                  : "选择文件后直接解析入档，导入完成后自动关联到备战档案与面经追问上下文。"
                : isEn
                  ? "Upload your resume, PPTX case deck, or interview notes to tailor PEI and case coaching."
                  : "上传简历、PPTX 案例文稿或面经，解析后自动关联到备战档案与 PEI / 案例追问上下文。"}
            </p>
          </div>
          <div className="ib-v5-hub-toolbar">
            {canRepoScan && (
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--sm"
                data-testid="twin-remote-deep-research-btn"
                onClick={handleTriggerRemoteDeepResearch}
              >
                <Cpu size={14} aria-hidden="true" />
                <span>{isEn ? "Code sync info" : "源码同步说明"}</span>
              </button>
            )}
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
              data-testid="twin-direct-upload-btn"
              disabled={uploadingDirect}
              onClick={onTriggerDirectUpload}
            >
              <FileUp size={14} aria-hidden="true" />
              <span>
                {uploadingDirect
                  ? isEn
                    ? "Importing…"
                    : "正在解析…"
                  : isEn
                    ? "Choose File"
                    : "选择文件"}
              </span>
            </button>
          </div>
        </div>
        <div className="ib-v5-direct-upload-formats cp-tabular">
          {canRepoScan
            ? isEn ? "Supports .md · .txt · .pdf · .docx · .pptx · .zip (self-hosted only)" : "支持 .md · .txt · .pdf · .docx · .pptx · .zip（仅本机自托管）"
            : isEn ? "Supports .pdf · .pptx · .docx · .md · .txt" : "支持 .pdf · .pptx · .docx · .md · .txt"}
        </div>
        {deepResearchStatus ? (
          <div className="ib-v5-section-sub" role="status" data-testid="twin-deep-research-status">
            {deepResearchStatus}
          </div>
        ) : null}
      </section>

      {/* Compact 1-Row 30-Q Project Defense Readiness Bar */}
      <section className="ib-v32-defense-bar" data-testid="twin-followup30-gate">
        <div className="ib-v32-defense-left">
          <strong className="ib-v32-defense-title">
            {canRepoScan
              ? isEn ? "30-Q Project Defense Line" : "30 问项目追问防线"
              : isEn ? "30-Q Case & PEI Defense Line" : "30 问案例与 PEI 追问防线"}
          </strong>
          <span className="ib-v32-status-chip is-warn">
            {isEn ? "Readiness not assessed" : "答题就绪情况未验证"}
          </span>
        </div>
        {inRouter ? (
          <Link
            to={intakeUrl}
            className="ib-v32-quiet-action"
            data-testid="twin-jump-reverse-intake-btn"
          >
            {reverseIntakeLabel}
          </Link>
        ) : (
          <a
            href={intakeUrl}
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
          {profile.latest_voice_report.skill_assessments &&
          profile.latest_voice_report.skill_assessments.length > 0 ? (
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

      {/* 1 / 3 / 10 Minute Spoken Narratives */}
      <section className="ib-v5-card ib-v32-narrative-card" data-testid="twin-narratives-panel">
        <span className="ib-v5-domains-sub">
          {canRepoScan
            ? isEn ? "Project materials · source requires verification" : "项目材料 · 来源需核对"
            : isEn ? "Case & experience materials · source requires verification" : "案例与经历材料 · 来源需核对"}
        </span>
        <div className="ib-v32-narrative-top">
          <div
            className="ib-v32-narrative-tabs"
            role="tablist"
            aria-label={isEn ? "Spoken narrative tiers" : "三档项目讲述稿"}
          >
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
              disabled={!narratives || !activeNarrativeText.trim()}
              onClick={speech.toggle}
            >
              <Volume2 size={14} aria-hidden="true" />
              <span>
                {speech.status === "starting" ? (isEn ? "Cancel" : "取消朗读") : speech.active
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

        {speech.notice && <p role="status">{speech.notice}</p>}
        <p className="ib-v32-narrative-body" data-testid="twin-narrative-active-body">
          {humanizeInlineTokens(activeNarrativeText, isEn)}
        </p>

        {(effectiveNarratives.evidence_refs ?? []).length > 0 ? (
          <details data-testid="twin-evidence-disclosure-pill">
            <summary>
              {isEn
                ? "Recorded source references (not independently verified)"
                : "记录的来源引用（未经独立核实）"}
            </summary>
            <ul data-testid="twin-evidence-disclosure-pill-list">
              {effectiveNarratives.evidence_refs?.map((ref, index) => (
                <li key={`${ref}-${index}`}>
                  {ref === "code_ast"
                    ? isEn
                      ? "Legacy source label; location unknown"
                      : "历史来源标签，具体位置未知"
                    : /^(?:ProjectCard:|card_|#)/i.test(ref)
                      ? isEn
                        ? `Project card material ${index + 1}`
                        : `项目卡材料 ${index + 1}`
                      : /^Memory:/i.test(ref)
                        ? isEn
                          ? "Recorded memory"
                          : "历史记忆记录"
                        : ref}
                </li>
              ))}
            </ul>
          </details>
        ) : (
          <p className="ib-v5-domains-sub">
            {isEn ? "No traceable source recorded." : "尚无可追溯来源。"}
          </p>
        )}
      </section>

      {/* JD Match Summary & Analyzer */}
      <section className="ib-v5-memory-section" aria-label={isEn ? "Target JD Benchmark" : "目标岗位 JD 对标"}>
        <div className="ib-v5-domains-head">
          <h3 className="ib-v5-section-serif">{isEn ? "Target JD Benchmark" : "目标岗位 JD 对标"}</h3>
          <button
            type="button"
            className="ib-v5-btn ib-v5-btn--sm"
            data-testid="twin-toggle-jd-composer-btn"
            onClick={() => setJdComposerOpen((v) => !v)}
          >
            {jdComposerOpen
              ? isEn
                ? "Close JD Box"
                : "收起 JD 输入"
              : isEn
                ? "Benchmark Target JD"
                : "对标新岗位 JD"}
          </button>
        </div>

        <div className="ib-v32-jd-trio">
          <article className="ib-v5-card ib-v32-jd-mini-card">
            <div className="ib-v32-jd-mini-head">
              <strong>{isEn ? "Home Turf" : "主场优势"}</strong>
              {homeCount == null ? (
                <span>{isEn ? "Unknown" : "未知"}</span>
              ) : (
                <MetricWatercolorBrush value={homeCount} tone="celadon" />
              )}
            </div>
            <p className="ib-v32-jd-mini-desc">{homeSummary}</p>
          </article>
          <article className="ib-v5-card ib-v32-jd-mini-card">
            <div className="ib-v32-jd-mini-head">
              <strong>{isEn ? "Transfer Framing" : "迁移话术"}</strong>
              {transferCount == null ? (
                <span>{isEn ? "Unknown" : "未知"}</span>
              ) : (
                <MetricWatercolorBrush value={transferCount} tone="amber" />
              )}
            </div>
            <p className="ib-v32-jd-mini-desc">{transferSummary}</p>
          </article>
          <article className="ib-v5-card ib-v32-jd-mini-card">
            <div className="ib-v32-jd-mini-head">
              <strong>{isEn ? "Gaps to Drill" : "待补盲区"}</strong>
              {gapCount == null ? (
                <span>{isEn ? "Unknown" : "未知"}</span>
              ) : (
                <MetricWatercolorBrush value={gapCount} tone="cinnabar" />
              )}
            </div>
            <p className="ib-v32-jd-mini-desc">{gapSummary}</p>
          </article>
        </div>

        {(jdComposerOpen || Boolean(jdBattleground)) && (
          <div className="ib-v5-card" data-testid="twin-jd-battleground-section">
            <div className="ib-v5-section-head">
              <h4 className="ib-v5-section-title">
                {isEn ? "Benchmark Target JD" : "对标目标岗位 JD"}
              </h4>
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
                data-testid="twin-analyze-jd-btn"
                disabled={jdAnalyzing || !jdDraft.trim()}
                onClick={() => void handleAnalyzeJd()}
              >
                {jdAnalyzing
                  ? isEn
                    ? "Analyzing…"
                    : "正在推演…"
                  : isEn
                    ? "Generate Match Map"
                    : "生成战况对标"}
              </button>
            </div>
            <textarea
              rows={isStrictMobile ? 4 : 3}
              className="cp-exam-textarea"
              aria-label={isEn ? "Paste target JD" : "粘贴目标岗位 JD"}
              placeholder={
                canRepoScan
                  ? isEn
                    ? "Paste full target Job Description here..."
                    : "粘贴完整目标岗位 JD，自动对齐你的代码与口述依据…"
                  : isEn
                    ? "Paste full target Job Description here..."
                    : "粘贴完整目标岗位 JD，自动对齐你的商业案例与口述依据…"
              }
              value={jdDraft}
              onChange={(e) => setJdDraft(e.target.value)}
            />
            {jdBattleground ? (
              <JdBattlegroundCard
                block={jdBattleground}
                language={isEn ? "en" : "zh-CN"}
                onStartMock={(mins) => onStartVoiceMock?.(mins)}
              />
            ) : null}
          </div>
        )}
      </section>

      {/* Delivery Habits Watchlist */}
      <section className="ib-v5-memory-section" data-testid="twin-delivery-habits">
        <h3 className="ib-v5-section-serif">
          {isEn ? "Delivery Habits Watchlist" : "表达习惯盯防清单"}
        </h3>
        {habits.length === 0 ? (
          <p className="ib-v5-domains-sub">
            {isEn ? "No active delivery habits." : "当前暂无盯防中的表达习惯。"}
          </p>
        ) : (
          <div className="ib-v5-dossier-table">
            {habits.map((h) => (
              <div key={h.memory_id} className="ib-v5-dossier-row">
                <span className="ib-v5-dossier-cat">
                  {humanizeInternalEnum(h.status, isEn)}
                </span>
                <div className="ib-v5-dossier-val">
                  <strong>{h.label || humanizeInternalEnum(h.habit_id, isEn)}</strong>
                  {h.quote ? ` — 「${h.quote}」` : ""}
                </div>
                <div className="ib-v5-dossier-actions">
                  <button
                    type="button"
                    className="ib-v5-text-action is-muted"
                    data-testid={`twin-dismiss-habit-${h.memory_id}`}
                    disabled={dismissingHabitId !== null}
                    onClick={() => void onDismissHabit(h.memory_id)}
                  >
                    {dismissingHabitId === h.memory_id
                      ? isEn
                        ? "Saving…"
                        : "提交中…"
                      : isEn
                        ? "Inaccurate"
                        : "这条不准"}
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Collapsible 4-Block Summary */}
      <details className="ib-v32-dossier-fold">
        <summary className="ib-v32-dossier-summary">
          <span>
            {isEn ? "Inspect 4-block context card summary" : "展开查看四区块上下文摘要"}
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
        </div>
      </details>
    </div>
  );
}
