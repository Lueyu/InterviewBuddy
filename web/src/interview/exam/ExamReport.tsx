import { useState } from "react";
import { Link } from "react-router-dom";
import { Icon } from "../kit/Icon";
import { ExamReviewPane } from "./ExamReviewPane";
import { reviewQuestion, verdictTier } from "./reviewScoring";
import { chatHref, useCopy, type Attempt, type Report } from "./examState";

export function ExamReport({ attempt, routeSession }: { attempt: Attempt; routeSession?: number }) {
  const copy = useCopy();
  const [loaded, setLoadedReport] = useState<Report | null>(null);
  const loadedReport = loaded?.id === attempt.id ? loaded : null;

  const origin = loadedReport?.origin_session_id ?? attempt.origin_session_id ?? routeSession;
  const practice =
    (loadedReport?.kind ?? attempt.kind) === "practice" || Boolean(attempt.interview_set_id);
  const isAiLive =
    attempt.source === "ai_live" ||
    Boolean(loadedReport?.questions?.some((q) => q.provenance?.ai_live || q.ai_live));

  const rows = loadedReport?.questions.map((q) => reviewQuestion(loadedReport, q)) ?? [];
  const gapCount = rows.filter((q) => {
    const tier = verdictTier(q.verdict);
    return tier === "WRONG" || tier === "PARTIAL";
  }).length;

  return (
    <div className="cp-exam-report-shell">
      <header className="cp-report-topbar">
        <div className="cp-report-top-left">
          <Link className="cp-btn cp-btn--ghost cp-btn--sm" to={chatHref(origin)}>
            <Icon name="arrow-left" size={15} />
            <span>{copy("返回聊天工作台", "Back to chat")}</span>
          </Link>
          <h1 className="cp-report-top-title">
            {loadedReport?.title ?? attempt.title}{" "}
            <span className="cp-tabular">(#{attempt.id})</span>
          </h1>
          <span className="cp-report-provenance">
            {practice ? copy("自由练习回顾", "Practice review") : copy("考试回顾", "Exam review")}
          </span>
          {rows.length > 0 && (
            <span className="ib-v5-prov-badge is-rubric">
              {copy("已评分", "Scored")} {rows.filter((q) => q.graded).length}/{rows.length}
            </span>
          )}
          {isAiLive ? (
            <span className="cp-report-provenance is-live">
              <Icon name="sparkles" size={12} />
              {copy("AI 实时出卷", "AI Live")}
            </span>
          ) : null}
        </div>
        {loadedReport?.status === "COMPLETED" && rows.some((q) => q.graded) && (
          <div className="cp-report-top-actions">
            <Link className="cp-btn cp-btn--secondary cp-btn--sm" to={chatHref(origin, attempt.id)}>
              {copy("进入分屏 AI 复盘工作台", "Open split-screen AI review")}
            </Link>
            {gapCount > 0 ? (
              <Link
                className="cp-btn cp-btn--primary cp-btn--sm"
                to={chatHref(
                  origin,
                  attempt.id,
                  copy(
                    `请结合考试 #${attempt.id} 中的 ${gapCount} 项失分与部分覆盖题，带我逐题复盘并安排针对练习。`,
                    `Review my ${gapCount} gap/partial questions from exam #${attempt.id} and plan targeted follow-up drills.`,
                  ),
                )}
              >
                {copy(`带 ${gapCount} 项失分进入专项复盘 →`, `Review ${gapCount} gaps in chat →`)}
              </Link>
            ) : null}
          </div>
        )}
      </header>

      <main className="cp-report-main">
        <ExamReviewPane
          examId={attempt.id}
          originSessionId={origin}
          onReportLoaded={setLoadedReport}
        />
      </main>
    </div>
  );
}
