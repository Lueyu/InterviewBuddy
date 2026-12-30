import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError, normalizeError, type QuestionDetail } from "../../api/client";
import { canonicalFormat, formatLabel, questionCaption, useCopy } from "../exam/examState";
import { Icon } from "../kit/Icon";
import { UnifiedProse } from "../kit/UnifiedProse";
import { splitQuestionTaxonomy } from "../library/bankTaxonomy";
import { formatRubricMarkdown } from "../library/questionFormat";
import { Reference } from "../library/ui";
import "./studyPane.css";

export interface QuestionPeekMeta {
  short_code: string;
  title: string;
}

interface QuestionPeekPaneProps {
  shortCode: string;
  sessionId?: number;
  english?: boolean;
  onClose: () => void;
  onAnswerInChat: (title: string, id?: number) => void;
  onOpenLesson: (noteId: number) => void;
  onRetest?: (topic: string) => void;
  onLoadedMeta?: (meta: QuestionPeekMeta | null) => void;
}

export function QuestionPeekPane({
  shortCode,
  sessionId,
  english = false,
  onClose,
  onAnswerInChat,
  onOpenLesson,
  onRetest,
  onLoadedMeta,
}: QuestionPeekPaneProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const examCopy = useCopy();
  const [detail, setDetail] = useState<QuestionDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);

  const onLoadedMetaRef = useRef(onLoadedMeta);
  onLoadedMetaRef.current = onLoadedMeta;

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setNotFound(false);
    setErrorMsg(null);
    setDetail(null);
    onLoadedMetaRef.current?.(null);

    api
      .get<QuestionDetail>(`/bank/${encodeURIComponent(shortCode)}`)
      .then((res) => {
        if (cancelled) return;
        setDetail(res);
        onLoadedMetaRef.current?.({ short_code: res.short_code, title: res.title });
      })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 404) {
          setNotFound(true);
        } else {
          setErrorMsg(normalizeError(err).message);
        }
        onLoadedMetaRef.current?.(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [shortCode, reloadTick]);

  const fromParam =
    typeof sessionId === "number" && sessionId > 0
      ? `/chat/${sessionId}`
      : "/chat";
  const fullLibraryHref = `/library/questions?code=${encodeURIComponent(shortCode)}&from=${encodeURIComponent(fromParam)}`;
  const searchFallbackHref = `/library/questions?q=${encodeURIComponent(shortCode)}&from=${encodeURIComponent(fromParam)}`;

  const tax = detail ? splitQuestionTaxonomy(detail.topic, detail.tags) : null;
  const rubricMarkdown = detail ? formatRubricMarkdown(detail.rubric) : "";
  const formatText = detail?.qtype
    ? formatLabel(canonicalFormat(detail.qtype), examCopy)
    : "";
  const retestTopic = detail
    ? detail.source_type === "GENERATED" && detail.skill
      ? detail.skill
      : detail.topic
    : "";

  return (
    <aside
      className="cp-study-pane cp-qpeek-pane"
      data-testid="question-peek-pane"
      aria-label={copy("原题侧边预览", "Question Preview Pane")}
    >
      <header className="cp-study-pane-head cp-qpeek-head">
        <div className="cp-qpeek-head-left">
          <span className="cp-qpeek-code" data-testid="question-peek-code">
            {detail?.short_code || shortCode}
          </span>
          {detail ? (
            <span className="cp-qpeek-meta">
              L{detail.difficulty}
              {formatText ? ` · ${formatText}` : ""}
            </span>
          ) : null}
        </div>
        <div className="cp-study-head-tools">
          <Link
            to={fullLibraryHref}
            className="cp-qpeek-open-full"
            data-testid="question-peek-open-library"
          >
            {copy("在资料库打开 ↗", "Open in Library ↗")}
          </Link>
          <button
            type="button"
            className="cp-study-close-btn"
            data-testid="question-peek-close-btn"
            aria-label={copy("关闭原题预览", "Close question preview")}
            onClick={onClose}
          >
            <Icon name="close" size={15} />
          </button>
        </div>
      </header>

      <div className="cp-qpeek-body">
        {loading ? (
          <div
            className="cp-qpeek-skeleton"
            data-testid="question-peek-skeleton"
            aria-busy="true"
            aria-label={copy("正在加载题目详情", "Loading question details")}
          >
            <div className="cp-qpeek-skel-row">
              <span className="cp-qpeek-skel-pill" />
              <span className="cp-qpeek-skel-pill is-wide" />
            </div>
            <div className="cp-qpeek-skel-line is-title" />
            <div className="cp-qpeek-skel-line is-title-short" />
            <div className="cp-qpeek-skel-card" />
            <div className="cp-qpeek-skel-line" />
            <div className="cp-qpeek-skel-line is-mid" />
          </div>
        ) : notFound ? (
          <div
            className="cp-qpeek-fallback"
            data-testid="question-peek-not-found"
            role="status"
          >
            <div className="cp-qpeek-fallback-copy">
              <strong>
                {copy(
                  `未找到编号 ${shortCode} 对应的题目`,
                  `Question ${shortCode} was not found`,
                )}
              </strong>
              <p>
                {copy(
                  "可能已被合并、归档或无访问权限，可按关键词搜索题库。",
                  "It may have been merged, archived, or restricted. Try searching the question bank.",
                )}
              </p>
            </div>
            <Link to={searchFallbackHref} className="cp-qpeek-fallback-btn">
              {copy("搜关键词", "Search bank")}
            </Link>
          </div>
        ) : errorMsg ? (
          <div className="cp-qpeek-fallback" role="alert">
            <div className="cp-qpeek-fallback-copy">
              <strong>{copy("题目加载失败", "Failed to load question")}</strong>
              <p>{errorMsg}</p>
            </div>
            <button
              type="button"
              className="cp-qpeek-fallback-btn"
              onClick={() => setReloadTick((v) => v + 1)}
            >
              {copy("重试加载", "Retry")}
            </button>
          </div>
        ) : detail ? (
          <>
            {tax && (tax.pillars.length > 0 || tax.subTags.length > 0) ? (
              <div className="cp-q-meta-row" aria-label={copy("题目标签", "Question tags")}>
                {tax.pillars.map((pillar) => (
                  <span key={pillar.key} className="cp-q-pillar-tag" data-tone={pillar.tone}>
                    <span className="cp-tone-swatch" aria-hidden="true" />
                    {pillar.shortLabel}
                  </span>
                ))}
                {tax.subTags.map((sub) => (
                  <span key={sub} className="cp-q-sub-tag">
                    {sub}
                  </span>
                ))}
              </div>
            ) : null}

            <h2 className="cp-qpeek-title" data-testid="question-peek-title">
              {questionCaption(detail.title)}
            </h2>

            {detail.related_lesson ? (
              <button
                type="button"
                className="cp-qpeek-lesson-bridge"
                data-testid="question-peek-lesson-btn"
                onClick={() => onOpenLesson(detail.related_lesson!.note_id)}
              >
                <span className="cp-qpeek-lesson-copy">
                  <span className="cp-qpeek-lesson-kicker">
                    {copy("配套可交互讲义", "Interactive Lesson")} ·{" "}
                    {detail.related_lesson.lesson_code}
                  </span>
                  <strong>{detail.related_lesson.title}</strong>
                </span>
                <span className="cp-qpeek-lesson-cta">
                  {copy("在此切换讲义 →", "Switch here →")}
                </span>
              </button>
            ) : null}

            {detail.options?.length ? (
              <section className="cp-qpeek-section">
                <h3>{copy("题目选项", "Options")}</h3>
                <ol className="cp-qpeek-options">
                  {detail.options.map((opt, idx) => (
                    <li key={idx}>{opt}</li>
                  ))}
                </ol>
              </section>
            ) : null}

            <section className="cp-qpeek-section">
              <h3>{copy("参考讲解", "Reference Explanation")}</h3>
              {detail.answer_html ? (
                <Reference html={detail.answer_html} />
              ) : (
                <p className="cp-qpeek-muted">
                  {copy("暂无参考讲解。", "No reference explanation yet.")}
                </p>
              )}
            </section>

            {rubricMarkdown ? (
              <section className="cp-qpeek-section">
                <h3>{copy("评分要点", "Rubric Criteria")}</h3>
                <UnifiedProse text={rubricMarkdown} allowLinks={false} />
              </section>
            ) : null}

            {detail.answer_html || detail.rubric ? (
              <p className="cp-qpeek-exposure" role="note">
                {copy(
                  "提示：已查看参考讲解，该题族仅作巩固复习，不计入独立盲测。",
                  "Note: Reference viewed; this question family is excluded from unassisted verification.",
                )}
              </p>
            ) : null}
          </>
        ) : null}
      </div>

      {detail ? (
        <footer className="cp-qpeek-footer">
          <button
            type="button"
            className="cp-qpeek-btn is-primary"
            data-testid="question-peek-answer-btn"
            onClick={() => onAnswerInChat(detail.title, detail.id)}
          >
            {copy("在聊天里作答", "Answer in Chat")}
          </button>
          {onRetest && retestTopic ? (
            <button
              type="button"
              className="cp-qpeek-btn"
              data-testid="question-peek-retest-btn"
              onClick={() => onRetest(retestTopic)}
            >
              {copy("专项复测", "Practice Topic")}
            </button>
          ) : null}
        </footer>
      ) : null}
    </aside>
  );
}

export default QuestionPeekPane;
