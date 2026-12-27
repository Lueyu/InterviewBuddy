import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import type { PodcastEpisode } from "../../api/podcasts";
import { useLocale } from "../../i18n";
import {
  invalidateTwinAndLibrary,
  useAppQuery,
  useOptionalQueryClient,
} from "../../query/client";
import { librarySummaryQuery } from "../../query/keys";
import { DegradedNoLlmBanner } from "../kit/EditorialProvenance";
import { SkeletonRows } from "../kit/MotionFeedback";
import { resolvePodcastPlaybackTier, type PodcastPlaybackTierMeta } from "../../podcasts/library/model";

interface TraceableSourceItem {
  sourceId: string;
  kind: "note" | "project" | "set";
  kindLabel: string;
  title: string;
  updatedAt: string;
  to: string;
}

interface CommuteSynthesizeResponse {
  ok?: boolean;
  saved_to_bank?: boolean;
  requires_bank_confirmation?: boolean;
  question_id?: number | null;
  episode_id?: number | null;
  title?: string;
  topic?: string;
  status?: PodcastEpisode["status"];
  audio_status?: string;
  tts_configured?: boolean;
  offline_cached?: boolean;
  script?: string;
  script_preview?: string;
  draft_receipt?: Record<string, unknown>;
  generation_mode?: string | null;
  degraded?: boolean | null;
  degraded_reason?: string | null;
}

interface CommutePreviewDraft {
  topic: string;
  title: string;
  script: string;
  script_preview: string;
  draft_receipt: Record<string, unknown>;
}

function tierStatusExplanation(
  tierMeta: PodcastPlaybackTierMeta,
  ttsConfigured: boolean,
  english: boolean,
): string {
  if (tierMeta.tier === "cached_offline") {
    return english
      ? "Saved on this device — ready for offline playback"
      : "已保存至本机缓存，可离线播放";
  }
  if (tierMeta.tier === "playable_online") {
    return english
      ? "Online stream available — not cached offline on this device"
      : "在线音频已就绪（尚未缓存至本机离线）";
  }
  if (tierMeta.tier === "synthesizing_audio") {
    return english
      ? "Audio is currently synthesizing — playback not ready yet"
      : "正在合成音频，暂不可播放";
  }
  if (!ttsConfigured) {
    return english
      ? "Voice not configured. Transcript only."
      : "未配置音色，仅可阅读逐字稿";
  }
  return english
    ? "Script draft only — audio has not been synthesized yet"
    : "仅生成讲稿草稿，音频尚未合成";
}

export default function CommuteSourceSynthesizer({
  defaultOpen = false,
  expanded: controlledExpanded,
  onExpandedChange,
  hideCollapsedOnMobile = false,
}: {
  defaultOpen?: boolean;
  expanded?: boolean;
  onExpandedChange?: (open: boolean) => void;
  hideCollapsedOnMobile?: boolean;
}) {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const queryClient = useOptionalQueryClient();
  const summaryQuery = useAppQuery(librarySummaryQuery());
  const summary = summaryQuery.data;
  const summaryLoading = summaryQuery.isPending && !summary;

  const [internalExpanded, setInternalExpanded] = useState(defaultOpen);
  const expanded = controlledExpanded ?? internalExpanded;
  const setExpanded = (next: boolean | ((prev: boolean) => boolean)) => {
    const resolved = typeof next === "function" ? next(expanded) : next;
    if (controlledExpanded === undefined) setInternalExpanded(resolved);
    onExpandedChange?.(resolved);
  };
  const [sourceQuery, setSourceQuery] = useState("");
  const [selectedSourceId, setSelectedSourceId] = useState<string | null>(null);
  const [commuteTopicInput, setCommuteTopicInput] = useState("");
  const [topicTouched, setTopicTouched] = useState(false);
  const [synthesizingPodcast, setSynthesizingPodcast] = useState(false);
  const [confirmingBankSave, setConfirmingBankSave] = useState(false);
  const [podcastStatus, setPodcastStatus] = useState<string | null>(null);
  const [commutePreviewDraft, setCommutePreviewDraft] = useState<CommutePreviewDraft | null>(null);
  const [podcastDegraded, setPodcastDegraded] = useState<{
    generation_mode?: string | null;
    degraded?: boolean | null;
    degraded_reason?: string | null;
  }>({});
  const sourceBtnRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const userSelectedSourceRef = useRef(false);

  useEffect(() => {
    if (!defaultOpen || controlledExpanded !== undefined) return;
    setInternalExpanded(true);
  }, [controlledExpanded, defaultOpen]);

  const summarySources = summary?.sources;
  const sourceItems = useMemo<TraceableSourceItem[]>(() => {
    if (!Array.isArray(summarySources)) return [];
    return summarySources.map((src) => ({
      sourceId: src.source_id,
      kind: src.kind,
      kindLabel:
        src.kind === "note"
          ? english ? "Study Note" : "学习笔记"
          : src.kind === "project"
            ? english ? "Project" : "项目摘要"
            : english ? "Interview Set" : "面经合集",
      title: src.title,
      updatedAt: src.updated_at ? String(src.updated_at).slice(0, 10) : "",
      to:
        src.to ||
        (src.kind === "note"
          ? "/library/materials?tab=notes"
          : src.kind === "project"
            ? "/library/projects"
            : "/library/questions?tab=extract"),
    }));
  }, [english, summarySources]);

  const filteredSources = useMemo(() => {
    const q = sourceQuery.trim().toLowerCase();
    if (!q) return sourceItems;
    return sourceItems.filter(
      (item) =>
        item.title.toLowerCase().includes(q) ||
        item.sourceId.toLowerCase().includes(q) ||
        item.kindLabel.toLowerCase().includes(q),
    );
  }, [sourceItems, sourceQuery]);

  const selectedSource = useMemo(
    () =>
      filteredSources.find((item) => item.sourceId === selectedSourceId) ??
      sourceItems.find((item) => item.sourceId === selectedSourceId) ??
      filteredSources[0] ??
      null,
    [filteredSources, selectedSourceId, sourceItems],
  );

  useEffect(() => {
    const preferred = userSelectedSourceRef.current ? selectedSource : filteredSources[0] ?? null;
    if (!preferred) return;
    if (selectedSourceId !== preferred.sourceId) {
      setSelectedSourceId(preferred.sourceId);
    }
    if (!topicTouched && commuteTopicInput !== preferred.title.slice(0, 160)) {
      setCommuteTopicInput(preferred.title.slice(0, 160));
    }
  }, [commuteTopicInput, filteredSources, selectedSource, selectedSourceId, topicTouched]);

  const selectSource = (item: TraceableSourceItem) => {
    userSelectedSourceRef.current = true;
    setSelectedSourceId(item.sourceId);
    setCommuteTopicInput(item.title.slice(0, 160));
    setTopicTouched(false);
  };

  const handleSourceKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (filteredSources.length === 0) return;
    let targetIndex = -1;
    if (event.key === "ArrowDown") targetIndex = (index + 1) % filteredSources.length;
    else if (event.key === "ArrowUp") targetIndex = (index - 1 + filteredSources.length) % filteredSources.length;
    else if (event.key === "Home") targetIndex = 0;
    else if (event.key === "End") targetIndex = filteredSources.length - 1;
    if (targetIndex >= 0) {
      event.preventDefault();
      const target = filteredSources[targetIndex];
      selectSource(target);
      sourceBtnRefs.current[target.sourceId]?.focus?.();
    }
  };

  const projectSourceCount = sourceItems.filter((item) => item.kind === "project").length;
  const isProjectOnlyLibrary =
    projectSourceCount > 0 && sourceItems.every((item) => item.kind === "project");

  const draftTopic =
    commuteTopicInput.trim() ||
    selectedSource?.title.slice(0, 160) ||
    text("Agent 核心架构薄弱项复盘", "Agent Core Architecture Gap Review");

  async function handleSynthesizeCommutePodcast(confirmSaveQuestion = false) {
    if (synthesizingPodcast || confirmingBankSave) return;
    const draft = confirmSaveQuestion ? commutePreviewDraft : null;
    if (confirmSaveQuestion && !draft) return;
    if (confirmSaveQuestion) setConfirmingBankSave(true);
    else setSynthesizingPodcast(true);
    setPodcastStatus(null);
    const effectiveTopic = draft?.topic ?? draftTopic;
    try {
      const res = await api.post<CommuteSynthesizeResponse>("/podcasts/commute", {
        topic: effectiveTopic,
        duration_minutes: 8,
        language: english ? "en" : "zh",
        confirm_save_question: confirmSaveQuestion,
        preview: draft ? { title: draft.title, script: draft.script, draft_receipt: draft.draft_receipt } : undefined,
      });
      setPodcastDegraded({
        generation_mode: res.generation_mode,
        degraded: res.degraded,
        degraded_reason: res.degraded_reason,
      });
      if (res.ok === false || res.degraded || res.generation_mode === "degraded_no_llm") {
        setCommutePreviewDraft(null);
        setPodcastStatus(
          res.degraded_reason === "LLM_USAGE_UNAVAILABLE"
            ? text(
                "模型没有返回有效用量。讲稿未保存，音频未合成。请检查模型服务后重试。",
                "The model returned no valid usage. No script was saved or audio generated.",
              )
            : text(
                "讲稿生成失败，未保存到题库，也未合成音频。请检查模型配置后重试。",
                "Could not generate the script. Nothing was saved or synthesized.",
              ),
        );
        return;
      }
      const resolvedTitle = res.title || effectiveTopic;
      if (res.requires_bank_confirmation || res.saved_to_bank === false) {
        if (!res.script || !res.title || !res.draft_receipt) {
          setPodcastStatus(text("预览不完整，请刷新后重新生成。", "Incomplete preview. Refresh and try again."));
          return;
        }
        setCommutePreviewDraft({
          topic: effectiveTopic,
          title: resolvedTitle,
          script: res.script,
          script_preview: res.script_preview || res.script.slice(0, 360),
          draft_receipt: res.draft_receipt,
        });
        setPodcastStatus(
          english
            ? `Generated temporary script draft "${resolvedTitle}". Confirm below to save.`
            : `已生成临时讲稿草稿《${resolvedTitle}》，尚未写入私题库。如需归档并加入播客列表，请在下方确认。`,
        );
      } else {
        setCommutePreviewDraft(null);
        const tierMeta = resolvePodcastPlaybackTier(
          { status: res.status || "draft", audio_expired: false, audio_expires_at: null },
          { offlineCached: Boolean(res.offline_cached) },
        );
        if (tierMeta.tier === "synthesizing_audio") {
          setPodcastStatus(
            english
              ? `Saved "${resolvedTitle}" and queued audio synthesis.`
              : `已保存《${resolvedTitle}》并进入音频合成中，完成后可云端播放。`,
          );
        } else if (tierMeta.tier === "playable_online") {
          setPodcastStatus(
            english
              ? `Saved "${resolvedTitle}" — playable online.`
              : `已保存《${resolvedTitle}》，当前为云端可播状态。`,
          );
        } else {
          const audio =
            res.audio_status === "audio_config_unavailable"
              ? text("语音服务暂不可用，可以阅读逐字稿。", "Audio service unavailable. Transcript ready.")
              : tierStatusExplanation(tierMeta, Boolean(res.tts_configured), english);
          setPodcastStatus(text(`已保存讲稿草稿《${resolvedTitle}》。${audio}`, `Saved script draft "${resolvedTitle}". ${audio}`));
        }
        if (queryClient) invalidateTwinAndLibrary(queryClient);
        else void summaryQuery.refetch();
      }
    } catch (err) {
      setPodcastStatus(
        err instanceof Error && err.message
          ? english
            ? `Generation failed: ${err.message}`
            : `合成未完成：${err.message}`
          : text(
              "生成通勤播客讲稿失败，请先确认已在设置中配置可用模型。",
              "Failed to generate commute podcast script. Check your model setup in Settings.",
            ),
      );
    } finally {
      setSynthesizingPodcast(false);
      setConfirmingBankSave(false);
    }
  }

  return (
    <section
      className={`ial-panel cp-commute-synth-panel${expanded ? " is-expanded" : ""}${hideCollapsedOnMobile ? " is-mobile-delegated" : ""}`}
      aria-label={text("挑选资料合成通勤播客", "Synthesize commute podcast from sources")}
      data-testid="commute-source-synthesizer"
    >
      <div className="cp-commute-synth-head">
        <div>
          <h2>{text("挑选资料合成通勤讲稿", "Synthesize Script From Library Sources")}</h2>
          <p className="ial-muted">
            {text(
              "从你的笔记、项目档案或面经合集挑选来源，一键生成单人或双人对谈讲稿。",
              "Pick a note, project dossier, or interview set to draft an 8-minute commute episode.",
            )}
          </p>
        </div>
        <button
          type="button"
          className="ial-button"
          aria-expanded={expanded}
          data-testid="commute-synth-toggle"
          onClick={() => setExpanded((open) => !open)}
        >
          {expanded ? text("收起选题面板", "Hide Composer") : text("挑选来源生成新节目", "Compose New Episode")}
        </button>
      </div>

      {expanded ? (
        <div className="cp-commute-synth-body">
          <div className="cp-commute-synth-search-row">
            <input
              type="search"
              className="cp-lib-source-search"
              data-testid="library-source-search"
              value={sourceQuery}
              onChange={(event) => setSourceQuery(event.target.value)}
              placeholder={text("搜索来源标题或编号…", "Search source title or ID…")}
              aria-label={text("搜索个人资料来源", "Search personal library sources")}
            />
            <Link to="/library/materials?tab=docs" className="ial-button">
              {text("管理资料库", "Manage Materials")}
            </Link>
          </div>

          {sourceItems.length === 0 ? (
            <div data-testid="library-source-list">
              {summaryLoading ? (
                <SkeletonRows
                  rows={3}
                  compact
                  label={text("正在读取可回查来源…", "Loading traceable sources…")}
                />
              ) : (
                <div className="cp-lib-source-empty" data-testid="library-source-empty">
                  {text(
                    "暂无个人笔记或项目来源。先去资料库导入文档或沉淀项目卡片，也可直接在下方输入主题合成。",
                    "No notes or project sources yet. Import materials or enter a topic below directly.",
                  )}
                </div>
              )}
            </div>
          ) : (
            <>
              {isProjectOnlyLibrary ? (
                <p className="ial-muted" data-testid="library-source-project-only-note">
                  {text(
                    "当前共有项目摘要来源，可直接选中作为通勤复盘播客素材。",
                    "Project dossiers are ready to select as commute podcast sources.",
                  )}
                </p>
              ) : null}
              <div
                className="cp-lib-source-list"
                role="listbox"
                aria-label={text("可回查资料来源列表", "Traceable sources")}
                data-testid="library-source-list"
              >
                {filteredSources.map((item, idx) => {
                  const selected = selectedSource?.sourceId === item.sourceId;
                  return (
                    <div key={item.sourceId} className="cp-lib-source-item-wrap">
                      <button
                        ref={(el) => {
                          sourceBtnRefs.current[item.sourceId] = el;
                        }}
                        type="button"
                        role="option"
                        aria-selected={selected}
                        aria-pressed={selected}
                        data-testid={`library-source-item-${item.sourceId}`}
                        className={`cp-lib-source-item${selected ? " is-selected" : ""}`}
                        onClick={() => selectSource(item)}
                        onKeyDown={(event) => handleSourceKeyDown(event, idx)}
                      >
                        <span className="cp-lib-source-id cp-tabular">{item.sourceId}</span>
                        <span className="cp-lib-source-kind">{item.kindLabel}</span>
                        <span className="cp-lib-source-title">{item.title}</span>
                        {item.updatedAt ? (
                          <span className="cp-lib-source-date cp-tabular">{item.updatedAt}</span>
                        ) : null}
                      </button>
                      <Link
                        to={item.to}
                        className="cp-lib-source-open"
                        data-testid={`library-source-link-${item.sourceId}`}
                      >
                        {text("查看原文", "Open")}
                      </Link>
                    </div>
                  );
                })}
              </div>
            </>
          )}

          {selectedSource ? (
            <div className="ial-muted" data-testid="commute-selected-source">
              {text("当前已选来源：", "Selected source: ")}
              <strong className="cp-tabular">{selectedSource.sourceId}</strong> · {selectedSource.title}
            </div>
          ) : null}

          <div className="cp-commute-topic-bar">
            <input
              type="text"
              className="cp-commute-topic-input"
              data-testid="commute-topic-input"
              value={commuteTopicInput}
              onChange={(event) => {
                setCommuteTopicInput(event.target.value);
                setTopicTouched(true);
              }}
              placeholder={text(
                "输入播客主题（默认带入已选来源标题）…",
                "Enter episode topic (defaults to selected source)…",
              )}
              aria-label={text("通勤播客主题", "Commute podcast topic")}
            />
            <button
              type="button"
              className="ial-button ial-primary"
              data-testid="library-synthesize-commute-podcast-btn"
              disabled={synthesizingPodcast || confirmingBankSave}
              onClick={() => void handleSynthesizeCommutePodcast(false)}
            >
              {synthesizingPodcast
                ? text("正在生成讲稿…", "Synthesizing…")
                : text("生成通勤播客讲稿", "Generate Script")}
            </button>
          </div>

          {podcastDegraded.degraded || podcastDegraded.generation_mode === "degraded_no_llm" ? (
            <DegradedNoLlmBanner
              generationMode={podcastDegraded.generation_mode}
              degraded={podcastDegraded.degraded}
              degradedReason={podcastDegraded.degraded_reason}
            />
          ) : null}

          {podcastStatus ? (
            <p className="cp-commute-status" role="status" data-testid="commute-podcast-status">
              {podcastStatus}
            </p>
          ) : null}

          {commutePreviewDraft ? (
            <div className="cp-commute-preview" data-testid="commute-bank-confirmation-banner">
              <strong>{commutePreviewDraft.title}</strong>
              <pre className="cp-commute-preview-script" data-testid="commute-script-preview">
                {commutePreviewDraft.script || commutePreviewDraft.script_preview}
              </pre>
              <div className="ial-actions">
                <button
                  type="button"
                  className="ial-button ial-primary"
                  data-testid="commute-confirm-save-bank-btn"
                  disabled={confirmingBankSave}
                  onClick={() => void handleSynthesizeCommutePodcast(true)}
                >
                  {confirmingBankSave
                    ? text("正在写入私题库…", "Saving…")
                    : text("确认写入私题库", "Save to Private Bank")}
                </button>
                <button
                  type="button"
                  className="ial-button"
                  data-testid="commute-dismiss-preview-btn"
                  disabled={confirmingBankSave}
                  onClick={() => {
                    setCommutePreviewDraft(null);
                    setPodcastStatus(null);
                    setPodcastDegraded({});
                  }}
                >
                  {text("暂不保存", "Discard")}
                </button>
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
