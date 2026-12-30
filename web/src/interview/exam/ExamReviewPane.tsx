import { createRequestId } from "../../lib/requestId";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useLocale } from "../../i18n";
import { VoiceBattleReportView } from "../voice/VoiceBattleReportView";
import { api, normalizeError } from "../../api/client";
import { invalidateExamState } from "../../query/client";
import ShadowJudgePanel from "../../components/ShadowJudgePanel";
import { canOpenWorkspaceDiagnostics, useWorkspaceSession } from "../../components/WorkspaceLogin";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { SkeletonArticle } from "../kit/MotionFeedback";
import { TactileButton } from "../kit/TactileControls";
import { triggerTactile } from "../kit/tactileFeedback";
import { ReviewQuestionInlineBody } from "./ReviewQuestionInlineBody";
import { ReviewScoreRibbon } from "./ReviewScoreRibbon";
import { reviewEvidence } from "./reviewEvidence";
import {
  buildChoiceSummaryLine,
  displaySkillLabel,
  hasChoiceOptions,
  pendingScoreMessage,
  reviewQuestion,
  statusLabel,
  verdictTier,
  type ReviewQuestion,
} from "./reviewScoring";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { useIsMobile } from "../mobile/useMobileViewport";
import "./exam.css";
import {
  canonicalFormat,
  questionCaption,
  errorMessage,
  examHref,
  formatLabel, normalizeExamError,
  pendingStatuses,
  reportStatuses,
  useCopy,
  type Report,
} from "./examState";

type VerdictFilter = "ALL" | "WRONG" | "PARTIAL" | "CORRECT" | "UNKNOWN";

export interface ExamReviewAskPayload {
  examId: number;
  examTitle: string;
  orderNo: number | null;
  questionTitle?: string | null;
  verdict?: string | null;
  rubricCriterion?: string | null;
  prompt: string;
}

export interface ExamReviewPaneProps {
  examId: number;
  initialReport?: Report | null;
  activeOrderNo?: number | null;
  revealActive?: boolean;
  compact?: boolean;
  originSessionId?: number | null;
  onAskQuestion?: (payload: ExamReviewAskPayload) => void;
  onQuoteQuestion?: (payload: ExamReviewAskPayload) => void;
  onReportLoaded?: (report: Report) => void;
  onClose?: () => void;
}

export function ExamReviewPane(props: ExamReviewPaneProps) {
  return <ReviewPane key={props.examId} {...props} />;
}

function ReviewPane({
  examId,
  initialReport: initial,
  activeOrderNo = null,
  revealActive = false,
  compact = false,
  originSessionId,
  onAskQuestion,
  onQuoteQuestion,
  onReportLoaded,
  onClose,
}: ExamReviewPaneProps) {
  const initialReport = initial?.id === examId ? initial : null;
  const copy = useCopy();
  const english = useLocale() === "en";
  const isMobile = useIsMobile();
  const navigate = useNavigate();
  const showShadowJudge = canOpenWorkspaceDiagnostics(useWorkspaceSession());
  const [report, setReport] = useState<Report | null>(initialReport);
  const [error, setError] = useState<ErrorLike>(null);
  const [revision, setRevision] = useState(0);
  const [expandedOrder, setExpandedOrder] = useState<number | null>(activeOrderNo ?? null);
  const [mobileDetailOrder, setMobileDetailOrder] = useState<number | null>(null);
  const [filter, setFilter] = useState<VerdictFilter>("ALL");
  const [skillFilter, setSkillFilter] = useState<string | null>(null);
  const [rescoring, setRescoring] = useState(false);
  const [retestingKey, setRetestingKey] = useState<string | null>(null);
  const [retestError, setRetestError] = useState<ErrorLike>(null);
  const retestNotice = useRef<HTMLDivElement>(null);
  const retestRequests = useRef(new Map<string, string>());
  useEffect(() => {
    if (retestError) retestNotice.current?.scrollIntoView?.({ block: "center" });
  }, [retestError]);
  useEffect(() => setRetestError(null), [examId]);
  const actionRef = useRef(false);
  const onReportLoadedRef = useRef(onReportLoaded);
  onReportLoadedRef.current = onReportLoaded;

  useEffect(() => {
    if (initialReport) {
      setReport(initialReport);
      onReportLoadedRef.current?.(initialReport);
    }
  }, [initialReport]);

  useEffect(() => {
    if (activeOrderNo != null) {
      setExpandedOrder(activeOrderNo);
    }
  }, [activeOrderNo]);

  const focusedCard = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (!isMobile || !revealActive || !activeOrderNo || !report?.id) return;
    if (!focusedCard.current) {
      setFilter("ALL");
      setSkillFilter(null);
    }
    const frame = requestAnimationFrame(() => focusedCard.current?.scrollIntoView({ block: "start" }));
    return () => cancelAnimationFrame(frame);
  }, [isMobile, revealActive, activeOrderNo, report?.id]);

  useEffect(() => {
    if (initialReport && revision === 0) return;
    let ignore = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try {
        const result = await api.get<Report>(`/exams/${examId}/report`);
        if (ignore) return;
        if (result.id !== examId || !Array.isArray(result.questions)) {
          throw new Error(
            copy(
              "此答卷没有可显示的考试报告。",
              "This attempt has no report available.",
            ),
          );
        }
        setReport(result);
        setError(null);
        onReportLoadedRef.current?.(result);
        if (result.kind !== "voice_mock" && pendingStatuses.has(result.status)) {
          timer = setTimeout(load, 1800);
        }
      } catch (failure) {
        if (!ignore) setError(normalizeExamError(failure, english));
      }
    };
    void load();
    return () => {
      ignore = true;
      clearTimeout(timer);
    };
  }, [copy, english, examId, initialReport, revision]);

  const status = report?.status ?? "";
  const loading = !report && !error;
  const origin = report?.origin_session_id ?? originSessionId ?? undefined;
  const practice = (report?.kind ?? "") === "practice";

  const voice = report?.kind === "voice_mock";
  const voiceReport = voice ? report.summary?.voice_battle_report : undefined;
  const rows = useMemo(() => (voice ? [] : report?.questions.map((q) => reviewQuestion(report, q)) ?? []), [report, voice]);
  const complete = !voice && status === "COMPLETED";
  const showResults = complete && rows.length > 0 && rows.every((q) => q.graded);
  const counts = useMemo(() => {
    const list = rows;
    let pass = 0;
    let partial = 0;
    let wrong = 0;
    let unknown = 0;
    for (const q of list) {
      const tier = verdictTier(q.verdict);
      if (tier === "PASS") pass += 1;
      else if (tier === "PARTIAL") partial += 1;
      else if (tier === "WRONG") wrong += 1;
      else unknown += 1;
    }
    return { total: list.length, pass, partial, wrong, unknown };
  }, [rows]);

  const sortedFilteredQuestions = useMemo(() => {
    const list = [...rows];
    const rank = (q: ReviewQuestion) => {
      const tier = verdictTier(q.verdict);
      if (tier === "WRONG") return 0;
      if (tier === "PARTIAL") return 1;
      if (tier === "UNKNOWN") return 2;
      return 3;
    };
    if (!complete) return list;
    list.sort((a, b) => rank(a) - rank(b) || a.item.order_no - b.item.order_no);
    return list.filter((q) => {
      if (skillFilter) {
        const matchesSkill =
          q.item.skill_key === skillFilter ||
          q.item.skill === skillFilter;
        if (!matchesSkill) return false;
      }
      if (filter === "ALL") return true;
      const tier = verdictTier(q.verdict);
      if (filter === "WRONG") return tier === "WRONG";
      if (filter === "PARTIAL") return tier === "PARTIAL";
      if (filter === "UNKNOWN") return tier === "UNKNOWN";
      return tier === "PASS";
    });
  }, [rows, complete, filter, skillFilter]);

  const elapsed =
    (Date.parse(report?.submitted_at ?? "") - Date.parse(report?.started_at ?? "")) / 1000;
  const gapCount = counts.wrong + counts.partial;
  const isAiLivePaper = useMemo(
    () => rows.some((r) => Boolean(r.item.provenance?.ai_live ?? r.item.ai_live)),
    [rows],
  );

  const rescore = async () => {
    if (actionRef.current) return;
    actionRef.current = true;
    setRescoring(true);
    setError(null);
    try {
      await api.post(`/exams/${examId}/rescore`);
      invalidateExamState();
      setRevision((v) => v + 1);
    } catch (failure) {
      setError(normalizeError(failure, errorMessage(failure)));
    } finally {
      actionRef.current = false;
      setRescoring(false);
    }
  };

  function dispatchAsk(payload: ExamReviewAskPayload) {
    if (onAskQuestion) {
      onAskQuestion(payload);
      return;
    }
    const qs = new URLSearchParams();
    qs.set("report", String(payload.examId));
    if (payload.orderNo != null) qs.set("focus", String(payload.orderNo));
    if (payload.rubricCriterion) qs.set("rubric", payload.rubricCriterion);
    qs.set("prompt", payload.prompt);
    navigate(`/chat${origin ? `/${origin}` : ""}?${qs.toString()}`);
  }

  async function startMicroRetest(skillKey?: string | null) {
    if (retestingKey || !skillKey) return;
    setRetestingKey(skillKey);
    setRetestError(null);
    const scope = `${examId}:${skillKey}`;
    try {
      const requestKey = retestRequests.current.get(scope) ?? createRequestId();
      retestRequests.current.set(scope, requestKey);
      const created = await api.post<{ id: number }>("/exams", {
        kind: "focused",
        question_count: 2,
        duration_minutes: 10,
        skill_key: skillKey,
        idempotency_key: requestKey,
      });
      if (!created?.id) throw new Error(copy("未收到试卷信息，请重试。", "No paper returned. Please retry."));
      retestRequests.current.delete(scope);
      invalidateExamState();
      navigate(examHref(created.id, false, origin));
    } catch (failure) {
      const problem = normalizeError(failure, errorMessage(failure));
      if (problem.status && problem.status >= 400 && problem.status < 500) {
        retestRequests.current.delete(scope);
      }
      setRetestError(problem);
    } finally {
      setRetestingKey(null);
    }
  }

  const prioritySkillKey =
    report?.overall?.priority?.skill_key ??
    report?.skill_breakdown?.find((s) => s.skill_key && (s.ratio ?? 1) < 0.8)?.skill_key ??
    null;

  const compactHeaderMeta = voice
    ? copy("口述练习", "Voice practice")
    : rows.length > 0
      ? [
          copy(`共 ${rows.length} 题`, `${rows.length} Q`),
          isAiLivePaper ? copy("AI 实时出卷", "AI Live") : null,
          practice ? copy("练习回顾", "Practice") : copy("伴学复盘侧栏", "Review pane"),
        ]
          .filter(Boolean)
          .join(" · ")
      : "—";

  return (
    <section
      className={`cp-review-pane${compact ? " is-compact" : ""}`}
      data-testid={`exam-review-pane-${examId}`}
      aria-label={copy("考试交互式诊断报告", "Interactive exam report")}
    >
      {compact && (
        <header className="cp-review-pane-head">
          <div className="cp-review-pane-title">
            <div className="cp-review-pane-title-copy">
              <h2 title={report?.title || undefined}>{report?.title || copy("考试报告", "Exam report")}</h2>
              <small className="cp-tabular">{compactHeaderMeta}</small>
            </div>
          </div>
          <div className="cp-review-pane-head-actions">
            {showResults && prioritySkillKey && (
              <button
                type="button"
                className="cp-btn cp-btn--secondary cp-btn--sm cp-review-head-retest-btn"
                disabled={Boolean(retestingKey)}
                onClick={() => void startMicroRetest(prioritySkillKey)}
              >
                <Icon name="sparkles" size={13} />
                <span>
                  {retestingKey
                    ? copy("生成微复测…", "Starting…")
                    : copy("2 题定向微复测", "2Q Micro-Retest")}
                </span>
              </button>
            )}
            <Link
              className="cp-btn cp-btn--ghost cp-btn--sm"
              to={examHref(examId, true, origin)}
              title={copy("全屏打开考试报告", "Open full report page")}
            >
              {copy("全屏 ↗", "Full ↗")}
            </Link>
            {onClose && (
              <button
                type="button"
                className="cp-btn cp-btn--ghost cp-btn--sm"
                data-testid="close-exam-split-pane"
                onClick={onClose}
                aria-label={copy("收起考试报告分栏", "Close exam report pane")}
              >
                <Icon name="close" size={14} />
              </button>
            )}
          </div>
        </header>
      )}

      <div className="cp-review-pane-body">
        {loading && (
          <section className="ia-exam-card">
            <SkeletonArticle label={copy("正在读取考试报告与逐题评分…", "Loading exam report & grading…")} />
          </section>
        )}

        {error && (
          <section className="ia-exam-card">
            <ErrorNotice error={error} onRetry={() => setRevision((v) => v + 1)} />
          </section>
        )}

        {retestError && (
          <div ref={retestNotice}>
            <ErrorNotice error={retestError} />
          </div>
        )}

        {voice && (
          voiceReport?.exam_id === examId ? (
            <VoiceBattleReportView
              report={voiceReport}
              english={english}
              onCoachPrompt={(prompt) => dispatchAsk({ examId, examTitle: report.title, orderNo: null, prompt })}
            />
          ) : (
            <p role="status">{copy("请打开全屏报告查看本场口述记录。", "Open the full report to see your practice record.")}</p>
          )
        )}

        {report && !voice && pendingStatuses.has(status) && (
          <section className="ia-exam-card" role="status">
            <h3>{copy("已交卷，原答已保留", "Submitted. Your answers are saved.")}</h3>
            <p>{pendingScoreMessage(report, copy)}</p>
            {report.scoring_task && (
              <progress
                value={counts.total - counts.unknown}
                max={report.scoring_task.total_count || 1}
                aria-label={copy("评分进度", "Scoring progress")}
              />
            )}
          </section>
        )}

        {report && !voice && (status === "SCORING_FAILED" || status === "NEEDS_REVIEW") && (
          <section className="ia-exam-card">
            <p role="status">
              {status === "NEEDS_REVIEW"
                ? copy("评分结果需要人工复核，原答已保留。", "Your results need review. Your answers are saved.")
                : report.scoring_task?.error?.code === "NOT_CONFIGURED"
                  ? copy("未配置评分模型，需要模型的题目评分失败。原答已保留。", "Questions requiring a model could not be graded. Your answers are saved.")
                  : copy("评分失败，原答已保留。", "Scoring failed. Your answers are saved.")}
              {report.scoring_task?.error?.code !== "NOT_CONFIGURED" && report.scoring_task?.error?.message && ` ${report.scoring_task.error.message}`}
            </p>
            {report.scoring_task?.error?.code === "NOT_CONFIGURED" && (
              <p>
                <Link to="/settings?testLlm=1">{copy("前往设置配置模型 →", "Configure a model in Settings →")}</Link>
              </p>
            )}
            {report.scoring_task?.can_retry !== false && (
              <TactileButton
                variant="primary"
                size="sm"
                disabled={rescoring}
                onClick={() => void rescore()}
              >
                {rescoring ? copy("正在重试…", "Retrying…") : copy("重试评分", "Retry scoring")}
              </TactileButton>
            )}
          </section>
        )}

        {report && complete && (
          <>
            <ReviewScoreRibbon
              report={report}
              rows={rows}
              counts={counts}
              showResults={showResults}
              elapsed={elapsed}
              compact={compact}
              practice={practice}
              skillFilter={skillFilter}
              retestingKey={retestingKey}
              onSelectSkillFilter={setSkillFilter}
              onStartMicroRetest={(key) => void startMicroRetest(key)}
              copy={copy}
            />

            {showResults && report.overall?.priority?.advice && (
              <section className="cp-report-priority">
                <Icon name="target" size={16} />
                <div className="cp-report-priority-copy">
                  <strong>
                    {copy("优先补强域", "Priority domain")} · {report.overall.priority.skill_name}
                  </strong>
                  <p>
                    {report.overall.priority.advice.replace(`（${report.overall.priority.status}）`, "")}
                  </p>
                </div>
                {compact && gapCount > 0 && (
                  <button
                    type="button"
                    className="cp-btn cp-btn--primary cp-btn--sm"
                    onClick={() =>
                      dispatchAsk({
                        examId,
                        examTitle: report.title,
                        orderNo: null,
                        prompt: copy(
                          `请结合考试「${report.title}」的整体诊断结果（重点关注 ${gapCount} 道失分/部分覆盖题和优先补强域「${report.overall?.priority?.skill_name ?? ""}」），先给出全局失分归因，再带我逐题复盘。`,
                          `Review this exam ("${report.title}") focusing on my ${gapCount} gap/partial questions and priority domain "${report.overall?.priority?.skill_name ?? ""}".`,
                        ),
                      })
                    }
                  >
                    {copy("复盘整场考试", "Review whole exam")}
                  </button>
                )}
              </section>
            )}

            <div
              className="cp-report-filters"
              role="group"
              aria-label={copy("按结论筛选", "Filter by verdict")}
            >
              <span>{copy("筛选：", "Filter:")}</span>
              {(
                [
                  { id: "ALL" as const, label: copy(`全部 (${counts.total})`, `All (${counts.total})`), tone: "neutral" },
                  { id: "WRONG" as const, label: copy(`失分 (${counts.wrong})`, `Wrong (${counts.wrong})`), tone: "wrong" },
                  { id: "PARTIAL" as const, label: copy(`部分 (${counts.partial})`, `Partial (${counts.partial})`), tone: "partial" },
                  { id: "CORRECT" as const, label: copy(`达标 (${counts.pass})`, `Pass (${counts.pass})`), tone: "pass" },
                  ...(counts.unknown > 0
                    ? [{ id: "UNKNOWN" as const, label: copy(`未评分 (${counts.unknown})`, `Unknown (${counts.unknown})`), tone: "unknown" }]
                    : []),
                ]
              ).map((pill) => (
                <button
                  key={pill.id}
                  type="button"
                  aria-pressed={filter === pill.id}
                  className={`cp-filter-pill is-${pill.tone}${filter === pill.id ? " is-active" : ""}`}
                  onClick={() => {
                    triggerTactile("tick");
                    setFilter(pill.id);
                  }}
                >
                  {pill.label}
                </button>
              ))}
            </div>
          </>
        )}

        {report && !voice && reportStatuses.has(status) && (
          <ul className="cp-report-cards">
            {sortedFilteredQuestions.map((row) => {
              const { item, verdict, graded } = row;
              const tier = verdictTier(verdict);
              const fmt = canonicalFormat(item.answer_format ?? item.qtype);
              const showReference = graded && complete;
              const isExpanded = expandedOrder === item.order_no;
              const isFocused = activeOrderNo === item.order_no;
              const choiceSummary = buildChoiceSummaryLine(item, showReference, copy);
              const isChoice = hasChoiceOptions(item);
              const skillLabel = displaySkillLabel(item, copy);
              const footMeta = [
                skillLabel,
                item.provenance?.ai_live ? copy("AI 实时出卷", "AI Live") : null,
              ]
                .filter(Boolean)
                .join(" · ");

              const openOrToggle = () => {
                if (isMobile) {
                  setMobileDetailOrder(item.order_no);
                } else {
                  setExpandedOrder((cur) => (cur === item.order_no ? null : item.order_no));
                }
              };

              return (
                <li
                  key={item.order_no}
                  ref={isFocused ? focusedCard : undefined}
                  data-testid={`review-question-card-${item.order_no}`}
                  className={`cp-report-item is-${tier.toLowerCase()}${isExpanded ? " is-expanded" : ""}${isFocused ? " is-focused" : ""}`}
                >
                  <div
                    className="cp-report-item-head cp-report-item-toggle"
                    role="button"
                    tabIndex={0}
                    aria-expanded={isMobile ? mobileDetailOrder === item.order_no : isExpanded}
                    onClick={openOrToggle}
                    onKeyDown={(ev) => {
                      if (ev.key === "Enter" || ev.key === " ") {
                        ev.preventDefault();
                        openOrToggle();
                      }
                    }}
                  >
                    <div className="cp-report-item-meta">
                      <strong className="cp-tabular">
                        {copy(`第 ${item.order_no} 题`, `Q${item.order_no}`)}
                      </strong>
                      <span className="cp-report-format-chip">{formatLabel(fmt, copy)}</span>
                      {choiceSummary && (
                        <span className={`cp-choice-summary is-${tier.toLowerCase()} cp-tabular`}>
                          {choiceSummary}
                        </span>
                      )}
                      {isFocused && (
                        <span className="cp-review-focus-tag">
                          {copy("当前题目", "Selected")}
                        </span>
                      )}
                    </div>
                    <span className={`cp-verdict-pill is-${tier.toLowerCase()} cp-tabular`}>
                      {statusLabel(row, copy)}
                      {row.score && ` · ${row.score}`}
                    </span>
                    <h3 className="cp-report-item-stem">{questionCaption(item.title)}</h3>
                  </div>

                  <ReviewQuestionInlineBody
                    report={report}
                    row={row}
                    copy={copy}
                    fullAnswer={!isMobile && isExpanded}
                  />

                  <div className="cp-report-item-foot">
                    <span className="cp-report-item-skill">{footMeta}</span>
                    <div className="cp-report-item-actions">
                      {complete && graded && onQuoteQuestion && (
                        <button
                          type="button"
                          className="cp-btn cp-btn--secondary cp-btn--sm"
                          data-testid={`quote-question-btn-${item.order_no}`}
                          onClick={() =>
                            onQuoteQuestion({
                              examId,
                              examTitle: report.title,
                              orderNo: item.order_no,
                              questionTitle: questionCaption(item.title),
                              verdict,
                              prompt: "",
                            })
                          }
                        >
                          {copy("引用到输入框", "Quote to input")}
                        </button>
                      )}
                      {complete && graded && (
                        <button
                          type="button"
                          className={`cp-btn ${tier === "PASS" ? "cp-btn--secondary" : "cp-btn--primary"} cp-btn--sm`}
                          data-testid={`ask-question-btn-${item.order_no}`}
                          onClick={() =>
                            dispatchAsk({
                              examId,
                              examTitle: report.title,
                              orderNo: item.order_no,
                              questionTitle: questionCaption(item.title),
                              verdict,
                              prompt:
                                tier === "PASS"
                                  ? copy(
                                      `我在这份试卷第 ${item.order_no} 题「${questionCaption(item.title).slice(0, 60)}」已达标，请帮我做 L2 生产级深挖追问，检查有没有隐藏的边界或扩展考点。`,
                                      `I passed Q${item.order_no} ("${questionCaption(item.title).slice(0, 60)}") in this exam. Challenge me with a production-level L2 follow-up on edge cases and tradeoffs.`,
                                    )
                                  : copy(
                                      `请帮我精讲这份试卷第 ${item.order_no} 题「${questionCaption(item.title).slice(0, 60)}」：对照我的原答和评分细则，指出根因缺口并教我改进。`,
                                      `Teach me Q${item.order_no} ("${questionCaption(item.title).slice(0, 60)}") from this exam: compare my answer against the rubric, pinpoint gaps, and guide me to fix them.`,
                                    ),
                            })
                          }
                        >
                          {tier === "PASS"
                            ? copy("深入追问 ›", "Deep dive ›")
                            : copy("进入 AI 精讲 →", "Tutor with AI →")}
                        </button>
                      )}

                      {complete && graded && item.skill_key && tier !== "PASS" && (
                        <button
                          type="button"
                          className="cp-btn cp-btn--secondary cp-btn--sm"
                          disabled={Boolean(retestingKey)}
                          onClick={() => void startMicroRetest(item.skill_key)}
                        >
                          {copy("同域微复测", "Micro-retest")}
                        </button>
                      )}

                      <TactileButton
                        variant="ghost"
                        size="sm"
                        aria-expanded={isMobile ? mobileDetailOrder === item.order_no : isExpanded}
                        onClick={openOrToggle}
                      >
                        {isMobile
                          ? copy("完整解析 ›", "Full review ›")
                          : isExpanded
                            ? isChoice
                              ? copy("收起解析 ▴", "Hide explanation ▴")
                              : copy("收起依据 ▴", "Hide evidence ▴")
                            : isChoice
                              ? copy("展开解析 ▾", "View explanation ▾")
                              : copy("解析与评分细则 ▾", "Explanation & rubric ▾")}
                      </TactileButton>
                    </div>
                  </div>

                  {!isMobile && isExpanded && (
                    <div
                      className="cp-report-accordion-body"
                      data-testid={`review-question-accordion-${item.order_no}`}
                    >
                      {reviewEvidence(report, row, copy, dispatchAsk)}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}

        {showResults && !practice && showShadowJudge && (
          <ShadowJudgePanel examId={examId} />
        )}
      </div>

      {isMobile &&
        mobileDetailOrder != null &&
        report &&
        (() => {
          const row = rows.find((q) => q.item.order_no === mobileDetailOrder);
          if (!row) return null;
          const { item, verdict } = row;
          const tier = verdictTier(verdict);
          const fmt = canonicalFormat(item.answer_format ?? item.qtype);
          const showReference = row.graded && complete;
          const choiceSummary = buildChoiceSummaryLine(item, showReference, copy);
          const label = statusLabel(row, copy) + (row.score ? ` · ${row.score}` : "");

          return (
            <MobileBottomSheet
              open
              fullHeight
              onClose={() => setMobileDetailOrder(null)}
              title={copy(
                `第 ${item.order_no} / ${report.questions.length} 题 · 解析与批改`,
                `Q#${item.order_no} / ${report.questions.length} · Review`,
              )}
              subtitle={[label, formatLabel(fmt, copy), choiceSummary].filter(Boolean).join(" · ")}
              testId={`mobile-question-detail-${item.order_no}`}
              closeLabel={copy("返回诊断报告", "Back to report")}
              footer={
                complete &&
                row.graded && (
                  <div className="cp-m-qdetail-foot">
                    {onQuoteQuestion && (
                      <button
                        type="button"
                        className="cp-btn cp-btn--secondary cp-btn--md cp-m-qdetail-quote"
                        data-testid={`mobile-detail-quote-question-${item.order_no}`}
                        onClick={() => {
                          setMobileDetailOrder(null);
                          onQuoteQuestion({
                            examId,
                            examTitle: report.title,
                            orderNo: item.order_no,
                            questionTitle: questionCaption(item.title),
                            verdict,
                            prompt: "",
                          });
                        }}
                      >
                        {copy("引用到输入框", "Quote to input")}
                      </button>
                    )}
                    <button
                      type="button"
                      className="cp-btn cp-btn--primary cp-btn--md cp-m-qdetail-cta"
                      data-testid={`mobile-detail-ask-question-${item.order_no}`}
                      onClick={() => {
                        setMobileDetailOrder(null);
                        dispatchAsk({
                          examId,
                          examTitle: report.title,
                          orderNo: item.order_no,
                          questionTitle: questionCaption(item.title),
                          verdict,
                          prompt:
                            tier === "PASS"
                              ? copy(
                                  `我在这份试卷第 ${item.order_no} 题「${questionCaption(item.title).slice(0, 60)}」已达标，请帮我做 L2 生产级深挖追问，检查有没有隐藏的边界或扩展考点。`,
                                  `I passed Q${item.order_no} ("${questionCaption(item.title).slice(0, 60)}") in this exam. Challenge me with a production-level L2 follow-up.`,
                                )
                              : copy(
                                  `请帮我精讲这份试卷第 ${item.order_no} 题「${questionCaption(item.title).slice(0, 60)}」：对照我的原答和评分细则，指出根因缺口并教我改进。`,
                                  `Teach me Q${item.order_no} ("${questionCaption(item.title).slice(0, 60)}") from this exam: compare my answer against the rubric and guide me to fix gaps.`,
                                ),
                        });
                      }}
                    >
                      {tier === "PASS"
                        ? copy("带此题进入 L2 深挖追问 →", "Deep dive with AI →")
                        : copy("带此题进入 AI 精讲 →", "Tutor this question with AI →")}
                    </button>
                  </div>
                )
              }
            >
              <div className="cp-m-qdetail-body">
                <h3 className="cp-m-qdetail-title">{questionCaption(item.title)}</h3>
                <ReviewQuestionInlineBody report={report} row={row} copy={copy} fullAnswer />
                {reviewEvidence(
                  report,
                  row,
                  copy,
                  (payload) => {
                    setMobileDetailOrder(null);
                    dispatchAsk(payload);
                  },
                  true,
                )}
              </div>
            </MobileBottomSheet>
          );
        })()}
    </section>
  );
}
