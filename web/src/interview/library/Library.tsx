import { useEffect, useMemo, useState } from "react";
import { Link, Navigate, useParams, useSearchParams } from "react-router-dom";
import { authApi } from "../../api/auth";
import { api, getWorkspace } from "../../api/client";
import { cleanCurriculumLessonTitle } from "../../api/curriculum";
import {
  knowledgeApi,
  subscribeKnowledgeScopeChanged,
  type KnowledgeSummaryResponse,
} from "../../api/knowledge";
import { podcastApi, type PodcastEpisode } from "../../api/podcasts";
import { useLocale } from "../../i18n";
import {
  invalidateTwinAndLibrary,
  useAppQuery,
  useOptionalQueryClient,
} from "../../query/client";
import { librarySummaryQuery } from "../../query/keys";
import { prefetchRoute } from "../../query/prefetch";
import { LibraryReelWaveDoodle } from "../kit/ConsoleArtwork";
import { LiveWaveform } from "../kit/MotionFeedback";
import { useOnboarding } from "../onboarding/OnboardingContext";
import { usePackCapabilities } from "../packCapabilities";
import {
  canPreview,
  duration,
  isEpisodeCachedOffline,
  readyEpisodes,
  resolvePodcastPlaybackTier,
  type PodcastPlaybackTierMeta,
} from "../../podcasts/library/model";
import { History, Materials } from "./Collections";
import CommuteSourceSynthesizer from "./CommuteSourceSynthesizer";
import LibraryPillarBar, { resolveActivePillar } from "./LibraryPillarBar";
import LongTermMemorySection from "./LongTermMemorySection";
import Podcasts from "./Podcasts";
import Questions from "./Questions";
import "./library-v3-bento.css";

function BentoIcon({ name }: { name: "layers" | "doc" | "repo" | "jd" | "note" | "book" | "brain" | "headphones" | "play" }) {
  if (name === "layers") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <polygon points="12 3 3 8 12 13 21 8 12 3" />
        <polyline points="3 13 12 18 21 13" />
        <polyline points="3 18 12 23 21 18" />
      </svg>
    );
  }
  if (name === "doc") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" />
        <polyline points="14 3 14 8 19 8" />
        <line x1="9" y1="13" x2="15" y2="13" />
        <line x1="9" y1="17" x2="13" y2="17" />
      </svg>
    );
  }
  if (name === "repo") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
        <polyline points="9 14 11 12 9 10" />
        <line x1="13" y1="14" x2="15" y2="14" />
      </svg>
    );
  }
  if (name === "jd") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <rect x="3" y="7" width="18" height="13" rx="2" />
        <path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
        <line x1="3" y1="12" x2="21" y2="12" />
      </svg>
    );
  }
  if (name === "note") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M12 20h9" />
        <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
      </svg>
    );
  }
  if (name === "book") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
        <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
      </svg>
    );
  }
  if (name === "brain") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <ellipse cx="12" cy="6" rx="7" ry="3" />
        <path d="M5 6v6c0 1.7 3.1 3 7 3s7-1.3 7-3V6" />
        <path d="M5 12v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6" />
      </svg>
    );
  }
  if (name === "play") {
    return (
      <svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true">
        <polygon points="8,5 19,12 8,19" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4 14v-2a8 8 0 0 1 16 0v2" />
      <rect x="3" y="14" width="4" height="6" rx="1.5" />
      <rect x="17" y="14" width="4" height="6" rx="1.5" />
    </svg>
  );
}

function tierPillTone(
  tier: PodcastPlaybackTierMeta["tier"],
  episode?: PodcastEpisode,
): "amber" | "seal" | "neutral" {
  if (
    episode &&
    (episode.audio_expired || episode.status === "audio_failed" || episode.status === "script_failed")
  ) {
    return "seal";
  }
  if (tier === "synthesizing_audio") return "amber";
  return "neutral";
}

function LibraryHome() {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const { state: obState } = useOnboarding();
  const caps = usePackCapabilities({ onboarding: obState });
  const consulting = caps.isConsulting;
  const queryClient = useOptionalQueryClient();
  const summaryQuery = useAppQuery(librarySummaryQuery());
  const summary = summaryQuery.data;

  const [kbSummary, setKbSummary] = useState<KnowledgeSummaryResponse | null>(null);
  const [generatingPack, setGeneratingPack] = useState(false);
  const [packMsg, setPackMsg] = useState<string | null>(null);
  const [offlineCachedByEp, setOfflineCachedByEp] = useState<Record<number, boolean>>({});
  const [scriptByEp, setScriptByEp] = useState<Record<number, string>>({});
  const [loadingScriptId, setLoadingScriptId] = useState<number | null>(null);
  const [scriptError, setScriptError] = useState<string | null>(null);

  const summaryLoading = summaryQuery.isPending && !summary;

  useEffect(() => {
    let active = true;
    const loadScope = () => {
      void knowledgeApi
        .getSummary()
        .then((res) => {
          if (active) setKbSummary(res);
        })
        .catch(() => {});
    };
    loadScope();
    const unsub = subscribeKnowledgeScopeChanged(loadScope);
    return () => {
      active = false;
      unsub();
    };
  }, []);

  const allEpisodes = summary?.podcasts?.episodes ?? [];
  const ready = readyEpisodes(allEpisodes);
  const resumed = useMemo(
    () =>
      ready
        .filter(
          (ep) =>
            ep.position_seconds > 0 &&
            (ep.duration_seconds <= 0 || ep.position_seconds < ep.duration_seconds - 5),
        )
        .sort((a, b) => b.id - a.id)[0] ?? null,
    [ready],
  );
  const featuredEpisode: PodcastEpisode | null = resumed ?? ready[0] ?? allEpisodes[0] ?? null;

  useEffect(() => {
    if (!featuredEpisode) return;
    let cancelled = false;
    void isEpisodeCachedOffline(featuredEpisode.id).then((cached) => {
      if (!cancelled) {
        setOfflineCachedByEp((prev) => ({ ...prev, [featuredEpisode.id]: cached }));
      }
    });
    return () => {
      cancelled = true;
    };
  }, [featuredEpisode]);

  const docsCount = kbSummary?.counts_by_kind?.uploaded_file ?? 0;
  const projectsCount = kbSummary?.counts_by_kind?.project_dossier ?? summary?.counts?.projects ?? 0;
  const jdsCount = kbSummary?.counts_by_kind?.jd_source ?? 0;
  const studyNotesCount = kbSummary?.counts_by_kind?.library_note ?? summary?.counts?.study_notes ?? 0;
  const totalIndexedAssets =
    kbSummary?.total_ready ?? docsCount + projectsCount + jdsCount + studyNotesCount;

  const questionsCount = summary?.counts?.questions ?? 0;
  const wrongCount = summary?.counts?.wrong_questions ?? 0;
  const extractCount = summary?.counts?.notes ?? 0;
  const memoryCount = summary?.counts?.memory ?? 0;
  const coreMemoryCount = summary?.counts?.core_memory ?? 0;
  const dreamPending = summary?.counts?.dream_pending ?? 0;
  const dreamLastDate = summary?.dream_last_date ?? null;
  const latestMemoryPreview = summary?.latest_memory_preview ?? null;
  const recentNoteTitle = summary?.recent_note_titles?.[0] ?? null;
  const ttsConfigured = Boolean(summary?.audio_capabilities?.tts_configured);
  const curriculumSummary =
    summary?.curriculum && summary.curriculum.total_lessons > 0
      ? summary.curriculum
      : null;
  const curriculumTotal = curriculumSummary?.total_lessons ?? 0;
  const curriculumMastered = curriculumSummary?.mastered_lessons ?? 0;
  const curriculumDueCards = curriculumSummary?.due_cards ?? 0;

  async function handlePreviewFeaturedScript(ep: PodcastEpisode) {
    if (loadingScriptId === ep.id) return;
    setLoadingScriptId(ep.id);
    setScriptError(null);
    try {
      const payload = await api.get<{ script?: string }>(`/podcasts/episodes/${ep.id}/script`);
      const textBody = (payload?.script || "").trim();
      setScriptByEp((prev) => ({ ...prev, [ep.id]: textBody || text("暂无讲稿内容。", "No transcript yet.") }));
    } catch {
      try {
        const fallback = await podcastApi.script(ep.id);
        setScriptByEp((prev) => ({ ...prev, [ep.id]: fallback.script || "" }));
      } catch (err) {
        setScriptError(
          err instanceof Error && err.message
            ? err.message
            : text("暂时无法读取讲稿。", "Unable to load transcript."),
        );
      }
    } finally {
      setLoadingScriptId(null);
    }
  }

  async function handleExpandStarterPack() {
    setGeneratingPack(true);
    setPackMsg(null);
    try {
      const res = await authApi.generateStarterPack({ count: 6, force: true });
      if (res.status === "llm_unconfigured") {
        setPackMsg(
          res.message ||
            text(
              "请先在设置中配置可用的大模型连接。",
              "Please configure an AI model in Settings first.",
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
        if (queryClient) invalidateTwinAndLibrary(queryClient);
        else void summaryQuery.refetch();
      }
    } catch (err) {
      setPackMsg(
        err instanceof Error
          ? err.message
          : text("生成母题包失败，请稍后重试。", "Failed to generate starter pack."),
      );
    } finally {
      setGeneratingPack(false);
    }
  }

  const featuredTier = featuredEpisode
    ? resolvePodcastPlaybackTier(featuredEpisode, {
        offlineCached: Boolean(offlineCachedByEp[featuredEpisode.id]),
      })
    : null;
  const featuredProgress =
    featuredEpisode && featuredEpisode.duration_seconds > 0
      ? Math.min(1, Math.max(0, featuredEpisode.position_seconds / featuredEpisode.duration_seconds))
      : 0;

  return (
    <div className="cp-bento-home" data-testid="library-bento-home">
      <header className="cp-bento-head">
        <div className="cp-bento-head-left">
          <div className="cp-bento-title-row">
            <h1>
              {consulting
                ? text("案例库与资料", "Cases & Materials")
                : text("题库与资料", "Library & Knowledge")}
            </h1>
            <LibraryReelWaveDoodle />
          </div>
          <p className="cp-bento-subtitle">
            {consulting
              ? text(
                  "按商业资料、案例题库、记忆与通勤播客归档，对话与案例模拟自动查证引用。",
                  "Organized across Business Docs, Case Bank, Memory, and Podcasts with automatic practice grounding.",
                )
              : text(
                  "按资料库、题库、记忆与播客归档，对话与模拟面试自动查证引用。",
                  "Organized across Materials, Questions, Memory, and Podcasts with automatic chat grounding.",
                )}
          </p>
        </div>
        <div className="cp-bento-head-actions">
          <Link
            to="/settings?tab=models&focus=rag"
            className="cp-bento-btn-ghost"
            data-testid="bento-rag-settings-link"
          >
            {consulting
              ? text("检索偏好", "Retrieval Settings")
              : text("搜索增强设置", "Retrieval Settings")}
          </Link>
          <Link
            to="/library/materials?tab=docs"
            className="cp-bento-btn-primary"
            data-testid="bento-import-materials-cta"
          >
            {text("+ 导入资料", "+ Import Materials")}
          </Link>
        </div>
      </header>

      {packMsg ? (
        <p className="cp-bento-pack-status" role="status" data-testid="bento-starter-pack-msg">
          {packMsg}
        </p>
      ) : null}

      <div className="cp-bento-stack">
        {/* ROW 1: 7:5 ASYMMETRIC SPLIT (资料库 Hero + 题库) */}
        <div className="cp-bento-row-7-5">
          <section className="cp-bento-card" data-testid="bento-card-materials">
            <div className="cp-bento-card-top">
              <div className="cp-bento-card-head">
                <div className="cp-bento-card-title-group">
                  <span className="cp-bento-icon is-accent">
                    <BentoIcon name="layers" />
                  </span>
                  <h2>{consulting ? text("商业资料", "Business Docs") : text("资料库", "Materials")}</h2>
                  <span className="cp-bento-rag-pill" data-testid="bento-rag-ready-pill">
                    <span className="cp-bento-rag-dot" aria-hidden="true" />
                    <span className="cp-tabular cp-bento-rag-label-desktop">
                      {summaryLoading
                        ? text("AI 自动检索 · 读取中…", "AI Auto-Search · Loading…")
                        : english
                          ? `AI Auto-Search · ${totalIndexedAssets} ready`
                          : `AI 自动检索 · 共 ${totalIndexedAssets} 份就绪`}
                    </span>
                    <span className="cp-tabular cp-bento-rag-label-mobile">
                      {summaryLoading
                        ? text("AI 自动检索 · …", "AI Search · …")
                        : english
                          ? `AI Search · ${totalIndexedAssets}`
                          : `AI 自动检索 · ${totalIndexedAssets} 份`}
                    </span>
                  </span>
                </div>
                <Link
                  to="/library/materials?tab=docs"
                  className="cp-bento-card-arrow"
                  aria-label={consulting ? text("进入商业资料", "Open Business Docs") : text("进入资料库", "Open Materials")}
                >
                  ↗
                </Link>
              </div>
              <p className="cp-bento-card-desc">
                {consulting
                  ? text(
                      "行业报告、商业案例经历、岗位 JD 与复盘笔记，对话与案例模拟自动引用。",
                      "Reports, case dossiers, target JDs, and notes — automatically referenced in practice.",
                    )
                  : text(
                      "文档、项目档案、心仪 JD 与复习笔记，伴学与模考自动查证原文，无需手动 @。",
                      "Docs, project dossiers, shortlisted JDs, and study notes — automatically retrieved in chat.",
                    )}
              </p>

              {curriculumSummary ? (
                <div
                  className="cp-bento-curriculum-strip"
                  data-testid="library-curriculum-resume-strip"
                >
                  <span className="cp-bento-icon is-online cp-bento-curriculum-icon">
                    <BentoIcon name="book" />
                  </span>
                  <Link
                    to="/library/materials?tab=curriculum"
                    className="cp-bento-curriculum-main"
                    data-testid="library-curriculum-open-tab"
                    aria-describedby="cp-bento-curriculum-resume-sub"
                    onMouseEnter={() => prefetchRoute("/library/materials")}
                  >
                    <div className="cp-bento-curriculum-title-line">
                      <strong>{consulting ? text("商业精讲", "Case Curriculum") : text("系统精讲", "Curriculum")}</strong>
                      <span
                        className={`cp-bento-pill ${curriculumMastered > 0 ? "is-pass" : "is-neutral"} cp-tabular`}
                      >
                        {english
                          ? `${curriculumMastered}/${curriculumTotal} lessons`
                          : `${curriculumMastered}/${curriculumTotal} 讲`}
                      </span>
                    </div>
                  </Link>
                  <span id="cp-bento-curriculum-resume-sub" className="cp-bento-curriculum-sub">
                    {curriculumSummary.next_lesson_order_no != null
                      ? text(
                          `继续第 ${curriculumSummary.next_lesson_order_no} 讲 · ${cleanCurriculumLessonTitle(curriculumSummary.next_lesson_title)}`,
                          `Resume L${curriculumSummary.next_lesson_order_no} · ${cleanCurriculumLessonTitle(curriculumSummary.next_lesson_title)}`,
                        )
                      : text(
                          `继续精读 · ${cleanCurriculumLessonTitle(curriculumSummary.next_lesson_title)}`,
                          `Resume · ${cleanCurriculumLessonTitle(curriculumSummary.next_lesson_title)}`,
                        )}
                  </span>
                  <div className="cp-bento-curriculum-actions">
                    {curriculumDueCards > 0 ? (
                      <Link
                        to={`${
                          curriculumSummary.last_study_session_id
                            ? `/chat/${curriculumSummary.last_study_session_id}`
                            : "/chat"
                        }?study_note=${curriculumSummary.next_lesson_id}&tab=srs&srs_filter=due`}
                        className="cp-bento-curriculum-due-btn"
                        data-testid="library-curriculum-due-btn"
                      >
                        {text(`到期抽查 · ${curriculumDueCards} →`, `Due SRS · ${curriculumDueCards} →`)}
                      </Link>
                    ) : (
                      <Link
                        to={`${
                          curriculumSummary.last_study_session_id
                            ? `/chat/${curriculumSummary.last_study_session_id}`
                            : "/chat"
                        }?study_note=${curriculumSummary.next_lesson_id}&tab=read`}
                        className="cp-bento-curriculum-read-btn"
                      >
                        {text("进入精读 →", "Study →")}
                      </Link>
                    )}
                  </div>
                </div>
              ) : null}

              <div className="cp-bento-asset-grid">
                <Link
                  to="/library/materials?tab=docs"
                  className="cp-bento-asset-tile"
                  data-testid="bento-asset-docs"
                  onMouseEnter={() => prefetchRoute("/library/materials")}
                >
                  <div className="cp-bento-asset-left">
                    <span className="cp-bento-icon is-accent">
                      <BentoIcon name="doc" />
                    </span>
                    <div className="cp-bento-asset-meta">
                      <div className="cp-bento-asset-title-line">
                        <strong>{consulting ? text("商业文档", "Business Docs") : text("参考文档", "Docs")}</strong>
                        <span className={summaryLoading ? "cp-bento-count-shimmer" : undefined}>
                          {summaryLoading ? "—" : english ? `${docsCount}` : `${docsCount} 篇`}
                        </span>
                      </div>
                      <span className="cp-bento-asset-desc">
                        {consulting
                          ? text("PDF · PPTX · 行业报告", "PDF · PPTX · Industry Reports")
                          : text("PDF · Markdown · 讲义", "PDF · Markdown · Slides")}
                      </span>
                    </div>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>

                <Link
                  to="/library/projects"
                  className="cp-bento-asset-tile"
                  data-testid="bento-asset-projects"
                  onMouseEnter={() => prefetchRoute("/library/projects")}
                >
                  <div className="cp-bento-asset-left">
                    <span className="cp-bento-icon is-online">
                      <BentoIcon name={consulting ? "jd" : "repo"} />
                    </span>
                    <div className="cp-bento-asset-meta">
                      <div className="cp-bento-asset-title-line">
                        <strong>{consulting ? text("商业案例", "Business Cases") : text("项目档案", "Projects")}</strong>
                        <span className={summaryLoading ? "cp-bento-count-shimmer" : undefined}>
                          {summaryLoading ? "—" : english ? `${projectsCount}` : `${projectsCount} 项`}
                        </span>
                      </div>
                      <span className="cp-bento-asset-desc">
                        {consulting
                          ? text("脱敏案例卡片与量化商业成果", "Redacted case stories & impact")
                          : text("脱敏架构卡片与工程亮点", "Redacted architecture & highlights")}
                      </span>
                    </div>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>

                <Link
                  to="/library/materials?tab=jds"
                  className="cp-bento-asset-tile"
                  data-testid="bento-asset-jds"
                  onMouseEnter={() => prefetchRoute("/library/materials")}
                >
                  <div className="cp-bento-asset-left">
                    <span className="cp-bento-icon is-slate">
                      <BentoIcon name="jd" />
                    </span>
                    <div className="cp-bento-asset-meta">
                      <div className="cp-bento-asset-title-line">
                        <strong>{consulting ? text("岗位 JD", "Target JDs") : text("收藏 JD", "Shortlisted JDs")}</strong>
                        <span className={summaryLoading ? "cp-bento-count-shimmer" : undefined}>
                          {summaryLoading ? "—" : english ? `${jdsCount}` : `${jdsCount} 份`}
                        </span>
                      </div>
                      <span className="cp-bento-asset-desc">
                        {consulting
                          ? text("咨询与战略岗位能力要求拆解", "Target roles & capability focus")
                          : text("心仪岗位与能力匹配靶心", "Target roles & calibration")}
                      </span>
                    </div>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>

                <Link
                  to="/library/materials?tab=notes"
                  className="cp-bento-asset-tile"
                  data-testid="bento-asset-notes"
                  onMouseEnter={() => prefetchRoute("/library/materials")}
                >
                  <div className="cp-bento-asset-left">
                    <span className="cp-bento-icon is-amber">
                      <BentoIcon name="note" />
                    </span>
                    <div className="cp-bento-asset-meta">
                      <div className="cp-bento-asset-title-line">
                        <strong>{consulting ? text("复盘笔记", "Review Notes") : text("复习笔记", "Study Notes")}</strong>
                        <span className={summaryLoading ? "cp-bento-count-shimmer" : undefined}>
                          {summaryLoading ? "—" : english ? `${studyNotesCount}` : `${studyNotesCount} 篇`}
                        </span>
                      </div>
                      <span className="cp-bento-asset-desc">
                        {consulting
                          ? text("MECE 框架与案例复盘总结", "MECE frameworks & case takeaways")
                          : text("知识卡片与个人复盘总结", "Revision notes & key takeaways")}
                      </span>
                    </div>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>
              </div>
            </div>

            <div className="cp-bento-card-foot">
              <span className="cp-bento-foot-hint">
                {recentNoteTitle
                  ? text(`最近更新：${recentNoteTitle}`, `Latest: ${recentNoteTitle}`)
                  : text("上传文档或导入 JD 后自动纳入对话检索", "Uploads & JDs index automatically")}
              </span>
              <Link to="/library/materials?tab=docs" className="cp-bento-foot-link">
                {text("管理全部资料 →", "Manage All →")}
              </Link>
            </div>
          </section>

          <section className="cp-bento-card" data-testid="bento-card-questions">
            <div className="cp-bento-card-top">
              <div className="cp-bento-card-head">
                <div className="cp-bento-card-title-group">
                  <span className={`cp-bento-icon ${wrongCount > 0 ? "is-seal" : "is-accent"}`}>
                    <BentoIcon name="book" />
                  </span>
                  <h2>{consulting ? text("案例题库", "Case Bank") : text("题库", "Questions")}</h2>
                  <span className="cp-bento-card-count">
                    {summaryLoading
                      ? "—"
                      : english
                        ? `${questionsCount}`
                        : `${questionsCount} 题`}
                  </span>
                </div>
                <Link
                  to="/library/questions"
                  className="cp-bento-card-arrow"
                  aria-label={consulting ? text("进入案例题库", "Open Case Bank") : text("进入题库", "Open Questions")}
                >
                  ↗
                </Link>
              </div>
              <p className="cp-bento-card-desc">
                {consulting
                  ? text(
                      "沉淀高频商业案例、自动汇集薄弱复盘与面经拆题。",
                      "Manage core business cases, review items, and extracted interview notes.",
                    )
                  : text(
                      "沉淀高频母题、自动汇集未攻克错题与面经拆题。",
                      "Manage core questions, unresolved mistakes, and extracted interview notes.",
                    )}
              </p>

              <div className="cp-bento-rows">
                <Link
                  to="/library/questions"
                  className="cp-bento-row-link"
                  data-testid="bento-row-bank"
                  onMouseEnter={() => prefetchRoute("/library/questions")}
                >
                  <div className="cp-bento-row-main">
                    <div className="cp-bento-row-title-line">
                      <strong>{consulting ? text("我的案例题库", "Case & Question Bank") : text("我的题库", "Question Bank")}</strong>
                      <span className="cp-bento-pill is-neutral">
                        {summaryLoading ? "—" : english ? `${questionsCount}` : `${questionsCount} 题`}
                      </span>
                    </div>
                    <span className="cp-bento-row-sub">
                      {consulting
                        ? text("按案例主题、难度或收藏筛选练习", "Filter by case topic, difficulty, or favorites")
                        : text("按能力域、难度或收藏筛选练习", "Filter by domain, difficulty, or favorites")}
                    </span>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>

                <Link
                  to="/library/questions?tab=wrong"
                  className="cp-bento-row-link"
                  data-testid="bento-row-wrong"
                  onMouseEnter={() => prefetchRoute("/library/questions")}
                >
                  <div className="cp-bento-row-main">
                    <div className="cp-bento-row-title-line">
                      <strong>{consulting ? text("错题复盘", "Mistake Review") : text("错题本", "Wrong Book")}</strong>
                      <span className={`cp-bento-pill ${!summaryLoading && wrongCount > 0 ? "is-seal" : "is-neutral"}`}>
                        {summaryLoading
                          ? "—"
                          : wrongCount > 0
                            ? english
                              ? `${wrongCount} to review`
                              : `${wrongCount} 题待攻克`
                            : text("暂无待攻克", "All clear")}
                      </span>
                    </div>
                    <span className="cp-bento-row-sub">
                      {text("来自测评未通过与部分得分题", "Aggregated from missed & partial exam answers")}
                    </span>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>

                <Link
                  to="/library/questions?tab=extract"
                  className="cp-bento-row-link"
                  data-testid="bento-row-extract"
                  onMouseEnter={() => prefetchRoute("/library/notes")}
                >
                  <div className="cp-bento-row-main">
                    <div className="cp-bento-row-title-line">
                      <strong>{text("面经拆题", "Interview Notes")}</strong>
                      <span className="cp-bento-pill is-neutral">
                        {summaryLoading ? "—" : english ? `${extractCount} notes` : `${extractCount} 条真题`}
                      </span>
                    </div>
                    <span className="cp-bento-row-sub">
                      {text("粘贴面经原文批量提取入库", "Paste interview writeups to extract questions")}
                    </span>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>
              </div>
            </div>

            <div className="cp-bento-card-foot">
              <button
                type="button"
                className="cp-bento-pack-btn"
                data-testid="bento-generate-starter-btn"
                disabled={generatingPack}
                onClick={() => void handleExpandStarterPack()}
              >
                {generatingPack
                  ? text("生成中…", "Generating…")
                  : text("生成岗位母题", "Generate Starter Bank")}
              </button>
              <Link to="/exam?new=1" className="cp-bento-foot-link">
                {text("专项组卷 →", "Focused Exam →")}
              </Link>
            </div>
          </section>
        </div>

        {/* ROW 2: 5:7 ASYMMETRIC CHECKERBOARD SPLIT (记忆 + 播客宽卡) */}
        <div className="cp-bento-row-5-7">
          <section className="cp-bento-card" data-testid="bento-card-memory">
            <div className="cp-bento-card-top">
              <div className="cp-bento-card-head">
                <div className="cp-bento-card-title-group">
                  <span className="cp-bento-icon is-slate">
                    <BentoIcon name="brain" />
                  </span>
                  <h2>{text("记忆", "Memory")}</h2>
                  <span className="cp-bento-card-count">
                    {summaryLoading
                      ? "—"
                      : english
                        ? `${memoryCount}`
                        : `${memoryCount} 条`}
                  </span>
                </div>
                <Link
                  to="/library/memory"
                  className="cp-bento-card-arrow"
                  aria-label={text("进入记忆", "Open Memory")}
                >
                  ↗
                </Link>
              </div>
              <p className="cp-bento-card-desc">
                {consulting
                  ? text(
                      "保存求职背景与表达风格，定期沉淀近期薄弱点。",
                      "Durable profile preferences and periodic weakness consolidation.",
                    )
                  : text(
                      "保存求职背景与偏好，夜间自动沉淀近期薄弱点。",
                      "Durable profile preferences plus nightly Dreaming consolidation.",
                    )}
              </p>

              <div className="cp-bento-rows cp-bento-memory-rows">
                <Link
                  to="/library/memory"
                  className="cp-bento-row-link"
                  data-testid="bento-row-ltm"
                  onMouseEnter={() => prefetchRoute("/library/memory")}
                >
                  <div className="cp-bento-row-main">
                    <div className="cp-bento-row-title-line">
                      <strong>{text("长期记忆", "Long-Term Memory")}</strong>
                      <span className="cp-bento-pill is-neutral">
                        {summaryLoading ? (
                          "—"
                        ) : coreMemoryCount > 0 ? (
                          <>
                            <span className="cp-bento-memory-pill-desktop">
                              {english
                                ? `${memoryCount} active · ${coreMemoryCount} pinned`
                                : `${memoryCount} 条有效 · ${coreMemoryCount} 条核心置顶`}
                            </span>
                            <span className="cp-bento-memory-pill-mobile">
                              {english
                                ? `${memoryCount} · ${coreMemoryCount} pinned`
                                : `${memoryCount} 条 · ${coreMemoryCount} 置顶`}
                            </span>
                          </>
                        ) : english ? (
                          `${memoryCount} active`
                        ) : (
                          `${memoryCount} 条有效`
                        )}
                      </span>
                    </div>
                    <span className="cp-bento-row-sub">
                      {text("目标岗位、经历画像与回答风格", "Role goals, background & style")}
                    </span>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>

                <Link
                  to="/library/memory?tab=dreaming"
                  className="cp-bento-row-link"
                  data-testid="bento-row-dreaming"
                  onMouseEnter={() => prefetchRoute("/library/memory")}
                >
                  <div className="cp-bento-row-main">
                    <div className="cp-bento-row-title-line">
                      <strong>
                        {consulting
                          ? text("薄弱点定期复盘", "Weakness Digest")
                          : text("夜间整理 · Dreaming", "Dreaming")}
                      </strong>
                      <span className={`cp-bento-pill ${dreamPending > 0 ? "is-amber" : "is-neutral"}`}>
                        {dreamPending > 0
                          ? english
                            ? `${dreamPending} pending`
                            : `${dreamPending} 条待审`
                          : dreamLastDate
                            ? dreamLastDate
                            : text("查看报告", "Report")}
                      </span>
                    </div>
                    <span className="cp-bento-row-sub">
                      {text("从近期测评与对话提炼薄弱点", "Distilled insights from exams & chat")}
                    </span>
                  </div>
                  <span className="cp-bento-chevron" aria-hidden="true">›</span>
                </Link>
              </div>
            </div>

            <div className="cp-bento-card-foot">
              <span className="cp-bento-foot-hint">
                {latestMemoryPreview
                  ? text(`最近记住：${latestMemoryPreview}`, `Latest: ${latestMemoryPreview}`)
                  : text("在对话中说「帮我记住…」或进入直接维护", "Say 'remember this' in chat or add directly")}
              </span>
            </div>
          </section>

          <section className="cp-bento-card" data-testid="bento-card-podcasts">
            <div className="cp-bento-card-top">
              <div className="cp-bento-card-head">
                <div className="cp-bento-card-title-group">
                  <span className="cp-bento-icon is-amber">
                    <BentoIcon name="headphones" />
                  </span>
                  <h2>{consulting ? text("通勤播客", "Commute Podcasts") : text("播客", "Podcasts")}</h2>
                  <span className="cp-bento-card-count">
                    {summaryLoading
                      ? "—"
                      : english
                        ? `${allEpisodes.length} episodes`
                        : `${allEpisodes.length} 期节目`}
                  </span>
                </div>
                <Link
                  to="/library/podcasts"
                  className="cp-bento-card-arrow"
                  aria-label={text("进入播客", "Open Podcasts")}
                >
                  ↗
                </Link>
              </div>
              <p className="cp-bento-card-desc">
                {text(
                  "将文档、错题与笔记编成单人讲解或双人对谈，通勤随时听。",
                  "Turn notes, docs, and mistakes into solo or dialogue episodes for your commute.",
                )}
              </p>

              {featuredEpisode && featuredTier ? (
                <div
                  className="cp-bento-podcast-stage"
                  data-testid={`library-podcast-row-${featuredEpisode.id}`}
                >
                  <div className="cp-bento-podcast-left">
                    <Link
                      to={`/library/podcasts?episode=${featuredEpisode.id}`}
                      className="cp-bento-play-btn"
                      aria-label={text(`打开节目 ${featuredEpisode.title}`, `Open ${featuredEpisode.title}`)}
                    >
                      <BentoIcon name="play" />
                    </Link>
                    <div className="cp-bento-podcast-info">
                      <Link
                        to={`/library/podcasts?episode=${featuredEpisode.id}`}
                        className="cp-bento-podcast-title"
                      >
                        {featuredEpisode.title}
                      </Link>
                      <div className="cp-bento-podcast-meta">
                        <span
                          className={`cp-bento-pill is-${tierPillTone(featuredTier.tier, featuredEpisode)}`}
                          data-testid={`podcast-tier-badge-${featuredEpisode.id}`}
                          data-podcast-tier={featuredTier.tier}
                        >
                          {english ? featuredTier.labelEn : featuredTier.labelZh}
                        </span>
                        {featuredEpisode.duration_seconds > 0 ? (
                          <span className="cp-tabular">{duration(featuredEpisode.duration_seconds)}</span>
                        ) : null}
                        {featuredTier.tier === "script_draft" && !ttsConfigured ? (
                          <Link
                            to="/settings?tab=models&focus=tts"
                            className="cp-bento-foot-link"
                            data-testid="library-podcast-setup-tts-btn"
                          >
                            {text("去配置真人音色 →", "Setup Voice →")}
                          </Link>
                        ) : null}
                        {!featuredTier.canPlayAudio && canPreview(featuredEpisode) ? (
                          <button
                            type="button"
                            className="cp-bento-foot-link"
                            style={{ background: "none", border: 0, padding: 0, cursor: "pointer" }}
                            data-testid="podcast-preview-script"
                            disabled={loadingScriptId === featuredEpisode.id}
                            onClick={() => void handlePreviewFeaturedScript(featuredEpisode)}
                          >
                            {loadingScriptId === featuredEpisode.id
                              ? text("读取中…", "Loading…")
                              : text("预览讲稿", "Preview transcript")}
                          </button>
                        ) : null}
                      </div>
                      {scriptError ? <small role="alert">{scriptError}</small> : null}
                      {scriptByEp[featuredEpisode.id] ? (
                        <p className="cp-bento-row-sub" style={{ marginTop: 2 }}>
                          {scriptByEp[featuredEpisode.id].slice(0, 120)}
                          {scriptByEp[featuredEpisode.id].length > 120 ? "…" : ""}
                        </p>
                      ) : null}
                      <div className="cp-bento-podcast-progress" aria-hidden="true">
                        <span style={{ width: `${Math.round(Math.max(0.08, featuredProgress) * 100)}%` }} />
                      </div>
                    </div>
                  </div>
                  <div className="cp-bento-wave-box">
                    <LiveWaveform
                      playing={false}
                      bars={18}
                      progress={featuredProgress || 0.35}
                      ariaLabel={
                        english
                          ? `${featuredEpisode.title} waveform`
                          : `${featuredEpisode.title} 音频波形`
                      }
                    />
                  </div>
                </div>
              ) : (
                <div className="cp-bento-podcast-stage" data-testid="bento-podcast-empty">
                  <div className="cp-bento-podcast-left">
                    <Link
                      to="/library/podcasts?compose=1"
                      className="cp-bento-play-btn"
                      aria-label={text("生成第一期播客", "Create first podcast")}
                    >
                      <BentoIcon name="play" />
                    </Link>
                    <div className="cp-bento-podcast-info">
                      <Link to="/library/podcasts?compose=1" className="cp-bento-podcast-title">
                        {text("还没有通勤播客节目", "No commute episodes yet")}
                      </Link>
                      <div className="cp-bento-podcast-meta">
                        <span>{text("选一份资料或笔记，8 分钟语音复盘随时听", "Pick a note or doc to synthesize an 8-min recap")}</span>
                      </div>
                    </div>
                  </div>
                  <div className="cp-bento-wave-box">
                    <LiveWaveform playing={false} bars={16} progress={0.28} ariaLabel={text("播客声波示意", "Podcast waveform")} />
                  </div>
                </div>
              )}
            </div>

            <div className="cp-bento-card-foot">
              <span className="cp-bento-foot-hint">
                {text("支持多选参考文档、笔记与错题一键合成讲稿", "Synthesize scripts from docs, notes, or projects")}
              </span>
              <Link
                to="/library/podcasts?compose=1"
                className="cp-bento-foot-link"
                data-testid="bento-podcast-compose-link"
              >
                {text("挑选来源生成新节目 →", "Compose New Episode →")}
              </Link>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}

function PodcastsWorkspace() {
  const english = useLocale() === "en";
  const [params] = useSearchParams();
  const autoOpenCompose = params.get("compose") === "1";
  const [synthOpen, setSynthOpen] = useState(autoOpenCompose);
  useEffect(() => {
    if (autoOpenCompose) setSynthOpen(true);
  }, [autoOpenCompose]);
  return (
    <div data-testid="podcasts-pillar-workspace">
      <div className="cp-subhub-head">
        <div className="cp-subhub-head-left">
          <h1>{english ? "Podcasts" : "播客"}</h1>
        </div>
      </div>
      <CommuteSourceSynthesizer
        defaultOpen={autoOpenCompose}
        expanded={synthOpen}
        onExpandedChange={setSynthOpen}
        hideCollapsedOnMobile
      />
      <Podcasts
        synthesizerOpen={synthOpen}
        onToggleSynthesizer={() => setSynthOpen((open) => !open)}
      />
    </div>
  );
}

const VALID_SECTIONS = new Set([
  "materials",
  "projects",
  "questions",
  "notes",
  "memory",
  "podcasts",
  "history",
]);

export default function Library() {
  const { section } = useParams();
  if (section && !VALID_SECTIONS.has(section)) {
    return <Navigate to="/library" replace />;
  }

  let body: JSX.Element;
  if (!section) {
    body = <LibraryHome />;
  } else if (section === "materials") {
    body = <Materials initialTab="docs" />;
  } else if (section === "projects") {
    body = <Materials initialTab="projects" />;
  } else if (section === "questions") {
    body = <Questions initialTab="bank" />;
  } else if (section === "notes") {
    body = <Questions initialTab="extract" />;
  } else if (section === "memory") {
    body = <LongTermMemorySection />;
  } else if (section === "podcasts") {
    body = <PodcastsWorkspace />;
  } else {
    body = <History />;
  }

  return (
    <div className="ial-page" key={getWorkspace() + ":" + (section ?? "home")}>
      {section ? <LibraryPillarBar activePillar={resolveActivePillar(section)} /> : null}
      {body}
    </div>
  );
}
