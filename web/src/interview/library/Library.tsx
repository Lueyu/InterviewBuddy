import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Link, Navigate, useParams } from "react-router-dom";
import { authApi } from "../../api/auth";
import { api, getWorkspace, type ExamHistoryPage } from "../../api/client";
import { podcastApi, type PodcastEpisode, type PodcastLibrary } from "../../api/podcasts";
import { useLocale } from "../../i18n";
import { LibraryReelWaveDoodle } from "../kit/ConsoleArtwork";
import { DegradedNoLlmBanner } from "../kit/EditorialProvenance";
import { LiveWaveform } from "../kit/MotionFeedback";
import { useIsMobile } from "../mobile/useMobileViewport";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { SwipeCardDeck } from "../mobile/SwipeCardDeck";
import { useOnboarding } from "../onboarding/OnboardingContext";
import Questions from "./Questions";
import { History, Materials, Projects, type StudyNoteSummary } from "./Collections";
import InterviewNotes, {
  type AdmittedCurationPayload,
  type InterviewSet,
} from "./InterviewNotes";
import LongTermMemorySection, {
  isDurableMemory,
  resolveMemoryTier,
  type MemoryListPayload,
} from "./LongTermMemorySection";
import { ButtonLink, Icon, type Items, useRead } from "./ui";
import {
  canPreview,
  duration,
  isEpisodeCachedOffline,
  readyEpisodes,
  resolvePodcastPlaybackTier,
  type PodcastPlaybackTierMeta,
} from "../../podcasts/library/model";

interface ProjectSummaryItem {
  id: number;
  name?: string;
  description?: string | null;
  updated_at?: string | null;
  last_scanned_at?: string | null;
}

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
  generation_mode?: string | null;
  degraded?: boolean | null;
  degraded_reason?: string | null;
}

interface CommutePreviewDraft {
  topic: string;
  title: string;
  script: string;
  script_preview: string;
  tts_configured: boolean;
  audio_status: string;
}

const sections = [
  {
    id: "memory",
    titleZh: "长期记忆",
    titleEn: "Long-Term Memory",
    descriptionZh: "个人身份底线、求职目标、项目认知与学习偏好（支持直接编辑）",
    descriptionEn: "Core identity, career goals, project context & preferences (editable)",
    unitZh: "条记忆",
    unitEn: "memories",
    Component: LongTermMemorySection,
  },
  {
    id: "projects",
    titleZh: "经历与项目库",
    titleEn: "Projects & Experience",
    descriptionZh: "贴链接扫描与本地简历/ZIP 零落盘解析",
    descriptionEn: "Link scan & zero-storage resume/ZIP parsing",
    unitZh: "项经历",
    unitEn: "projects",
    Component: Projects,
  },
  {
    id: "questions",
    titleZh: "我的题库",
    titleEn: "Question Bank",
    descriptionZh: "题目、标签、难度与收藏",
    descriptionEn: "Questions, tags, difficulty & bookmarks",
    unitZh: "题",
    unitEn: "questions",
    Component: Questions,
  },
  {
    id: "notes",
    titleZh: "面经素材库",
    titleEn: "Interview Notes",
    descriptionZh: "AI 筛选真题、误筛找回与批量导入",
    descriptionEn: "AI-curated real questions, salvage & batch import",
    unitZh: "条真题",
    unitEn: "questions",
    Component: InterviewNotes,
  },
  {
    id: "materials",
    titleZh: "学习资料与播客",
    titleEn: "Materials & Podcasts",
    descriptionZh: "复习笔记、多格式参考资料库与通勤播客",
    descriptionEn: "Study notes, multi-format library & commute podcasts",
    unitZh: "份资料",
    unitEn: "items",
    Component: Materials,
  },
  {
    id: "history",
    titleZh: "评测历史",
    titleEn: "Assessment History",
    descriptionZh: "历次正式考试、模拟面试与评分报告",
    descriptionEn: "Past formal exams, mock interviews & score reports",
    unitZh: "次",
    unitEn: "runs",
    Component: History,
  },
] as const;

function tierBadgeToneClass(tier: PodcastPlaybackTierMeta["tier"]): string {
  if (tier === "cached_offline" || tier === "playable_online") return "cp-lib-badge-pass";
  if (tier === "synthesizing_audio") return "cp-lib-badge-partial";
  return "cp-lib-badge-neutral";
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
      ? "Audio not synthesized (TTS unconfigured) — transcript only"
      : "未配置语音服务，音频未合成，仅支持阅读逐字稿";
  }
  return english
    ? "Script draft only — audio has not been synthesized yet"
    : "仅生成讲稿草稿，音频尚未合成";
}

function LibraryHome() {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const { state: obState } = useOnboarding();
  const [generatingPack, setGeneratingPack] = useState(false);
  const [packMsg, setPackMsg] = useState<string | null>(null);
  const [sourceQuery, setSourceQuery] = useState("");
  const [selectedSourceId, setSelectedSourceId] = useState<string | null>(null);
  const [commuteTopicInput, setCommuteTopicInput] = useState("");
  const [topicTouched, setTopicTouched] = useState(false);
  const [synthesizingPodcast, setSynthesizingPodcast] = useState(false);
  const [confirmingBankSave, setConfirmingBankSave] = useState(false);
  const [podcastStatus, setPodcastStatus] = useState<string | null>(null);
  const [commutePreviewDraft, setCommutePreviewDraft] = useState<CommutePreviewDraft | null>(null);
  const [offlineCachedByEp, setOfflineCachedByEp] = useState<Record<number, boolean>>({});
  const [scriptSummaryByEp, setScriptSummaryByEp] = useState<Record<number, string>>({});
  const [scriptErrorByEp, setScriptErrorByEp] = useState<Record<number, string>>({});
  const [scriptDrawerEp, setScriptDrawerEp] = useState<PodcastEpisode | null>(null);
  const [mobileLibDrawerOpen, setMobileLibDrawerOpen] = useState(false);
  const [podcastDegraded, setPodcastDegraded] = useState<{
    generation_mode?: string | null;
    degraded?: boolean | null;
    degraded_reason?: string | null;
  }>({});
  const sourceBtnRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const userSelectedSourceRef = useRef(false);

  const audioCaps = useRead<{ tts_configured?: boolean }>("/audio/capabilities");
  const ttsConfigured = Boolean(audioCaps.data?.tts_configured);
  const memory = useRead<MemoryListPayload>("/memory");
  const projects = useRead<Items<ProjectSummaryItem>>("/projects");
  const bank = useRead<{ total: number }>("/bank?limit=1");
  const admitted = useRead<AdmittedCurationPayload>("/bank/curation/admitted");
  const sets = useRead<Items<InterviewSet>>("/bank/interview-sets");
  const materials = useRead<Items<StudyNoteSummary>>("/study/notes");
  const podcasts = useRead<PodcastLibrary>("/podcasts");
  const history = useRead<ExamHistoryPage>("/exams/history");

  const durableMemories = (memory.data?.items ?? []).filter(isDurableMemory);
  const coreMemoryCount = durableMemories.filter(
    (item) => resolveMemoryTier(item) === "core",
  ).length;
  const allEpisodes = podcasts.data?.episodes ?? [];
  const ready = readyEpisodes(allEpisodes);
  const previewable = allEpisodes.filter(canPreview);

  const notesCount =
    admitted.data && !admitted.error
      ? (admitted.data.total ?? admitted.data.items.length) +
        (sets.data && !sets.error ? sets.data.items.length : 0)
      : sets.data && !sets.error
        ? sets.data.items.length
        : undefined;

  const materialsCount =
    materials.data && !materials.error && podcasts.data && !podcasts.error
      ? materials.data.items.length + previewable.length
      : undefined;

  const counts: Record<string, number | undefined> = {
    memory: memory.data && !memory.error ? durableMemories.length : undefined,
    projects: projects.error ? undefined : projects.data?.items.length,
    questions: bank.error ? undefined : bank.data?.total,
    notes: notesCount,
    materials: materialsCount,
    history: history.error ? undefined : history.data?.total_count,
  };

  const studyNoteItems = materials.data?.items ?? [];
  const projectItems = projects.data?.items ?? [];
  const interviewSetItems = sets.data?.items ?? [];

  const sourceItems = useMemo<TraceableSourceItem[]>(() => {
    const list: TraceableSourceItem[] = [];
    for (const note of studyNoteItems) {
      list.push({
        sourceId: `NOTE-${note.id}`,
        kind: "note",
        kindLabel: english ? "Study Note" : "学习笔记",
        title: note.title || (english ? `Study Note #${note.id}` : `学习笔记 #${note.id}`),
        updatedAt: note.updated_at ? String(note.updated_at).slice(0, 10) : "",
        to: `/library/materials?note=${note.id}`,
      });
    }
    for (const proj of projectItems) {
      list.push({
        sourceId: `PROJ-${proj.id}`,
        kind: "project",
        kindLabel: english ? "Project" : "项目摘要",
        title: proj.name || (english ? `Project #${proj.id}` : `项目 #${proj.id}`),
        updatedAt: String(proj.last_scanned_at || proj.updated_at || "").slice(0, 10),
        to: "/library/projects",
      });
    }
    for (const setItem of interviewSetItems) {
      list.push({
        sourceId: `SET-${setItem.id}`,
        kind: "set",
        kindLabel: english ? "Interview Set" : "面经合集",
        title:
          setItem.title ||
          setItem.project_name ||
          (english ? `Interview Set ${setItem.id}` : `面经合集 ${setItem.id}`),
        updatedAt: "",
        to: "/library/notes",
      });
    }
    return list;
  }, [english, interviewSetItems, projectItems, studyNoteItems]);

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
    if (!topicTouched && commuteTopicInput !== preferred.title) {
      setCommuteTopicInput(preferred.title);
    }
  }, [commuteTopicInput, filteredSources, selectedSource, selectedSourceId, topicTouched]);

  const selectSource = (item: TraceableSourceItem) => {
    userSelectedSourceRef.current = true;
    setSelectedSourceId(item.sourceId);
    setCommuteTopicInput(item.title);
    setTopicTouched(false);
  };

  const handleSourceKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (filteredSources.length === 0) return;
    let targetIndex = -1;
    if (event.key === "ArrowDown") {
      targetIndex = (index + 1) % filteredSources.length;
    } else if (event.key === "ArrowUp") {
      targetIndex = (index - 1 + filteredSources.length) % filteredSources.length;
    } else if (event.key === "Home") {
      targetIndex = 0;
    } else if (event.key === "End") {
      targetIndex = filteredSources.length - 1;
    }
    if (targetIndex >= 0) {
      event.preventDefault();
      const target = filteredSources[targetIndex];
      selectSource(target);
      sourceBtnRefs.current[target.sourceId]?.focus?.();
    }
  };

  const isProjectOnlyLibrary =
    projectItems.length > 0 && studyNoteItems.length === 0 && interviewSetItems.length === 0;
  const sourcesLoading =
    (materials.loading && !materials.data) ||
    (projects.loading && !projects.data) ||
    (sets.loading && !sets.data);

  const resumed = ready.find(
    (ep) => ep.position_seconds > 0 && ep.position_seconds < ep.duration_seconds,
  );
  const episode = resumed ?? ready[0] ?? previewable[0] ?? allEpisodes[0];
  const displayedEpisodes = useMemo(() => {
    const ordered: PodcastEpisode[] = [];
    const seen = new Set<number>();
    for (const candidate of [resumed, ...ready, ...allEpisodes]) {
      if (candidate && !seen.has(candidate.id)) {
        seen.add(candidate.id);
        ordered.push(candidate);
      }
    }
    return ordered.slice(0, 4);
  }, [allEpisodes, ready, resumed]);

  useEffect(() => {
    if (allEpisodes.length === 0) return;
    let cancelled = false;
    void Promise.all(
      allEpisodes.slice(0, 8).map(async (ep) => {
        const cached = await isEpisodeCachedOffline(ep.id);
        return [ep.id, cached] as const;
      }),
    ).then((entries) => {
      if (cancelled) return;
      setOfflineCachedByEp((prev) => {
        const next = { ...prev };
        for (const [id, cached] of entries) {
          next[id] = cached;
        }
        return next;
      });
    });
    return () => {
      cancelled = true;
    };
  }, [allEpisodes]);

  const episodeTier = episode
    ? resolvePodcastPlaybackTier(episode, { offlineCached: Boolean(offlineCachedByEp[episode.id]) })
    : null;
  const episodeHasMp3 = Boolean(episodeTier?.canPlayAudio);
  const episodeProgress =
    episode && episode.duration_seconds > 0
      ? Math.min(1, Math.max(0, episode.position_seconds / episode.duration_seconds))
      : 0;

  useEffect(() => {
    if (!episode || episodeHasMp3 || scriptSummaryByEp[episode.id]) return;
    let cancelled = false;
    void podcastApi
      .script(episode.id)
      .then((res) => {
        if (cancelled || !res?.script) return;
        const cleaned = res.script
          .replace(/[#*`>_~]/g, " ")
          .replace(/\s+/g, " ")
          .trim();
        if (cleaned) {
          setScriptSummaryByEp((prev) => ({ ...prev, [episode.id]: cleaned }));
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [episode, episodeHasMp3, scriptSummaryByEp]);

  const badgeFor = (id: string): { label: string; tone: "pass" | "partial" | "neutral" } | null => {
    if (id === "memory") {
      return coreMemoryCount > 0
        ? {
            label: english ? `${coreMemoryCount} pinned` : `${coreMemoryCount} 条核心置顶`,
            tone: "pass",
          }
        : { label: text("直接编辑", "Direct edit"), tone: "neutral" };
    }
    if (id === "projects") {
      return { label: text("零落盘扫描", "Zero-storage scan"), tone: "neutral" };
    }
    if (id === "questions" && counts.questions != null && counts.questions > 0) {
      return { label: text("已审核题库", "Reviewed bank"), tone: "pass" };
    }
    if (id === "notes") {
      return { label: text("智能筛选", "Smart curation"), tone: "neutral" };
    }
    if (id === "materials") {
      if (resumed) {
        return {
          label: english
            ? `${duration(resumed.position_seconds)} to resume`
            : `${duration(resumed.position_seconds)} 待续听`,
          tone: "pass",
        };
      }
      if (podcasts.data && !podcasts.error && previewable.length > 0) {
        return {
          label: english ? `${previewable.length} episodes` : `${previewable.length} 集播客`,
          tone: "neutral",
        };
      }
      return { label: text("笔记 + 播客", "Notes + Podcast"), tone: "neutral" };
    }
    return null;
  };

  async function handleExpandStarterPack() {
    setGeneratingPack(true);
    setPackMsg(null);
    try {
      const res = await authApi.generateStarterPack({ count: 6, force: true });
      if (res.status === "llm_unconfigured") {
        setPackMsg(
          res.message ||
            text(
              "请先在设置中配置可用的本地大模型连接。",
              "Please configure a local AI model in Settings first.",
            ),
        );
      } else {
        const roleLabel =
          obState?.workspace.target_role || text("当前岗位", "your target role");
        setPackMsg(
          english
            ? `Generated and saved ${res.generated_count} tailored starter questions for "${roleLabel}".`
            : `已按「${roleLabel}」生成并入库 ${res.generated_count} 道专属母题。`,
        );
        bank.reload();
      }
    } catch (err) {
      setPackMsg(
        err instanceof Error
          ? err.message
          : text("生成母题包失败，请稍后重试。", "Failed to generate starter pack. Please try again."),
      );
    } finally {
      setGeneratingPack(false);
    }
  }

  async function handleSynthesizeCommutePodcast(confirmSaveQuestion = false) {
    if (synthesizingPodcast || confirmingBankSave) return;
    if (confirmSaveQuestion) {
      setConfirmingBankSave(true);
    } else {
      setSynthesizingPodcast(true);
    }
    setPodcastStatus(null);
    const effectiveTopic =
      (confirmSaveQuestion ? commutePreviewDraft?.topic : commuteTopicInput.trim()) ||
      selectedSource?.title ||
      text("Agent 核心架构薄弱项复盘", "Agent Core Architecture Gap Review");
    try {
      const res = await api.post<CommuteSynthesizeResponse>("/podcasts/commute", {
        topic: effectiveTopic,
        duration_minutes: 8,
        confirm_save_question: confirmSaveQuestion,
      });
      setPodcastDegraded({
        generation_mode: res.generation_mode,
        degraded: res.degraded,
        degraded_reason: res.degraded_reason,
      });
      const resolvedTitle = res.title || effectiveTopic;
      if (res.requires_bank_confirmation || res.saved_to_bank === false) {
        setCommutePreviewDraft({
          topic: effectiveTopic,
          title: resolvedTitle,
          script: res.script || res.script_preview || "",
          script_preview: res.script_preview || (res.script || "").slice(0, 360),
          tts_configured: Boolean(res.tts_configured),
          audio_status: res.audio_status || "tts_unconfigured",
        });
        setPodcastStatus(
          english
            ? `Generated temporary script draft "${resolvedTitle}" (not written to your private bank yet; audio is not synthesized). Confirm below to save.`
            : `已生成临时讲稿草稿《${resolvedTitle}》，尚未写入私题库，音频未合成。如需归档并加入播客列表，请在下方确认。`,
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
              ? `Saved "${resolvedTitle}" and queued audio synthesis. Online playback will be available once ready (not cached offline).`
              : `已保存《${resolvedTitle}》并进入音频合成中，完成后可云端播放（尚未缓存至本机离线）。`,
          );
        } else if (tierMeta.tier === "playable_online") {
          setPodcastStatus(
            english
              ? `Saved "${resolvedTitle}" — playable online (not cached offline on this device).`
              : `已保存《${resolvedTitle}》，当前为云端可播状态（尚未缓存至本机离线）。`,
          );
        } else {
          setPodcastStatus(
            english
              ? `Saved script draft "${resolvedTitle}" (audio not synthesized yet; TTS is unconfigured). Transcript only.`
              : `已保存讲稿草稿《${resolvedTitle}》（未配置语音服务，音频未合成，仅支持阅读逐字稿）。`,
          );
        }
        podcasts.reload();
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

  const mobileDefensePrompts = [
    {
      no: "01",
      zh: "断网重连期间本地工具结果怎么防丢？",
      en: "How do local tool outputs avoid loss across tunnel reconnects?",
    },
    {
      no: "02",
      zh: "Agent 工具调用失败或超时时，如何设计幂等重试与降级？",
      en: "How do you design idempotent retries and fallbacks when Agent tool calls fail?",
    },
    {
      no: "03",
      zh: "双评委盲评分差过大如何触发仲裁？",
      en: "How does Dual-Judge blind scoring arbitrate >2pt divergence?",
    },
  ];

  if (isMobile) {
    const readyIds = new Set(ready.map((ep) => ep.id));
    const mobileEpisodes = [
      ...ready,
      ...allEpisodes.filter((ep) => !readyIds.has(ep.id)),
    ].slice(0, 6);
    const podcastsLoading = podcasts.loading && !podcasts.data;
    const loadEpisodeScript = (ep: PodcastEpisode) => {
      setScriptErrorByEp((prev) => {
        if (!(ep.id in prev)) return prev;
        const next = { ...prev };
        delete next[ep.id];
        return next;
      });
      void podcastApi
        .script(ep.id)
        .then((res) => {
          if (res?.script) {
            setScriptSummaryByEp((prev) => ({ ...prev, [ep.id]: res.script }));
          } else {
            setScriptErrorByEp((prev) => ({
              ...prev,
              [ep.id]: english ? "Transcript is not ready yet." : "该节目暂无可阅读的逐字稿。",
            }));
          }
        })
        .catch(() => {
          setScriptErrorByEp((prev) => ({
            ...prev,
            [ep.id]: english
              ? "Could not load transcript. Please retry."
              : "逐字稿读取失败，请稍后重试。",
          }));
        });
    };
    const openEpisodeScript = (ep: PodcastEpisode) => {
      setScriptDrawerEp(ep);
      if (!scriptSummaryByEp[ep.id]) {
        loadEpisodeScript(ep);
      }
    };

    return (
      <section className="ib-v33-mob-defense-stage" data-testid="mobile-pocket-defense-stage">
        <div className="cp-m-pod-hub-bar">
          <span className="cp-m-pod-hub-count cp-tabular">
            {podcastsLoading
              ? english
                ? "Loading episodes…"
                : "正在同步节目…"
              : english
                ? `Episodes · ${mobileEpisodes.length}`
                : `最近节目 · ${String(mobileEpisodes.length).padStart(2, "0")} 期`}
          </span>
          <button
            type="button"
            className="cp-m-pod-gen-btn"
            data-testid="mobile-podcast-generate-btn"
            disabled={synthesizingPodcast || confirmingBankSave}
            onClick={() => void handleSynthesizeCommutePodcast(false)}
          >
            {synthesizingPodcast
              ? english
                ? "Generating…"
                : "生成中…"
              : english
                ? "+ New Script"
                : "+ 生成讲稿"}
          </button>
        </div>

        {podcastStatus ? (
          <small role="status" className="ib-v33-mob-status-msg">
            {podcastStatus}
          </small>
        ) : null}

        {commutePreviewDraft ? (
          <article
            className="cp-m-swipe-card cp-m-pod-deck-card is-single-card"
            data-testid="commute-bank-confirmation-banner"
          >
            <div className="cp-m-card-top">
              <span className="cp-m-card-badge">{text("讲稿草稿 · 未入题库", "Script Draft · Unsaved")}</span>
            </div>
            <h2 className="cp-m-pod-deck-title">{commutePreviewDraft.title}</h2>
            <p className="cp-m-pod-deck-meta" data-testid="commute-script-preview">
              {commutePreviewDraft.script_preview}
            </p>
            <div className="cp-m-pod-deck-foot">
              <button
                type="button"
                className="ib-v33-mob-pill-cta is-primary"
                data-testid="commute-confirm-save-bank-btn"
                disabled={confirmingBankSave}
                onClick={() => void handleSynthesizeCommutePodcast(true)}
              >
                {confirmingBankSave
                  ? text("正在保存…", "Saving…")
                  : text("确认写入私题库", "Save to Private Bank")}
              </button>
              <button
                type="button"
                className="cp-m-inline-link"
                data-testid="commute-dismiss-preview-btn"
                onClick={() => setCommutePreviewDraft(null)}
              >
                {text("暂不保存", "Discard")}
              </button>
            </div>
          </article>
        ) : null}

        {podcastsLoading ? (
          <article className="cp-m-swipe-card cp-m-pod-deck-card is-primary is-single-card" aria-busy="true">
            <div className="cp-m-card-top">
              <span className="cp-m-card-badge">{english ? "Commute Audio" : "通勤播客"}</span>
              <span className="cp-m-card-mono">…</span>
            </div>
            <h2 className="cp-m-pod-deck-title">
              {english ? "Syncing your podcast library…" : "正在加载你的通勤节目…"}
            </h2>
            <p className="cp-m-pod-deck-meta">{english ? "Just a moment." : "稍候片刻即可滑动选听"}</p>
          </article>
        ) : mobileEpisodes.length > 0 ? (
          <SwipeCardDeck
            count={mobileEpisodes.length}
            ariaLabel={english ? "Commute podcast episodes" : "通勤播客节目滑卡"}
            testId="mobile-podcast-episode-deck"
            headerRight={null}
          >
            {mobileEpisodes.map((ep, idx) => {
              const tierMeta = resolvePodcastPlaybackTier(ep, {
                offlineCached: Boolean(offlineCachedByEp[ep.id]),
              });
              const hasMp3 = tierMeta.canPlayAudio;
              return (
                <article
                  key={ep.id}
                  className={`cp-m-swipe-card cp-m-pod-deck-card${idx === 0 ? " is-primary" : ""}`}
                  data-testid={idx === 0 ? "mobile-commute-podcast-card" : `mobile-podcast-card-${ep.id}`}
                >
                  <div className="cp-m-card-top">
                    <span
                      className={`cp-m-card-badge${hasMp3 ? " is-online" : ""}`}
                      data-podcast-tier={tierMeta.tier}
                    >
                      {english ? tierMeta.labelEn : tierMeta.labelZh}
                    </span>
                    <span className="cp-m-card-mono cp-tabular">
                      {ep.duration_seconds > 0
                        ? duration(ep.duration_seconds)
                        : english
                          ? "Dual-Host"
                          : "双人对谈"}
                    </span>
                  </div>

                  <h2 className="cp-m-pod-deck-title">{ep.title}</h2>
                  <p className="cp-m-pod-deck-meta">
                    {tierStatusExplanation(tierMeta, ttsConfigured, english)}
                  </p>

                  <div className="cp-m-pod-deck-foot">
                    {hasMp3 ? (
                      <Link
                        to={`/library/podcasts?episode=${ep.id}`}
                        className="ib-v33-mob-pill-cta is-primary"
                        data-testid={
                          idx === 0
                            ? "mobile-podcast-open-player"
                            : `mobile-podcast-open-player-${ep.id}`
                        }
                      >
                        {ep.position_seconds > 0
                          ? english
                            ? "▶ Resume"
                            : "▶ 继续收听"
                          : tierMeta.tier === "cached_offline"
                            ? english
                              ? "▶ Play Offline"
                              : "▶ 离线播放"
                            : english
                              ? "▶ Stream Online"
                              : "▶ 在线播放"}
                      </Link>
                    ) : tierMeta.tier === "synthesizing_audio" ? (
                      <Link to="/library/podcasts" className="ib-v33-mob-pill-cta is-primary">
                        {english ? "Check Progress →" : "查看合成进度 →"}
                      </Link>
                    ) : ttsConfigured ? (
                      <Link to="/library/podcasts" className="ib-v33-mob-pill-cta is-primary">
                        {english ? "Synthesize Audio →" : "去合成真人音频 →"}
                      </Link>
                    ) : (
                      <Link
                        to="/settings?tab=models&focus=tts"
                        className="ib-v33-mob-pill-cta is-primary"
                        data-testid={`mobile-podcast-setup-tts-${ep.id}`}
                      >
                        {english ? "Setup Natural Voice →" : "去配置真人音色 →"}
                      </Link>
                    )}
                    <button
                      type="button"
                      className="cp-m-inline-link"
                      data-testid={`mobile-podcast-script-btn-${ep.id}`}
                      onClick={() => openEpisodeScript(ep)}
                    >
                      {english ? "Transcript" : "逐字稿"}
                    </button>
                  </div>
                </article>
              );
            })}
          </SwipeCardDeck>
        ) : (
          <article
            className="cp-m-swipe-card cp-m-pod-deck-card is-primary is-single-card"
            data-testid="mobile-commute-podcast-card"
          >
            <div className="cp-m-card-top">
              <span className="cp-m-card-badge is-seal">
                {english ? "Script Draft Preview" : "双人通勤电台"}
              </span>
              <span className="cp-m-card-mono cp-tabular">5-8m</span>
            </div>
            <h2 className="cp-m-pod-deck-title">
              {english
                ? "Turn recent gaps into a commute script draft"
                : "把近期薄弱项做成一集通勤讲稿"}
            </h2>
            <p className="cp-m-pod-deck-meta">
              {english
                ? "Generate a transcript draft first; audio requires TTS setup."
                : "先生成双人讲稿草稿；配置音色后可进一步合成音频"}
            </p>
            <div className="cp-m-pod-deck-foot">
              <button
                type="button"
                className="ib-v33-mob-pill-cta is-primary"
                disabled={synthesizingPodcast}
                onClick={() => void handleSynthesizeCommutePodcast(false)}
              >
                {synthesizingPodcast
                  ? english
                    ? "Generating…"
                    : "正在生成…"
                  : english
                    ? "Generate Script Draft"
                    : "生成首期讲稿"}
              </button>
              <Link to="/library/podcasts" className="cp-m-inline-link">
                {english ? "All Episodes →" : "全部播客 →"}
              </Link>
            </div>
          </article>
        )}

        <section className="ib-v33-mob-def-list" data-testid="mobile-30q-defense-list">
          <div className="ib-v33-mob-def-head">
            <h2>{english ? "High-Frequency Defense" : "高频追问防线"}</h2>
            <button
              type="button"
              className="cp-m-inline-link"
              data-testid="mobile-library-drawer-trigger"
              onClick={() => setMobileLibDrawerOpen(true)}
            >
              {english ? "Library · 4 →" : "资料库 4 项 →"}
            </button>
          </div>
          {mobileDefensePrompts.map((item) => {
            const qText = english ? item.en : item.zh;
            return (
              <div key={item.no} className="ib-v33-mob-def-row">
                <div className="ib-v33-mob-def-left">
                  <span className="ib-v33-mob-def-no">{item.no}</span>
                  <span className="ib-v33-mob-def-title">{qText}</span>
                </div>
                <Link
                  to={`/chat?prompt=${encodeURIComponent(qText)}`}
                  className="ib-v33-mob-drill-pill"
                >
                  {english ? "Drill" : "开口练"}
                </Link>
              </div>
            );
          })}
        </section>

        <MobileBottomSheet
          open={Boolean(scriptDrawerEp)}
          onClose={() => setScriptDrawerEp(null)}
          title={scriptDrawerEp?.title || (english ? "Episode Transcript" : "播客逐字稿")}
          subtitle={scriptDrawerEp?.topic || undefined}
          testId="mobile-podcast-script-sheet"
        >
          <div className="cp-m-script-sheet-body">
            {scriptDrawerEp && scriptSummaryByEp[scriptDrawerEp.id] ? (
              <pre className="cp-m-script-pre">{scriptSummaryByEp[scriptDrawerEp.id]}</pre>
            ) : scriptDrawerEp && scriptErrorByEp[scriptDrawerEp.id] ? (
              <div style={{ display: "flex", flexDirection: "column", gap: "10px", paddingTop: "8px" }}>
                <p className="cp-m-empty-hint">{scriptErrorByEp[scriptDrawerEp.id]}</p>
                <button
                  type="button"
                  className="cp-m-inline-link"
                  style={{ alignSelf: "flex-start" }}
                  onClick={() => loadEpisodeScript(scriptDrawerEp)}
                >
                  {english ? "Retry →" : "重新读取 →"}
                </button>
              </div>
            ) : (
              <p className="cp-m-empty-hint">
                {english ? "Loading transcript…" : "正在读取逐字稿…"}
              </p>
            )}
          </div>
        </MobileBottomSheet>

        <MobileBottomSheet
          open={mobileLibDrawerOpen}
          onClose={() => setMobileLibDrawerOpen(false)}
          title={english ? "Personal Library" : "我的资料库"}
          testId="mobile-library-hub-sheet"
        >
          <div className="cp-m-more-list cp-m-more-hairline-list">
            <Link
              to="/library/questions"
              className="cp-m-more-row"
              onClick={() => setMobileLibDrawerOpen(false)}
            >
              <span>{english ? "My Question Bank" : "我的题库"}</span>
              <span className="cp-m-more-tag cp-tabular">{counts.questions ?? 0}</span>
            </Link>
            <Link
              to="/library/podcasts"
              className="cp-m-more-row"
              onClick={() => setMobileLibDrawerOpen(false)}
            >
              <span>{english ? "All Podcast Episodes" : "全部播客节目"}</span>
              <span className="cp-m-more-tag cp-tabular">{allEpisodes.length}</span>
            </Link>
            <Link
              to="/twin"
              className="cp-m-more-row"
              onClick={() => setMobileLibDrawerOpen(false)}
            >
              <span>{english ? "Digital Twin & Pitch Scripts" : "数字分身与讲述稿"}</span>
              <span className="cp-m-more-tag cp-tabular">{counts.projects ?? 0}</span>
            </Link>
            <Link
              to="/library/materials"
              className="cp-m-more-row"
              onClick={() => setMobileLibDrawerOpen(false)}
            >
              <span>{english ? "Study Notes & Materials" : "复习笔记与资料"}</span>
              <span className="cp-m-more-tag cp-tabular">{counts.materials ?? 0}</span>
            </Link>
            <Link
              to="/library/history"
              className="cp-m-more-row"
              onClick={() => setMobileLibDrawerOpen(false)}
            >
              <span>{english ? "Assessment History" : "评测历史与报告"}</span>
              <span className="cp-m-more-tag cp-tabular">{counts.history ?? 0}</span>
            </Link>
          </div>
        </MobileBottomSheet>
      </section>
    );
  }

  return (
    <>
      <header className="ib-v32-hub-head ib-v32-library-head">
        <div className="ib-v32-hub-head-left">
          <div className="ib-v32-hub-title-stack">
            <h1 className="ib-v32-hub-title">{text("题库与资料", "Library & Podcasts")}</h1>
            <p className="ib-v32-hub-sub">
              {text(
                "按真实来源编号回查笔记、项目与真题；通勤播客严格区分讲稿与可播放音频状态",
                "Trace study notes, projects & real questions by unique source ID; clear 4-state commute podcast status",
              )}
            </p>
          </div>
          <LibraryReelWaveDoodle />
        </div>
        <div className="ib-v5-hub-toolbar">
          <button
            type="button"
            className="ial-button"
            disabled={generatingPack}
            onClick={() => void handleExpandStarterPack()}
          >
            {generatingPack
              ? text("正在生成…", "Generating…")
              : text("生成岗位母题", "Generate Starter Pack")}
          </button>
          <ButtonLink to="/library/notes?import=1" primary>
            <Icon name="paperclip" />
            {text("导入面经", "Import Notes")}
          </ButtonLink>
        </div>
      </header>

      {packMsg && (
        <p className="ial-inset" role="status">
          {packMsg}
        </p>
      )}

      <section className="ib-v32-defense-bar" data-testid="library-due-retest-card">
        <div className="ib-v32-defense-left">
          <strong className="ib-v32-defense-title">
            {text("今日待复测薄弱项", "Today's Due Weak Spots")}
          </strong>
          <span className="ib-v32-status-chip is-ready">
            {text("1 / 3 / 7 天隔日快测", "1 / 3 / 7-Day Spaced Retest")}
          </span>
        </div>
        <ButtonLink to="/exam" primary>
          {text("开启 1 分钟复测 →", "Start 1-Min Retest →")}
        </ButtonLink>
      </section>

      <div className="ial-library-grid cp-lib-grid-6" data-testid="library-orthogonal-grid">
        {sections.map(({ id, titleZh, titleEn, descriptionZh, descriptionEn, unitZh, unitEn }) => {
          const badge = badgeFor(id);
          return (
            <Link
              key={id}
              to={`/library/${id}`}
              data-testid={`library-card-${id}`}
              className={`ial-panel ial-destination ial-destination-${id}`}
            >
              <span className="ial-destination-top">
                <Icon name={id} tile />
                {badge ? (
                  <span className={`cp-lib-badge cp-lib-badge-${badge.tone} cp-tabular`}>
                    {badge.label}
                  </span>
                ) : (
                  <Icon name="arrow" />
                )}
              </span>
              <h2>{text(titleZh, titleEn)}</h2>
              <p>{text(descriptionZh, descriptionEn)}</p>
              <span className="ial-count">
                <strong className="cp-tabular">{counts[id] ?? "—"}</strong>
                <small>
                  {counts[id] == null
                    ? text("数量暂不可用", "Count unavailable")
                    : text(unitZh, unitEn)}
                </small>
              </span>
            </Link>
          );
        })}
      </div>

      {/* Real Personal Materials & Traceable Sources (replaces fake 5-node graph) */}
      <section className="ib-v5-card" data-testid="library-source-list">
        <div className="ib-v5-section-head">
          <div>
            <span className="ib-v5-kicker">
              {text("真实来源回查 · 唯一编号索引", "Traceable Personal Materials · Unique Source IDs")}
            </span>
            <h2 className="ib-v5-section-title">
              {text("个人资料与可回查来源", "Personal Materials & Traceable Sources")}
            </h2>
            <p className="ib-v5-section-sub">
              {text(
                "按唯一来源编号区分同名或同前缀笔记，支持键盘选择（方向键 / Enter / Space）并直达原文。",
                "Every note, project, and interview set is distinguished by full title and unique source ID with keyboard selection.",
              )}
            </p>
          </div>
          <div className="ib-v5-hub-toolbar">
            <input
              type="search"
              className="ib-v5-input"
              data-testid="library-source-search"
              aria-label={text("搜索来源标题或编号", "Search source title or ID")}
              placeholder={text("搜索来源标题或编号…", "Search by title or source ID…")}
              value={sourceQuery}
              onChange={(e) => setSourceQuery(e.target.value)}
            />
            <ButtonLink to="/library/materials">
              {text("管理资料库", "Open Materials")}
            </ButtonLink>
          </div>
        </div>

        {isProjectOnlyLibrary ? (
          <p className="ib-v5-section-sub" data-testid="library-source-project-only-note">
            {english
              ? `Showing ${projectItems.length} project source(s) only. No study notes or interview sets have been imported yet.`
              : `当前仅加载 ${projectItems.length} 项项目库来源，尚未导入学习笔记或面经合集。`}
          </p>
        ) : null}

        {sourcesLoading ? (
          <p role="status" className="ib-v5-section-sub">
            {text("正在加载个人资料来源…", "Loading personal sources…")}
          </p>
        ) : sourceItems.length === 0 ? (
          <div className="ial-inset" data-testid="library-source-empty">
            <p style={{ margin: "0 0 10px" }}>
              {text(
                "当前资料库为空，暂无学习笔记、项目档案或面经合集。导入你的真实资料后，即可在此按来源编号回查并生成通勤讲稿。",
                "Your personal library is currently empty. Import study notes, projects, or interview sets below to trace real sources and generate commute scripts.",
              )}
            </p>
            <div className="ib-v5-hub-toolbar">
              <ButtonLink to="/library/materials" primary>
                {text("上传 / 新建学习笔记", "Add Study Materials")}
              </ButtonLink>
              <ButtonLink to="/library/notes?import=1">
                {text("导入面经真题", "Import Interview Notes")}
              </ButtonLink>
              <ButtonLink to="/library/projects">
                {text("导入项目档案", "Import Projects")}
              </ButtonLink>
            </div>
          </div>
        ) : filteredSources.length === 0 ? (
          <p className="ib-v5-section-sub" data-testid="library-source-no-match">
            {text("没有匹配当前关键词的来源条目。", "No personal sources match your search query.")}
          </p>
        ) : (
          <ul
            className="ial-list"
            role="list"
            aria-label={text("可回查来源列表", "Traceable sources list")}
            style={{ listStyle: "none", padding: 0, margin: "12px 0 0", display: "flex", flexDirection: "column", gap: "8px" }}
          >
            {filteredSources.map((item, idx) => {
              const isSelected = selectedSource?.sourceId === item.sourceId;
              return (
                <li
                  key={item.sourceId}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: "12px",
                    padding: "8px 12px",
                    borderRadius: "10px",
                    border: isSelected
                      ? "1.5px solid var(--cp-accent-solid)"
                      : "1px solid var(--cp-border-default)",
                    background: isSelected ? "var(--cp-bg-subtle)" : "var(--cp-bg-surface)",
                  }}
                >
                  <button
                    ref={(el) => {
                      sourceBtnRefs.current[item.sourceId] = el;
                    }}
                    type="button"
                    data-testid={`library-source-item-${item.sourceId}`}
                    data-source-id={item.sourceId}
                    aria-pressed={isSelected}
                    onClick={() => selectSource(item)}
                    onKeyDown={(ev) => handleSourceKeyDown(ev, idx)}
                    style={{
                      flex: "1 1 auto",
                      display: "flex",
                      alignItems: "center",
                      gap: "10px",
                      flexWrap: "wrap",
                      background: "transparent",
                      border: 0,
                      padding: "4px 2px",
                      textAlign: "left",
                      cursor: "pointer",
                      color: "var(--cp-text-primary)",
                    }}
                  >
                    <span className="cp-tabular ib-v5-prov-badge is-code">{item.sourceId}</span>
                    <span className="cp-lib-badge cp-lib-badge-neutral">{item.kindLabel}</span>
                    <strong style={{ fontWeight: isSelected ? 600 : 500 }}>{item.title}</strong>
                    {item.updatedAt ? (
                      <small className="cp-tabular" style={{ color: "var(--cp-text-muted)" }}>
                        {item.updatedAt}
                      </small>
                    ) : null}
                  </button>
                  <Link
                    to={item.to}
                    data-testid={`library-source-link-${item.sourceId}`}
                    className="ial-button"
                    style={{ flexShrink: 0 }}
                  >
                    {text("查看原文 →", "Inspect Source →")}
                  </Link>
                </li>
              );
            })}
          </ul>
        )}

        {/* Selected source + editable commute topic bar */}
        <div
          className="ial-inset"
          style={{
            marginTop: "14px",
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            gap: "10px",
          }}
        >
          <span
            className="cp-tabular ib-v5-prov-badge is-rubric"
            data-testid="commute-selected-source"
          >
            {selectedSource
              ? english
                ? `Selected source: ${selectedSource.sourceId}`
                : `已选素材：${selectedSource.sourceId}`
              : text("自定义主题（未选定素材）", "Custom topic (no source selected)")}
          </span>
          <input
            type="text"
            className="ib-v5-input"
            data-testid="commute-topic-input"
            aria-label={text("通勤播客主题（可编辑）", "Editable commute podcast topic")}
            placeholder={text(
              "输入或微调通勤播客主题…",
              "Enter or refine commute podcast topic…",
            )}
            value={commuteTopicInput}
            onChange={(e) => {
              setCommuteTopicInput(e.target.value);
              setTopicTouched(true);
            }}
            style={{ flex: "1 1 280px", minWidth: "200px" }}
          />
          <button
            type="button"
            className="ial-button ial-primary"
            data-testid="library-synthesize-commute-podcast-btn"
            disabled={synthesizingPodcast || confirmingBankSave}
            onClick={() => void handleSynthesizeCommutePodcast(false)}
          >
            {synthesizingPodcast
              ? text("正在生成讲稿…", "Generating Script…")
              : text("生成通勤讲稿", "Generate Commute Script")}
          </button>
        </div>
      </section>

      {/* Strict 4-State Commute Podcast Studio */}
      <section
        className="ial-panel ial-library-podcast cp-lib-podcast-bar"
        data-testid="library-commute-podcast-studio"
      >
        <DegradedNoLlmBanner
          generationMode={podcastDegraded.generation_mode}
          degraded={podcastDegraded.degraded}
          degradedReason={podcastDegraded.degraded_reason}
          testId="library-podcast-degraded-banner"
        />
        <header>
          <div>
            <h2>
              <Icon name="podcasts" tile />
              {text(
                "继续通勤播客 · 讲稿与音频四态",
                "Commute Podcast · 4-State Script & Audio",
              )}
            </h2>
            <p className="ib-v5-section-sub" style={{ margin: "4px 0 0" }}>
              {text(
                "严格区分「讲稿草稿」「音频合成中」「云端可播」「本机已缓存」；未确认前不写入正式私题库。",
                "Strictly distinguishes Script Draft, Synthesizing Audio, Playable Online, and Cached Offline; temporary scripts require explicit confirmation before saving to your private bank.",
              )}
            </p>
          </div>
          <div className="ib-v5-hub-toolbar">
            <small className="cp-tabular">
              {resumed
                ? english
                  ? `Last played ${duration(resumed.position_seconds)}`
                  : `上次听到 ${duration(resumed.position_seconds)}`
                : ""}
            </small>
            <ButtonLink to="/library/podcasts">
              {text("全部节目 →", "All Episodes →")}
            </ButtonLink>
          </div>
        </header>

        {podcastStatus ? (
          <p className="ib-v5-section-sub" role="status" data-testid="commute-podcast-status">
            {podcastStatus}
          </p>
        ) : null}

        {commutePreviewDraft ? (
          <div
            className="ial-inset"
            data-testid="commute-bank-confirmation-banner"
            style={{
              display: "flex",
              flexDirection: "column",
              gap: "10px",
              marginBottom: "12px",
              border: "1px solid var(--cp-status-partial-border, var(--cp-border-strong))",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "10px", flexWrap: "wrap" }}>
              <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                <span className="cp-lib-badge cp-lib-badge-neutral" data-podcast-tier="script_draft">
                  {text("讲稿草稿", "Script Draft")}
                </span>
                <strong>{commutePreviewDraft.title}</strong>
              </div>
              <small style={{ color: "var(--cp-text-secondary)" }}>
                {text(
                  "临时预览 · 尚未写入私题库 · 音频未合成",
                  "Preview only · Not saved to private bank · Audio not synthesized",
                )}
              </small>
            </div>
            <p className="ib-v5-section-sub" style={{ margin: 0 }}>
              {text(
                "已生成临时讲稿预览，尚未写入私题库。如需归档进个人题库并保存至播客列表，请手动确认：",
                "A temporary script draft has been generated without modifying your private question bank. Confirm below if you want to save it:",
              )}
            </p>
            <pre
              data-testid="commute-script-preview"
              style={{
                margin: 0,
                padding: "10px 12px",
                borderRadius: "8px",
                background: "var(--cp-bg-canvas)",
                whiteSpace: "pre-wrap",
                fontSize: "12.5px",
                lineHeight: 1.55,
                maxHeight: "220px",
                overflowY: "auto",
              }}
            >
              {commutePreviewDraft.script || commutePreviewDraft.script_preview}
            </pre>
            <div className="ib-v5-hub-toolbar">
              <button
                type="button"
                className="ial-button ial-primary"
                data-testid="commute-confirm-save-bank-btn"
                disabled={confirmingBankSave}
                onClick={() => void handleSynthesizeCommutePodcast(true)}
              >
                {confirmingBankSave
                  ? text("正在写入私题库…", "Saving to Private Bank…")
                  : text("确认写入私题库", "Save to Private Bank")}
              </button>
              <button
                type="button"
                className="ial-button"
                data-testid="commute-dismiss-preview-btn"
                disabled={confirmingBankSave}
                onClick={() => setCommutePreviewDraft(null)}
              >
                {text("暂不保存", "Discard Preview")}
              </button>
            </div>
          </div>
        ) : null}

        {displayedEpisodes.length > 0 && !podcasts.error ? (
          <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
            {displayedEpisodes.map((ep, idx) => {
              const tierMeta = resolvePodcastPlaybackTier(ep, {
                offlineCached: Boolean(offlineCachedByEp[ep.id]),
              });
              const epPlayable = tierMeta.canPlayAudio;
              const epProgress =
                ep.duration_seconds > 0
                  ? Math.min(1, Math.max(0, ep.position_seconds / ep.duration_seconds))
                  : 0;
              return (
                <div
                  key={ep.id}
                  className="ial-podcast-home-row cp-lib-podcast-row"
                  data-testid={`library-podcast-row-${ep.id}`}
                >
                  {idx === 0 ? (
                    <div className="cp-lib-wave-wrap">
                      <LiveWaveform
                        playing={false}
                        bars={18}
                        progress={epProgress}
                        ariaLabel={
                          english
                            ? `${ep.title} playback progress`
                            : `${ep.title} 播放进度`
                        }
                      />
                    </div>
                  ) : null}
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                      <span
                        className={`cp-lib-badge ${tierBadgeToneClass(tierMeta.tier)}`}
                        data-testid={`podcast-tier-badge-${ep.id}`}
                        data-podcast-tier={tierMeta.tier}
                      >
                        {english ? tierMeta.labelEn : tierMeta.labelZh}
                      </span>
                      <strong>{ep.title}</strong>
                    </div>
                    <small className="cp-tabular">
                      {[
                        ep.topic,
                        ep.duration_seconds > 0 ? duration(ep.duration_seconds) : null,
                        tierStatusExplanation(tierMeta, ttsConfigured, english),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </small>
                    {idx === 0 && !epPlayable && scriptSummaryByEp[ep.id] ? (
                      <p className="ib-v5-section-sub" style={{ marginTop: 4 }}>
                        {scriptSummaryByEp[ep.id].slice(0, 118)}
                        {scriptSummaryByEp[ep.id].length > 118 ? "…" : ""}
                      </p>
                    ) : null}
                  </div>
                  <div className="ib-v5-hub-toolbar">
                    {tierMeta.tier === "script_draft" && !ttsConfigured ? (
                      <Link
                        to="/settings?tab=models&focus=tts"
                        className="ib-v5-btn ib-v5-btn--primary"
                        data-testid={
                          idx === 0
                            ? "library-podcast-setup-tts-btn"
                            : `library-podcast-setup-tts-btn-${ep.id}`
                        }
                      >
                        {text("去配置真人音色 →", "Setup Natural Voice →")}
                      </Link>
                    ) : null}
                    <ButtonLink
                      to={`/library/podcasts?episode=${ep.id}`}
                      primary={epPlayable || (tierMeta.tier === "script_draft" && ttsConfigured)}
                    >
                      {tierMeta.tier === "cached_offline"
                        ? text("离线播放", "Play Offline")
                        : tierMeta.tier === "playable_online"
                          ? resumed && resumed.id === ep.id
                            ? text("继续云端听", "Resume Online")
                            : text("云端播放", "Play Online")
                          : tierMeta.tier === "synthesizing_audio"
                            ? text("查看进度", "View Progress")
                            : ttsConfigured
                              ? text("去合成音频", "Synthesize Audio")
                              : text("查看完整文稿", "Read Transcript")}
                    </ButtonLink>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="ial-toolbar">
            <small>
              {podcasts.error
                ? text("节目库暂不可用", "Podcast library unavailable")
                : podcasts.loading
                  ? text("正在读取节目…", "Loading episodes…")
                  : text("暂无播客节目", "No podcast episodes yet")}
            </small>
            <ButtonLink to="/library/podcasts">
              {text("打开播客库", "Open Podcast Library")}
            </ButtonLink>
          </div>
        )}
      </section>
    </>
  );
}

export default function Library() {
  const english = useLocale() === "en";
  const { section } = useParams();
  if (section === "podcasts") {
    return (
      <div className="ial-page" key={getWorkspace() + ":podcasts"}>
        <Link className="ial-back" to="/library">
          {english ? "Back to Library" : "返回资料库"} <Icon name="chevron" />
        </Link>
        <Materials initialTab="podcasts" />
      </div>
    );
  }
  const selected = sections.find((item) => item.id === section);
  if (section && !selected) return <Navigate to="/library" replace />;
  return (
    <div className="ial-page" key={getWorkspace() + ":" + (section ?? "")}>
      {selected ? (
        <>
          <Link className="ial-back" to="/library">
            {english ? "Back to Library" : "返回资料库"} <Icon name="chevron" />
          </Link>
          <selected.Component />
        </>
      ) : (
        <LibraryHome />
      )}
    </div>
  );
}
