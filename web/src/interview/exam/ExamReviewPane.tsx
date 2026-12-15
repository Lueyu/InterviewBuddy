import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useLocale } from "../../i18n";
import { VoiceBattleReportView } from "../voice/VoiceBattleReportView";
import { api, normalizeError } from "../../api/client";
import { invalidateExamState } from "../../query/client";
import ShadowJudgePanel from "../../components/ShadowJudgePanel";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../../components/WorkspaceLogin";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { TactileButton } from "../kit/TactileControls";
import { triggerTactile } from "../kit/tactileFeedback";
import { reviewEvidence } from "./reviewEvidence";
import { reviewQuestion, statusLabel, verdictTier, type ReviewQuestion } from "./reviewScoring";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { useIsMobile } from "../mobile/useMobileViewport";
import "./exam.css";
import {
  canonicalFormat,
  questionCaption,
  durationLabel,
  errorMessage,
  examHref,
  formatLabel,
  pendingStatuses,
  reportStatuses,
  useCopy,
  type Report,
} from "./examState";

export type { ReportQuestion } from "./reviewScoring";
export type VerdictFilter = "ALL" | "WRONG" | "PARTIAL" | "CORRECT" | "UNKNOWN";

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
  onReportLoaded?: (report: Report) => void;
  onClose?: () => void;
}

function ratioTone(ratio: number | null): "pass" | "partial" | "wrong" | "unknown" {
  if (ratio == null) return "unknown";
  if (ratio >= 0.8) return "pass";
  if (ratio >= 0.6) return "partial";
  return "wrong";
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
  onReportLoaded,
  onClose,
}: ExamReviewPaneProps) {
  const initialReport = initial?.id === examId ? initial : null;
  const copy = useCopy();
  const english = useLocale() === "en";
  const isMobile = useIsMobile();
  const navigate = useNavigate();
  const { isOwner, isDeveloper, accountTier } = useWorkspaceSession();
  const showShadowJudge = canInspectPromptDiagnostics({ isOwner, isDeveloper, accountTier });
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
        if (!ignore) setError(normalizeError(failure, errorMessage(failure)));
      }
    };
    void load();
    return () => {
      ignore = true;
      clearTimeout(timer);
    };
  }, [copy, examId, initialReport, revision]);

  const status = report?.status ?? "";
  const loading = !report && !error;
  const origin = report?.origin_session_id ?? originSessionId ?? undefined;
  const practice = (report?.kind ?? "") === "practice";

  const voice = report?.kind === "voice_mock";
  const voiceReport = voice ? report.summary?.voice_battle_report : undefined;
  const rows = useMemo(() => voice ? [] : report?.questions.map((q) => reviewQuestion(report, q)) ?? [], [report, voice]);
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
      const requestKey = retestRequests.current.get(scope) ?? crypto.randomUUID();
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
              <h2>{report?.title || copy("考试报告", "Exam report")}</h2>
              <small className="cp-tabular">
                {voice ? copy("口述练习", "Practice") : showResults && Number.isFinite(report?.score) ? `${report?.score}%` : "—"}
                {showResults && report?.gained_points != null && report?.total_points != null
                  ? ` · ${report.gained_points}/${report.total_points}`
                  : ""}
                {!voice && Number.isFinite(elapsed) && elapsed >= 0 ? ` · ${durationLabel(elapsed)}` : ""}
              </small>
            </div>
          </div>
          <div className="cp-review-pane-head-actions">
            {showResults && prioritySkillKey && (
              <button
                type="button"
                className="cp-btn cp-btn--secondary cp-btn--sm"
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
                onClick={onClose}
                aria-label={copy("解除考试聚焦并收起考试面板", "Clear exam focus and close exam pane")}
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
            <p role="status">{copy("正在读取考试报告与逐题评分…", "Loading exam report & grading…")}</p>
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
            <h3>{copy("原答已冻结，后台评分进行中", "Answers locked — scoring in progress")}</h3>
            <p>
              {status === "SCORING_RETRY_WAIT"
                ? copy("评分暂时受阻，系统将自动重试。", "Scoring delayed — automatic retry scheduled.")
                : copy("正在逐题评分，完成后会自动刷新。", "Grading each question. Results will refresh automatically.")}
            </p>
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
            <section
              className={`cp-report-kpis${compact ? " is-compact" : ""}`}
              aria-label={copy("四态诊断汇总", "Four-state summary")}
            >
              <article className="cp-kpi-card is-pass">
                <span className="cp-kpi-label">{copy("达标", "PASS")}</span>
                <strong className="cp-kpi-num cp-tabular">
                  {counts.pass} / {counts.total} {copy("题", "")}
                </strong>
                {!compact && <p>{copy("达到本题评分要求", "Meets the scoring threshold")}</p>}
              </article>
              <article className="cp-kpi-card is-partial">
                <span className="cp-kpi-label">{copy("部分覆盖", "PARTIAL")}</span>
                <strong className="cp-kpi-num cp-tabular">
                  {counts.partial} / {counts.total} {copy("题", "")}
                </strong>
                {!compact && <p>{copy("已覆盖部分评分要求", "Meets some of the scoring criteria")}</p>}
              </article>
              <article className="cp-kpi-card is-wrong">
                <span className="cp-kpi-label">{copy("失分", "WRONG")}</span>
                <strong className="cp-kpi-num cp-tabular">
                  {counts.wrong} / {counts.total} {copy("题", "")}
                </strong>
                {!compact && <p>{copy("可展开题目核对作答与依据", "Expand a question to review the evidence")}</p>}
              </article>
              {counts.unknown > 0 ? (
                <article className="cp-kpi-card is-unknown" data-testid="kpi-unknown-card">
                  <span className="cp-kpi-label">{copy("未评分", "UNKNOWN")}</span>
                  <strong className="cp-kpi-num cp-tabular">
                    {counts.unknown} / {counts.total} {copy("题", "")}
                  </strong>
                  {!compact && <p>{copy("未计入失分题数", "Excluded from the gap count")}</p>}
                </article>
              ) : (
                <article className="cp-kpi-card is-neutral">
                  <span className="cp-kpi-label">{copy("得分与耗时", "SCORE & TIME")}</span>
                  <strong className="cp-kpi-num cp-tabular">
                    {!showResults || !Number.isFinite(report.score) ? "—" : `${report.score}%`}
                    {Number.isFinite(elapsed) && elapsed >= 0 ? ` · ${durationLabel(elapsed)}` : ""}
                  </strong>
                  {!compact && (
                    <p>
                      {practice
                        ? copy("练习回顾模式（不更新画像）", "Practice only (profile unchanged)")
                        : copy("本次考试成绩", "Score for this exam")}
                    </p>
                  )}
                </article>
              )}
            </section>

            {report.skill_breakdown && report.skill_breakdown.length > 0 && (
              <section
                className="cp-skill-breakdown"
                data-testid="exam-skill-breakdown"
                aria-label={copy("能力域得分拆解", "Skill domain breakdown")}
              >
                <div className="cp-skill-breakdown-head">
                  <h3>{copy("本次分项得分（点击可筛选题目）", "Score by skill (click to filter)")}</h3>
                  {skillFilter && (
                    <button
                      type="button"
                      className="cp-skill-clear-btn"
                      onClick={() => setSkillFilter(null)}
                    >
                      {copy("显示全部能力域", "Show all domains")}
                    </button>
                  )}
                </div>
                <div className="cp-skill-bars">
                  {report.skill_breakdown.map((sk) => {
                    const hasScore = showResults || (sk.order_nos?.length > 0 &&
                      sk.order_nos.every((n) => rows.some((q) => q.item.order_no === n && q.graded)));
                    const pct = hasScore && sk.ratio != null
                      ? sk.percentage ?? Math.round(sk.ratio * 1000) / 10
                      : null;
                    const tone = ratioTone(hasScore ? sk.ratio : null);
                    const filterValue = sk.skill_key || sk.skill_name;
                    const isSelected = skillFilter === filterValue;
                    return (
                      <div
                        key={sk.skill_key}
                        className={`cp-skill-bar-row${isSelected ? " is-selected" : ""}`}
                      >
                        <button
                          type="button"
                          className="cp-skill-bar-trigger"
                          aria-pressed={isSelected}
                          onClick={() => {
                            triggerTactile("tick");
                            setSkillFilter((cur) => (cur === filterValue ? null : filterValue));
                          }}
                        >
                          <div className="cp-skill-bar-label">
                            <strong>{sk.skill_name}</strong>
                            <span className="cp-tabular">
                              {pct != null ? `${pct}%` : copy("未评分", "N/A")} · {sk.q_count} {copy("题", "Q")}
                            </span>
                          </div>
                          <div className="cp-skill-bar-track">
                            <div
                              className={`cp-skill-bar-fill is-${tone}`}
                              style={{ width: `${pct != null ? Math.max(4, Math.min(100, pct)) : 0}%` }}
                            />
                          </div>
                        </button>
                        {hasScore && sk.skill_key && (sk.ratio ?? 1) < 0.9 && (
                          <button
                            type="button"
                            className="cp-skill-retest-btn"
                            disabled={Boolean(retestingKey)}
                            onClick={() => void startMicroRetest(sk.skill_key)}
                            title={copy(`围绕「${sk.skill_name}」生成 2 题定向微复测`, `Start 2Q micro-retest on ${sk.skill_name}`)}
                          >
                            {copy("微复测", "Retest")}
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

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
                {gapCount > 0 && (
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
                const { item, verdict, graded, feedback: fb } = row;
                const tier = verdictTier(verdict);
                const fmt = canonicalFormat(item.answer_format ?? item.qtype);
                const isExpanded = expandedOrder === item.order_no;
                const isFocused = activeOrderNo === item.order_no;
                const missedTitles = (fb?.missed_points ?? [])
                  .map((p) => (typeof p === "string" ? p : p.title))
                  .filter(Boolean);
                const summaryLine = !graded
                  ? row.rubric
                    ? copy("本题尚未有效评分，可查看原答和交卷时的评分标准。", "No valid score yet. View your answer and the saved rubric.")
                    : copy("本题尚未有效评分，可查看原答。", "No valid score yet. View your answer.")
                  : fb?.judge_reasoning || fb?.advice ||
                    (missedTitles.length
                      ? copy(`缺失要点：${missedTitles.join("；")}`, `Missed: ${missedTitles.join("; ")}`)
                      : copy("展开查看本题作答。", "Expand to review your answer."));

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
                      onClick={() => {
                        if (isMobile) {
                          setMobileDetailOrder(item.order_no);
                        } else {
                          setExpandedOrder((cur) => (cur === item.order_no ? null : item.order_no));
                        }
                      }}
                      onKeyDown={(ev) => {
                        if (ev.key === "Enter" || ev.key === " ") {
                          ev.preventDefault();
                          if (isMobile) {
                            setMobileDetailOrder(item.order_no);
                          } else {
                            setExpandedOrder((cur) => (cur === item.order_no ? null : item.order_no));
                          }
                        }
                      }}
                    >
                      <div className="cp-report-item-title">
                        <strong className="cp-tabular">
                          {copy(`第 ${item.order_no} 题`, `Q${item.order_no}`)}
                        </strong>
                        <span className="cp-report-format-chip">{formatLabel(fmt, copy)}</span>
                        {isFocused && (
                          <span className="cp-review-focus-tag">
                            {copy("当前题目", "Selected")}
                          </span>
                        )}
                        <h3>{questionCaption(item.title)}</h3>
                      </div>
                      <span className={`cp-verdict-pill is-${tier.toLowerCase()} cp-tabular`}>
                        {statusLabel(row, copy)}
                        {row.score && ` · ${row.score}`}
                      </span>
                    </div>

                    <p className="cp-report-item-summary">{summaryLine}</p>

                    <div className="cp-report-item-foot">
                      <span className="cp-report-item-skill">
                        {item.skill ? item.skill : copy("综合考察", "General")}
                        {item.provenance?.ai_live ? ` · ${copy("AI 实时出卷", "AI Live")}` : ""}
                      </span>
                      <div className="cp-report-item-actions">
                        {complete && graded && <button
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
                        </button>}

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
                          onClick={() => {
                            if (isMobile) {
                              setMobileDetailOrder(item.order_no);
                            } else {
                              setExpandedOrder((cur) => (cur === item.order_no ? null : item.order_no));
                            }
                          }}
                        >
                          {isMobile
                            ? copy("查看作答与依据 ›", "Open detail ›")
                            : isExpanded
                              ? copy("收起依据 ▴", "Hide evidence ▴")
                              : copy("展开作答与依据 ▾", "View answer & evidence ▾")}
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
          const label = statusLabel(row, copy) + (row.score ? ` · ${row.score}` : "");

          return (
            <MobileBottomSheet
              open
              fullHeight
              onClose={() => setMobileDetailOrder(null)}
              title={copy(
                `第 ${item.order_no} / ${report.questions.length} 题 · 逐题诊断`,
                `Q#${item.order_no} / ${report.questions.length} · Detail`,
              )}
              subtitle={label + (item.skill ? ` · ${item.skill}` : "")}
              testId={`mobile-question-detail-${item.order_no}`}
              closeLabel={copy("返回诊断报告", "Back to report")}
              footer={complete && row.graded && (
                <div className="cp-m-qdetail-foot">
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
                      : copy("带此题聚焦进入 AI 精讲 →", "Tutor this question with AI →")}
                  </button>
                </div>
              )}
            >
              <div className="cp-m-qdetail-body">
                <div className="cp-m-qdetail-head">
                  <span className={`cp-verdict-pill is-${tier.toLowerCase()} cp-tabular`}>
                    {label}
                  </span>
                  <span className="cp-report-format-chip">{formatLabel(fmt, copy)}</span>
                </div>
                <h3 className="cp-m-qdetail-title">{questionCaption(item.title)}</h3>

                {row.graded && (row.feedback?.judge_reasoning || row.feedback?.advice) && (
                  <details className="cp-accordion-provenance">
                    <summary>{copy("完整评分说明", "Full grading explanation")}</summary>
                    <p>{row.feedback.judge_reasoning || row.feedback.advice}</p>
                  </details>
                )}
                {reviewEvidence(report, row, copy, (payload) => {
                  setMobileDetailOrder(null);
                  dispatchAsk(payload);
                }, true)}
              </div>
            </MobileBottomSheet>
          );
        })()}
    </section>
  );
}
