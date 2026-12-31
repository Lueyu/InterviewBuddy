import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { BookOpen, Lock, RefreshCw, Search as SearchIcon, Sparkles } from "lucide-react";
import {
  cleanCurriculumLessonTitle,
  curriculumApi,
  formatCurriculumOrderCode,
  masteryStatusLabel,
  type CurriculumLessonSummary,
  type CurriculumListResponse,
  type CurriculumProgressResponse,
} from "../../api/curriculum";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { SkeletonRows } from "../kit/MotionFeedback";
import { usePackCapabilities } from "../packCapabilities";
import { CurriculumAuthorModal } from "./CurriculumAuthorModal";
import { CurriculumImportModal } from "./CurriculumImportModal";

type CurriculumStatusFilter = "all" | "in_progress" | "due" | "mastered";

function lessonStudyHref(lesson: CurriculumLessonSummary, tab: "read" | "srs" = "read", srsFilter?: "due" | "weak"): string {
  const base = lesson.last_study_session_id ? `/chat/${lesson.last_study_session_id}` : "/chat";
  const q = new URLSearchParams();
  q.set("study_note", String(lesson.id));
  q.set("tab", tab);
  if (tab === "srs" && srsFilter) q.set("srs_filter", srsFilter);
  return `${base}?${q.toString()}`;
}

function statusPillTone(status: string | undefined): "is-accent" | "is-pass" | "is-warn" | "is-neutral" {
  if (status === "MASTERED") return "is-pass";
  if (status === "IN_PROGRESS") return "is-accent";
  if (status === "NEEDS_REVIEW") return "is-warn";
  return "is-neutral";
}

export function MaterialsCurriculumPanel() {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const { demoReadonly } = useWorkspaceSession();
  const caps = usePackCapabilities();
  const isConsulting = caps.isConsulting;

  const [listData, setListData] = useState<CurriculumListResponse | null>(null);
  const [progress, setProgress] = useState<CurriculumProgressResponse | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<CurriculumStatusFilter>("all");
  const [importOpen, setImportOpen] = useState(false);
  const [authorState, setAuthorState] = useState<{
    open: boolean;
    mode: "create" | "update";
    lesson: CurriculumLessonSummary | null;
  }>({ open: false, mode: "create", lesson: null });

  const reload = useCallback(async () => {
    setStatus((prev) => (prev === "ready" ? "ready" : "loading"));
    try {
      const [lessonsRes, progRes] = await Promise.all([
        curriculumApi.listLessons(),
        typeof curriculumApi.getProgress === "function"
          ? curriculumApi.getProgress().catch(() => null)
          : Promise.resolve(null),
      ]);
      setListData(lessonsRes);
      setProgress(progRes);
      setStatus("ready");
    } catch {
      setStatus("error");
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const lessons = useMemo(() => listData?.items ?? [], [listData]);
  const summary = progress?.summary;
  const totalLessons = summary?.total_lessons ?? lessons.length;
  const masteredLessons =
    summary?.mastered_lessons ?? lessons.filter((l) => l.mastery_status === "MASTERED").length;
  const dueCards = summary?.due_cards ?? listData?.total_due_cards ?? 0;
  const weakCards = summary?.weak_cards_count ?? 0;
  const nextLesson = useMemo(
    () =>
      lessons.find((l) => l.mastery_status === "IN_PROGRESS") ??
      lessons.find((l) => l.mastery_status !== "MASTERED") ??
      lessons[0] ??
      null,
    [lessons],
  );
  const progressPct = totalLessons > 0 ? Math.min(100, Math.round((masteredLessons / totalLessons) * 100)) : 0;

  const counts = useMemo(
    () => ({
      all: lessons.length,
      in_progress: lessons.filter((l) => l.mastery_status === "IN_PROGRESS" || l.mastery_status === "NEEDS_REVIEW").length,
      due: lessons.filter((l) => (l.due_cards_count ?? 0) > 0).length,
      mastered: lessons.filter((l) => l.mastery_status === "MASTERED").length,
    }),
    [lessons],
  );

  const filteredLessons = useMemo(() => {
    const q = query.trim().toLocaleLowerCase();
    return lessons.filter((lesson) => {
      if (filter === "in_progress" && lesson.mastery_status !== "IN_PROGRESS" && lesson.mastery_status !== "NEEDS_REVIEW") {
        return false;
      }
      if (filter === "due" && (lesson.due_cards_count ?? 0) <= 0) return false;
      if (filter === "mastered" && lesson.mastery_status !== "MASTERED") return false;
      if (!q) return true;
      const hay = `${lesson.order_no ?? ""} ${lesson.title}`.toLocaleLowerCase();
      return hay.includes(q);
    });
  }, [filter, lessons, query]);

  return (
    <section className="cp-curr-panel" data-testid="materials-curriculum-panel">
      {demoReadonly ? (
        <div className="cp-curr-demo-banner" data-testid="curriculum-demo-banner" role="status">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
            <Lock size={14} aria-hidden="true" />
            {isConsulting
              ? text(
                  "只读体验模式 · 登录后解锁 AI 商业精讲生成（行业指标卡 / 财务估值 / 框架精讲）",
                  "Read-only demo mode · Sign in to unlock AI business lesson authoring (metric cards, valuation & frameworks)",
                )
              : text(
                  "只读体验模式 · 登录后解锁 AI 精讲生成与本机代码增量更新",
                  "Read-only demo mode · Sign in to unlock AI lesson authoring & local source updates",
                )}
          </span>
        </div>
      ) : null}

      {/* Compact Summary & SRS Action Bar */}
      <div className="cp-curr-summary-bar" data-testid="curriculum-summary-bar">
        <div className="cp-curr-summary-left">
          <div className="cp-curr-summary-headline">
            <strong className="cp-curr-mastered-count">
              {english
                ? `${masteredLessons} / ${totalLessons} Mastered`
                : `已掌握 ${masteredLessons} / ${totalLessons} 讲`}
            </strong>
            {nextLesson ? (
              <span className="cp-curr-next-label">
                {nextLesson.order_no != null
                  ? text(`· 当前进度：第 ${nextLesson.order_no} 讲`, `· Up next: Lesson ${nextLesson.order_no}`)
                  : text(`· 当前进度：${cleanCurriculumLessonTitle(nextLesson.title)}`, `· Up next: ${cleanCurriculumLessonTitle(nextLesson.title)}`)}
              </span>
            ) : null}
          </div>
          <div className="cp-curr-progress-track" aria-hidden="true">
            <span style={{ width: `${Math.max(totalLessons > 0 ? 4 : 0, progressPct)}%` }} />
          </div>
        </div>

        <div className="cp-curr-summary-actions">
          {nextLesson && dueCards > 0 ? (
            <Link
              to={lessonStudyHref(nextLesson, "srs", "due")}
              className="cp-curr-pill-btn is-due"
              data-testid="curriculum-due-srs-btn"
            >
              {text(`今日到期抽查 · ${dueCards} 张 →`, `Due SRS · ${dueCards} →`)}
            </Link>
          ) : null}
          {nextLesson && weakCards > 0 ? (
            <Link
              to={lessonStudyHref(nextLesson, "srs", "weak")}
              className="cp-curr-pill-btn is-weak"
              data-testid="curriculum-weak-srs-btn"
            >
              {text(`薄弱项 · ${weakCards}`, `Weak · ${weakCards}`)}
            </Link>
          ) : null}
          <button
            type="button"
            className="cp-curr-import-btn is-secondary"
            data-testid="open-curriculum-import-btn"
            disabled={demoReadonly}
            onClick={() => setImportOpen(true)}
          >
            {text("导入讲义", "Import Lesson")}
          </button>
          <button
            type="button"
            className="cp-curr-author-btn"
            data-testid="open-curriculum-author-btn"
            disabled={demoReadonly}
            onClick={() => setAuthorState({ open: true, mode: "create", lesson: null })}
          >
            <Sparkles size={13} aria-hidden="true" />
            {text("AI 生成精讲", "AI Generate")}
          </button>
        </div>
      </div>

      {/* Search + Status Filter Toolbar */}
      <div className="cp-curr-toolbar">
        <label className="cp-curr-search-wrap">
          <SearchIcon size={14} aria-hidden="true" />
          <input
            type="search"
            className="cp-curr-search-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={text("搜索讲次标题或关键词…", "Search lessons by title or number…")}
            aria-label={text("搜索系统精讲", "Search curriculum lessons")}
          />
        </label>

        <div className="cp-curr-filters" role="tablist" aria-label={text("讲次状态筛选", "Lesson status filter")}>
          {(
            [
              { id: "all", zh: `全部 (${counts.all})`, en: `All (${counts.all})` },
              { id: "in_progress", zh: `学习中 (${counts.in_progress})`, en: `Active (${counts.in_progress})` },
              { id: "due", zh: `待抽查 (${counts.due})`, en: `Due (${counts.due})` },
              { id: "mastered", zh: `已通关 (${counts.mastered})`, en: `Mastered (${counts.mastered})` },
            ] as const
          ).map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={filter === item.id}
              className={`cp-curr-filter-pill${filter === item.id ? " is-active" : ""}`}
              data-testid={`curriculum-filter-${item.id}`}
              onClick={() => setFilter(item.id)}
            >
              {text(item.zh, item.en)}
            </button>
          ))}
        </div>
      </div>

      {/* Swiss Editorial Hairline Lesson List */}
      {status === "loading" ? (
        <SkeletonRows rows={4} label={text("正在加载系统精讲目录…", "Loading curriculum lessons…")} />
      ) : status === "error" ? (
        <div className="cp-curr-empty" role="alert">
          <span>{text("精讲目录加载失败，请稍后重试。", "Failed to load curriculum lessons.")}</span>
          <button type="button" className="cp-curr-row-cta" onClick={() => void reload()}>
            {text("重试", "Retry")}
          </button>
        </div>
      ) : lessons.length === 0 ? (
        <div className="cp-curr-empty" data-testid="curriculum-empty-state">
          <BookOpen size={22} aria-hidden="true" />
          <strong>
            {isConsulting
              ? text("还没有生成商业精讲讲义", "No business lessons authored yet")
              : text("还没有导入系统精讲课程", "No curriculum lessons imported yet")}
          </strong>
          <p>
            {isConsulting
              ? text(
                  "可一键生成交互式行业指标卡、财务三表与估值排雷、或 MECE/北极星框架精讲，也可以在对话中用 /case-tutor 边学边沉淀。",
                  "Generate interactive industry metric cards, financial valuation guides, or MECE/North Star framework lessons, or study directly via /case-tutor in chat.",
                )
              : text(
                  "导入结构化精讲 JSON 后，即可在此管理学习进度、刷到期抽查卡，或在伴学对话中用 /study 与自然语言随时唤出右侧精读分屏。",
                  "Import structured curriculum JSON to track mastery, drill due SRS cards, or summon the split reader directly in chat via /study.",
                )}
          </p>
          <div style={{ display: "inline-flex", gap: 8, flexWrap: "wrap", justifyContent: "center" }}>
            <button
              type="button"
              className="cp-curr-author-btn"
              disabled={demoReadonly}
              onClick={() => setAuthorState({ open: true, mode: "create", lesson: null })}
            >
              <Sparkles size={13} aria-hidden="true" />
              {text("AI 生成第一份精讲", "AI Generate First Lesson")}
            </button>
            <button
              type="button"
              className="cp-curr-import-btn is-secondary"
              disabled={demoReadonly}
              onClick={() => setImportOpen(true)}
            >
              {text("导入 HTML / JSON", "Import HTML / JSON")}
            </button>
          </div>
        </div>
      ) : filteredLessons.length === 0 ? (
        <div className="cp-curr-empty">
          {text("没有匹配的讲次，试试调整筛选或搜索关键词。", "No matching lessons for the current filter.")}
        </div>
      ) : (
        <ul className="cp-curr-list" data-testid="curriculum-lesson-list">
          {filteredLessons.map((lesson, idx) => {
            const isResume = nextLesson?.id === lesson.id;
            const cleanTitle = cleanCurriculumLessonTitle(lesson.title) || lesson.title;
            const orderCode = formatCurriculumOrderCode(lesson.order_no, idx);
            const metaParts = [
              lesson.due_cards_count > 0
                ? text(`${lesson.due_cards_count} 张卡到期`, `${lesson.due_cards_count} due`)
                : lesson.total_cards_count > 0
                  ? text(`${lesson.total_cards_count} 张卡`, `${lesson.total_cards_count} cards`)
                  : null,
              lesson.has_personal_notes ? text("含个人批注", "With notes") : null,
            ].filter(Boolean);

            return (
              <li key={lesson.id} className="cp-curr-row" data-testid={`curriculum-row-${lesson.id}`}>
                <span className={`cp-curr-index cp-tabular${isResume ? " is-active" : ""}`}>
                  {orderCode}
                </span>
                <div className="cp-curr-row-main">
                  <Link
                    to={lessonStudyHref(lesson, "read")}
                    className="cp-curr-row-title"
                  >
                    {cleanTitle}
                  </Link>
                  <div className="cp-curr-row-meta">
                    <span className={`cp-curr-status-pill ${statusPillTone(lesson.mastery_status)}`}>
                      {masteryStatusLabel(lesson.mastery_status, english)}
                    </span>
                    {lesson.content_format === "html_explorable" ? (
                      <span className="cp-curr-format-badge" data-testid={`curriculum-format-badge-${lesson.id}`}>
                        {text("交互 HTML", "Explorable")}
                      </span>
                    ) : null}
                    {metaParts.length > 0 ? (
                      <span className="cp-curr-meta-text">{metaParts.join(" · ")}</span>
                    ) : null}
                  </div>
                </div>
                <div className="cp-curr-row-actions">
                  <button
                    type="button"
                    className="cp-curr-row-update-btn"
                    data-testid={`update-curriculum-lesson-${lesson.id}`}
                    disabled={demoReadonly}
                    aria-label={text(`增量更新：${cleanTitle}`, `Update lesson: ${cleanTitle}`)}
                    title={
                      demoReadonly
                        ? text("只读体验模式，登录后可更新", "Read-only demo mode")
                        : lesson.content_format === "html_explorable"
                          ? text("AI 增量更新本讲可交互 HTML 讲义", "AI update this explorable HTML lesson")
                          : isConsulting
                            ? text("按最新商业资料与个人画像增量更新本讲", "Incrementally update this business lesson")
                            : text("按最新源码与个人画像增量更新本讲", "Incrementally update this lesson")
                    }
                    onClick={() => setAuthorState({ open: true, mode: "update", lesson })}
                  >
                    <RefreshCw size={12} aria-hidden="true" />
                    <span>{text("更新", "Update")}</span>
                  </button>
                  <Link
                    to={lessonStudyHref(lesson, "read")}
                    className={`cp-curr-row-cta${isResume ? " is-primary" : ""}`}
                    data-testid={`open-curriculum-study-${lesson.id}`}
                  >
                    {isResume
                      ? text("继续精读 →", "Resume →")
                      : text("进入精读 →", "Study →")}
                  </Link>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <CurriculumImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={() => {
          void reload();
          window.dispatchEvent(new Event("interview-context-changed"));
        }}
      />

      <CurriculumAuthorModal
        open={authorState.open}
        initialMode={authorState.mode}
        initialLesson={authorState.lesson}
        lessons={lessons}
        onClose={() => setAuthorState((prev) => ({ ...prev, open: false }))}
        onCompleted={() => {
          void reload();
          window.dispatchEvent(new Event("interview-context-changed"));
        }}
      />
    </section>
  );
}
