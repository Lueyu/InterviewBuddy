import { useEffect, useMemo, useState } from "react";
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
import { ButtonLink, Icon, PageTitle, type Items, useRead } from "./ui";
import { canPreview, duration, readyEpisodes } from "../../podcasts/library/model";

const sections = [
  {
    id: "memory",
    title: "长期记忆",
    description: "个人身份底线、求职目标、项目认知与学习偏好（支持直接编辑）",
    unit: "条记忆",
    Component: LongTermMemorySection,
  },
  {
    id: "projects",
    title: "经历与项目库",
    description: "贴链接扫描与本地简历/ZIP 零落盘解析",
    unit: "项经历",
    Component: Projects,
  },
  {
    id: "questions",
    title: "我的题库",
    description: "题目、标签、难度与收藏",
    unit: "题",
    Component: Questions,
  },
  {
    id: "notes",
    title: "面经素材库",
    description: "AI 筛选真题、误筛找回与批量导入",
    unit: "条真题",
    Component: InterviewNotes,
  },
  {
    id: "materials",
    title: "学习资料与播客",
    description: "复习笔记、多格式参考资料库与通勤播客",
    unit: "份资料",
    Component: Materials,
  },
  {
    id: "history",
    title: "评测历史",
    description: "历次正式考试、模拟面试与评分报告",
    unit: "次",
    Component: History,
  },
] as const;

function LibraryHome() {
  const english = useLocale() === "en";
  const isMobile = useIsMobile();
  const { state: obState } = useOnboarding();
  const [generatingPack, setGeneratingPack] = useState(false);
  const [packMsg, setPackMsg] = useState<string | null>(null);
  const [selectedGraphIdx, setSelectedGraphIdx] = useState(0);
  const [synthesizingPodcast, setSynthesizingPodcast] = useState(false);
  const [podcastStatus, setPodcastStatus] = useState<string | null>(null);
  const [scriptSummaryByEp, setScriptSummaryByEp] = useState<Record<number, string>>({});
  const [scriptErrorByEp, setScriptErrorByEp] = useState<Record<number, string>>({});
  const [scriptDrawerEp, setScriptDrawerEp] = useState<PodcastEpisode | null>(null);
  const [mobileLibDrawerOpen, setMobileLibDrawerOpen] = useState(false);
  const [podcastDegraded, setPodcastDegraded] = useState<{
    generation_mode?: string | null;
    degraded?: boolean | null;
    degraded_reason?: string | null;
  }>({});
  const audioCaps = useRead<{ tts_configured?: boolean }>("/audio/capabilities");
  const ttsConfigured = Boolean(audioCaps.data?.tts_configured);
  const memory = useRead<MemoryListPayload>("/memory");
  const projects = useRead<Items<{ id: number }>>("/projects");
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

  const resumed = ready.find(
    (episode) =>
      episode.position_seconds > 0 && episode.position_seconds < episode.duration_seconds,
  );
  const episode = resumed ?? ready[0] ?? previewable[0];
  const episodeHasMp3 = Boolean(episode && episode.status === "ready" && !episode.audio_expired);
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
        ? { label: `${coreMemoryCount} 条核心置顶`, tone: "pass" }
        : { label: "直接编辑", tone: "neutral" };
    }
    if (id === "projects") {
      return { label: "零落盘扫描", tone: "neutral" };
    }
    if (id === "questions" && counts.questions != null && counts.questions > 0) {
      return { label: "已审核题库", tone: "pass" };
    }
    if (id === "notes") {
      return { label: "智能筛选", tone: "neutral" };
    }
    if (id === "materials") {
      if (resumed) {
        return { label: `${duration(resumed.position_seconds)} 待续听`, tone: "pass" };
      }
      if (podcasts.data && !podcasts.error && previewable.length > 0) {
        return { label: `${previewable.length} 集播客`, tone: "neutral" };
      }
      return { label: "笔记 + 播客", tone: "neutral" };
    }
    return null;
  };

  async function handleExpandStarterPack() {
    setGeneratingPack(true);
    setPackMsg(null);
    try {
      const res = await authApi.generateStarterPack({ count: 6, force: true });
      if (res.status === "llm_unconfigured") {
        setPackMsg(res.message || "请先在设置中配置当前工作区可用的大模型连接。");
      } else {
        setPackMsg(
          `已按「${obState?.workspace.target_role || "当前岗位"}」生成并入库 ${res.generated_count} 道专属母题。`,
        );
        bank.reload();
      }
    } catch (err) {
      setPackMsg(err instanceof Error ? err.message : "生成母题包失败，请稍后重试。");
    } finally {
      setGeneratingPack(false);
    }
  }

  const graphNodes = useMemo(() => {
    const noteTitles = (materials.data?.items ?? []).slice(0, 2).map((n) => n.title);
    const defaults = [
      {
        id: "rag",
        label: noteTitles[0] ? noteTitles[0].slice(0, 12) : "Hybrid RAG 检索",
        x: 110,
        y: 64,
        summary: "稠密向量 + BM25 混合召回、RRF 融合与 HNSW iterative_scan 过滤补偿。",
        links: ["HNSW 过滤召回衰减", "Cross-Encoder 延迟预算"],
      },
      {
        id: "react",
        label: noteTitles[1] ? noteTitles[1].slice(0, 12) : "ReAct 工具容错",
        x: 290,
        y: 44,
        summary: "幂等键去重、指数退避 + Jitter、以及不可重试错误快速熔断。",
        links: ["Outbox 事务投递", "跨端 Ask 审批门禁"],
      },
      {
        id: "outbox",
        label: "Outbox 幂等状态机",
        x: 470,
        y: 68,
        summary: "核心状态跃迁与外部副作用解耦，防并发重复扣费与双写不一致。",
        links: ["CAS 乐观锁", "死信恢复队列"],
      },
      {
        id: "judge",
        label: "Judge-v2 双评委盲评",
        x: 200,
        y: 146,
        summary: "伴学态与考核态评分隔离：仅独立闭卷考与 1/3/7d 复测可调高能力雷达。",
        links: ["Rubric 锚点", "反壳通脑假核验"],
      },
      {
        id: "edge",
        label: "Edge-WSS 零上云切片",
        x: 390,
        y: 148,
        summary: "源码 0 字节整仓上云，按需拉取 AST 符号切片并支持手机跨端审批。",
        links: ["本地源码切片", "厚证据包离线回退"],
      },
    ];
    return defaults;
  }, [materials.data?.items]);

  const activeGraphNode = graphNodes[selectedGraphIdx] ?? graphNodes[0];

  async function handleSynthesizeCommutePodcast() {
    if (synthesizingPodcast) return;
    setSynthesizingPodcast(true);
    setPodcastStatus(null);
    try {
      const res = await api.post<{
        title?: string;
        generation_mode?: string | null;
        degraded?: boolean | null;
        degraded_reason?: string | null;
      }>("/podcasts/commute", {
        topic: activeGraphNode?.label || "Agent 核心架构薄弱项复盘",
        duration_minutes: 8,
      });
      setPodcastDegraded({
        generation_mode: res.generation_mode,
        degraded: res.degraded,
        degraded_reason: res.degraded_reason,
      });
      setPodcastStatus(
        `已合成双人通勤播客《${res.title || "面试官 × 架构师：高频追问拆解"}》，可随时离线收听。`,
      );
      podcasts.reload();
    } catch (err) {
      if (obState?.workspace?.is_demo) {
        setPodcastStatus("演示工作区为只读模式，登录个人账号后可合成专属通勤播客。");
      } else {
        setPodcastStatus(
          err instanceof Error && err.message
            ? `合成未完成：${err.message}`
            : "合成双人通勤播客失败，请先确认已在设置中配置可用模型与语音服务。",
        );
      }
    } finally {
      setSynthesizingPodcast(false);
    }
  }

  const hasPersonalLibraryContent =
    (counts.materials ?? 0) > 0 || (counts.notes ?? 0) > 0 || (counts.projects ?? 0) > 0;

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
            [ep.id]: english ? "Could not load transcript. Please retry." : "逐字稿读取失败，请稍后重试。",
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
            disabled={synthesizingPodcast}
            onClick={() => void handleSynthesizeCommutePodcast()}
          >
            {synthesizingPodcast
              ? english
                ? "Generating…"
                : "生成中…"
              : english
                ? "+ New Episode"
                : "+ 生成新集"}
          </button>
        </div>

        {podcastStatus ? (
          <small role="status" className="ib-v33-mob-status-msg">
            {podcastStatus}
          </small>
        ) : null}

        {podcastsLoading ? (
          <article className="cp-m-swipe-card cp-m-pod-deck-card is-primary is-single-card" aria-busy="true">
            <div className="cp-m-card-top">
              <span className="cp-m-card-badge">{english ? "Commute Audio" : "通勤播客"}</span>
              <span className="cp-m-card-mono">…</span>
            </div>
            <h2 className="cp-m-pod-deck-title">{english ? "Syncing your podcast library…" : "正在加载你的通勤节目…"}</h2>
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
              const hasMp3 = ep.status === "ready" && !ep.audio_expired;
              return (
                <article
                  key={ep.id}
                  className={`cp-m-swipe-card cp-m-pod-deck-card${idx === 0 ? " is-primary" : ""}`}
                  data-testid={idx === 0 ? "mobile-commute-podcast-card" : `mobile-podcast-card-${ep.id}`}
                >
                  <div className="cp-m-card-top">
                    <span className={`cp-m-card-badge${hasMp3 ? " is-online" : ""}`}>
                      {hasMp3
                        ? english
                          ? "Audio Ready"
                          : "通勤音频"
                        : english
                          ? "Script Draft"
                          : "讲稿待合成"}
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
                    {ep.topic || (english ? "Commute Review" : "错题复盘 · 架构追问")}
                  </p>

                  <div className="cp-m-pod-deck-foot">
                    {hasMp3 ? (
                      <Link
                        to={`/library/podcasts?episode=${ep.id}`}
                        className="ib-v33-mob-pill-cta is-primary"
                        data-testid={idx === 0 ? "mobile-podcast-open-player" : `mobile-podcast-open-player-${ep.id}`}
                      >
                        {ep.position_seconds > 0
                          ? english
                            ? "▶ Resume"
                            : "▶ 继续收听"
                          : english
                            ? "▶ Listen"
                            : "▶ 立即收听"}
                      </Link>
                    ) : ttsConfigured ? (
                      <Link
                        to="/library/podcasts"
                        className="ib-v33-mob-pill-cta is-primary"
                      >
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
          <article className="cp-m-swipe-card cp-m-pod-deck-card is-primary is-single-card" data-testid="mobile-commute-podcast-card">
            <div className="cp-m-card-top">
              <span className="cp-m-card-badge is-seal">{english ? "Commute Audio" : "双人通勤电台"}</span>
              <span className="cp-m-card-mono cp-tabular">5-8m</span>
            </div>
            <h2 className="cp-m-pod-deck-title">
              {english
                ? "Turn recent gaps into a commute episode"
                : "把近期薄弱项做成一集通勤播客"}
            </h2>
            <p className="cp-m-pod-deck-meta">
              {english ? "Listen hands-free, then drill aloud." : "路上听透关键追问，下车直接开口练"}
            </p>
            <div className="cp-m-pod-deck-foot">
              <button
                type="button"
                className="ib-v33-mob-pill-cta is-primary"
                disabled={synthesizingPodcast}
                onClick={() => void handleSynthesizeCommutePodcast()}
              >
                {synthesizingPodcast
                  ? english
                    ? "Generating…"
                    : "正在生成…"
                  : english
                    ? "▶ Generate First Episode"
                    : "▶ 生成首期播客"}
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
              <p className="cp-m-empty-hint">{english ? "Loading transcript…" : "正在读取逐字稿…"}</p>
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
            <Link to="/library/questions" className="cp-m-more-row" onClick={() => setMobileLibDrawerOpen(false)}>
              <span>{english ? "My Question Bank" : "我的题库"}</span>
              <span className="cp-m-more-tag cp-tabular">{counts.questions ?? 0}</span>
            </Link>
            <Link to="/library/podcasts" className="cp-m-more-row" onClick={() => setMobileLibDrawerOpen(false)}>
              <span>{english ? "All Podcast Episodes" : "全部播客节目"}</span>
              <span className="cp-m-more-tag cp-tabular">{allEpisodes.length}</span>
            </Link>
            <Link to="/twin" className="cp-m-more-row" onClick={() => setMobileLibDrawerOpen(false)}>
              <span>{english ? "Digital Twin & Pitch Scripts" : "数字分身与讲述稿"}</span>
              <span className="cp-m-more-tag cp-tabular">{counts.projects ?? 0}</span>
            </Link>
            <Link to="/library/materials" className="cp-m-more-row" onClick={() => setMobileLibDrawerOpen(false)}>
              <span>{english ? "Study Notes & Materials" : "复习笔记与资料"}</span>
              <span className="cp-m-more-tag cp-tabular">{counts.materials ?? 0}</span>
            </Link>
            <Link to="/library/history" className="cp-m-more-row" onClick={() => setMobileLibDrawerOpen(false)}>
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
            <h1 className="ib-v32-hub-title">{english ? "Bank & Podcast" : "题库与播客"}</h1>
            <p className="ib-v32-hub-sub">
              {english
                ? "Questions, bi-directional notes, project proof & commute audio"
                : "沉淀真题、双链错题切片、项目库与双人通勤播客"}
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
            {generatingPack ? "正在生成…" : "生成岗位母题"}
          </button>
          <ButtonLink to="/library/notes?import=1" primary>
            <Icon name="paperclip" />
            导入面经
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
          <strong className="ib-v32-defense-title">今日待复测薄弱项</strong>
          <span className="ib-v32-status-chip is-ready">1 / 3 / 7 天隔日快测</span>
        </div>
        <ButtonLink to="/exam" primary>
          开启 1 分钟复测 →
        </ButtonLink>
      </section>

      <div className="ial-library-grid cp-lib-grid-6" data-testid="library-orthogonal-grid">
        {sections.map(({ id, title, description, unit }) => {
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
              <h2>{title}</h2>
              <p>{description}</p>
              <span className="ial-count">
                <strong className="cp-tabular">{counts[id] ?? "—"}</strong>
                <small>{counts[id] == null ? "数量暂不可用" : unit}</small>
              </span>
            </Link>
          );
        })}
      </div>
      <section className="ib-v5-card" data-testid="library-knowledge-graph">
        <div className="ib-v5-section-head">
          <div>
            <span className="ib-v5-kicker">
              {hasPersonalLibraryContent
                ? english
                  ? "Knowledge Causal Graph · Bi-Directional Slices"
                  : "知识因果关联图谱 · 双链错题切片"
                : english
                  ? "Sample Graph · Populates automatically as you add notes & materials"
                  : "示例图谱 · 沉淀笔记或项目后自动生成你的专属知识图谱"}
            </span>
            <h2 className="ib-v5-section-title">
              {hasPersonalLibraryContent
                ? english
                  ? "Knowledge Causal Graph & Bi-Directional Notes"
                  : "知识因果关联图谱与错题双链切片"
                : english
                  ? "Knowledge Causal Graph (Sample)"
                  : "知识因果关联图谱与错题双链切片（示例）"}
            </h2>
          </div>
          <ButtonLink to="/library/notes">打开双链笔记与真题库</ButtonLink>
        </div>
        <div className="ib-v5-grid-2">
          <div className="cp-tb-svg-scroll">
            <svg
              viewBox="0 0 580 200"
              width="100%"
              height="190"
              role="img"
              aria-label={english ? "Knowledge Causal Graph" : "知识因果关联图谱"}
            >
              <line x1="110" y1="64" x2="290" y2="44" stroke="var(--cp-border-strong)" strokeWidth="1.25" />
              <line x1="290" y1="44" x2="470" y2="68" stroke="var(--cp-border-strong)" strokeWidth="1.25" />
              <line x1="110" y1="64" x2="200" y2="146" stroke="var(--cp-border-strong)" strokeWidth="1.25" />
              <line x1="290" y1="44" x2="200" y2="146" stroke="var(--cp-border-strong)" strokeWidth="1.25" />
              <line x1="290" y1="44" x2="390" y2="148" stroke="var(--cp-border-strong)" strokeWidth="1.25" />
              <line x1="470" y1="68" x2="390" y2="148" stroke="var(--cp-border-strong)" strokeWidth="1.25" />
              {graphNodes.map((node, idx) => {
                const active = idx === selectedGraphIdx;
                return (
                  <g
                    key={node.id}
                    onClick={() => setSelectedGraphIdx(idx)}
                    style={{ cursor: "pointer" }}
                  >
                    <rect
                      x={node.x - 74}
                      y={node.y - 18}
                      width="148"
                      height="36"
                      rx="8"
                      fill={active ? "var(--cp-accent-solid)" : "var(--cp-bg-elevated)"}
                      stroke={active ? "var(--cp-accent-solid)" : "var(--cp-border-strong)"}
                      strokeWidth="1.25"
                    />
                    <text
                      x={node.x}
                      y={node.y + 4}
                      textAnchor="middle"
                      fontSize="11.5"
                      fontWeight="600"
                      fill={active ? "var(--cp-text-on-accent)" : "var(--cp-text-primary)"}
                    >
                      {node.label}
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>
          <div className="ib-v5-card">
            <div className="ib-v5-section-head">
              <strong>{activeGraphNode?.label}</strong>
              <span className="ib-v5-prov-badge is-code">
                {hasPersonalLibraryContent
                  ? english
                    ? "Knowledge Causal Graph"
                    : "知识因果关联图谱"
                  : english
                    ? "Sample Node"
                    : "示例节点"}
              </span>
            </div>
            <p className="ib-v5-section-sub">{activeGraphNode?.summary}</p>
            <div className="ib-v5-hub-toolbar">
              {(activeGraphNode?.links ?? []).map((lnk) => (
                <span key={lnk} className="ib-v5-prov-badge is-rubric">
                  ↔ {lnk}
                </span>
              ))}
            </div>
          </div>
        </div>
      </section>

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
          <h2>
            <Icon name="podcasts" tile />
            继续通勤播客 · 双人电台（面试官追问 × 架构师拆解）
          </h2>
          <div className="ib-v5-hub-toolbar">
            <small className="cp-tabular">
              {resumed ? "上次听到 " + duration(resumed.position_seconds) : ""}
            </small>
            <button
              type="button"
              className="ial-button"
              data-testid="library-synthesize-commute-podcast-btn"
              disabled={synthesizingPodcast}
              onClick={() => void handleSynthesizeCommutePodcast()}
            >
              {synthesizingPodcast ? "正在合成双人电台…" : "一键合成今日通勤播客"}
            </button>
          </div>
        </header>
        {podcastStatus ? (
          <p className="ib-v5-section-sub" role="status">
            {podcastStatus}
          </p>
        ) : null}
        {episode && !podcasts.error ? (
          <div className="ial-podcast-home-row cp-lib-podcast-row">
            <div className="cp-lib-wave-wrap">
              <LiveWaveform
                playing={false}
                bars={18}
                progress={episodeProgress}
                ariaLabel={`${episode.title} 播放进度`}
              />
            </div>
            <div>
              <strong>{episode.title}</strong>
              <small className="cp-tabular">
                {[
                  episode.topic,
                  episode.duration_seconds > 0
                    ? duration(episode.duration_seconds)
                    : "双人播客文稿已就绪",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </small>
              {!episodeHasMp3 && scriptSummaryByEp[episode.id] ? (
                <p className="ib-v5-section-sub" style={{ marginTop: 4 }}>
                  {scriptSummaryByEp[episode.id].slice(0, 118)}
                  {scriptSummaryByEp[episode.id].length > 118 ? "…" : ""}
                </p>
              ) : null}
            </div>
            <div className="ib-v5-hub-toolbar">
              {!episodeHasMp3 && !ttsConfigured ? (
                <Link
                  to="/settings?tab=models&focus=tts"
                  className="ib-v5-btn ib-v5-btn--primary"
                  data-testid="library-podcast-setup-tts-btn"
                >
                  {english ? "Setup Natural Voice →" : "去配置真人音色 →"}
                </Link>
              ) : null}
              <ButtonLink to={`/library/podcasts?episode=${episode.id}`} primary={episodeHasMp3 || ttsConfigured}>
                {episodeHasMp3 ? (resumed ? "继续听" : "播放这集") : ttsConfigured ? "去合成音频" : "查看完整文稿"}
              </ButtonLink>
            </div>
          </div>
        ) : (
          <div className="ial-toolbar">
            <small>
              {podcasts.error
                ? "节目库暂不可用"
                : podcasts.loading
                  ? "正在读取节目…"
                  : "暂无可播放节目"}
            </small>
            <ButtonLink to="/library/podcasts">打开播客库</ButtonLink>
          </div>
        )}
      </section>
    </>
  );
}

export default function Library() {
  const { section } = useParams();
  if (section === "podcasts") {
    return (
      <div className="ial-page" key={getWorkspace() + ":podcasts"}>
        <Link className="ial-back" to="/library">
          返回资料库 <Icon name="chevron" />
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
            返回资料库 <Icon name="chevron" />
          </Link>
          <selected.Component />
        </>
      ) : (
        <LibraryHome />
      )}
    </div>
  );
}
