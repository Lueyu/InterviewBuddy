import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { SkeletonArticle } from "../kit/MotionFeedback";
import { usePackCapabilities } from "../packCapabilities";
import { VoiceBattleReportView } from "../voice/VoiceBattleReportView";
import type { VoiceBattleReport } from "../voice/usePracticeSession";
import { ExamReviewPane } from "./ExamReviewPane";
import { reviewQuestion, verdictTier } from "./reviewScoring";
import { chatHref, errorMessage, studyNoteHref, useCopy, type Attempt, type Report } from "./examState";

function VoiceExamReport({ attempt, origin }: { attempt: Attempt; origin?: number }) {
  const copy = useCopy();
  const english = useLocale() === "en";
  const caps = usePackCapabilities();
  const [report, setReport] = useState<VoiceBattleReport | null>(null);
  const [voiceSessionId, setVoiceSessionId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [regenerating, setRegenerating] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);

  const loadReport = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.get<{ ok: boolean; session_id?: number; battle_report?: VoiceBattleReport }>(
        `/voice-mock/by-exam/${attempt.id}/report`,
      );
      if (!res.ok || !res.battle_report) throw new Error(english ? "Could not load the report." : "未能读取练习报告。");
      setReport(res.battle_report);
      setVoiceSessionId(res.session_id ?? res.battle_report.session_id ?? null);
    } catch (err) {
      setError(normalizeError(err, errorMessage(err)));
    } finally {
      setLoading(false);
    }
  }, [attempt.id, english]);

  useEffect(() => {
    void loadReport();
  }, [loadReport]);

  const handleRegenerate = async () => {
    const sid = voiceSessionId ?? report?.session_id;
    if (!sid || regenerating) return;
    setRegenerating(true);
    setError(null);
    try {
      const res = await api.post<{ ok: boolean; battle_report?: VoiceBattleReport }>(
        `/voice-mock/${sid}/regenerate-report`,
        {},
      );
      if (!res.ok || !res.battle_report) {
        throw new Error(copy("重新评估未完成，已保留上一份报告。", "Re-evaluation failed. Your previous report is still available."));
      }
      setReport(res.battle_report);
    } catch (err) {
      setError(normalizeError(err, errorMessage(err)));
    } finally {
      setRegenerating(false);
    }
  };

  return (
    <div className="cp-exam-report-shell" data-testid="voice-exam-report-page">
      <header className="cp-report-topbar">
        <div className="cp-report-top-left">
          <Link
            className="cp-btn cp-btn--ghost cp-btn--sm"
            to="/exam"
            aria-label={copy("返回模拟考核", "Back to exams")}
          >
            <Icon name="arrow-left" size={15} />
            <span>{copy("返回模拟考核", "Back to exams")}</span>
          </Link>
          <h1 className="cp-report-top-title">
            {attempt.title}
          </h1>
          <span className="cp-report-provenance">
            {copy("口述练习报告", "Voice Mock Report")}
          </span>
        </div>
        <div className="cp-report-top-actions">
          <Link className="cp-btn cp-btn--secondary cp-btn--sm" to={chatHref(origin, attempt.id)}>
            {caps.canCodeIde
              ? copy("进入 Agent 复盘对话", "Open Agent review")
              : copy("进入 AI 案例复盘", "Open AI case review")}
          </Link>
        </div>
      </header>
      <main className="cp-report-main vp-report-page-wrap">
        {error ? <ErrorNotice error={error} onRetry={() => void loadReport()} /> : null}
        {loading ? (
          <SkeletonArticle label={copy("正在读取语音模拟战报…", "Loading voice interview report…")} />
        ) : report ? (
          <VoiceBattleReportView
            report={report}
            english={english}
            layout="page"
            regenerating={regenerating}
            onRegenerate={voiceSessionId ? () => void handleRegenerate() : undefined}
          />
        ) : null}
      </main>
    </div>
  );
}

export function ExamReport({ attempt, routeSession }: { attempt: Attempt; routeSession?: number }) {
  const copy = useCopy();
  const caps = usePackCapabilities();
  const [loaded, setLoadedReport] = useState<Report | null>(null);

  if (attempt.kind === "voice_mock") {
    return <VoiceExamReport key={attempt.id} attempt={attempt} origin={attempt.origin_session_id ?? routeSession} />;
  }

  const loadedReport = loaded?.id === attempt.id ? loaded : null;

  const origin = loadedReport?.origin_session_id ?? attempt.origin_session_id ?? routeSession;
  const sourceNoteId = loadedReport?.source_note_id ?? attempt.source_note_id ?? null;
  const examPhase = loadedReport?.exam_phase ?? attempt.exam_phase ?? null;
  const practice =
    (loadedReport?.kind ?? attempt.kind) === "practice" || Boolean(attempt.interview_set_id);
  const itemOrigins = loadedReport?.questions?.map((q) => q.provenance?.ai_live ?? q.ai_live)
    ?? attempt.questions.map((q) => q.ai_live);
  const isAiLive = itemOrigins.some(Boolean) || (attempt.source === "ai_live" && !itemOrigins.includes(false));
  const mixed = isAiLive && itemOrigins.includes(false);

  const rows = loadedReport?.questions.map((q) => reviewQuestion(loadedReport, q)) ?? [];
  const gapCount = rows.filter((q) => {
    const tier = verdictTier(q.verdict);
    return tier === "WRONG" || tier === "PARTIAL";
  }).length;

  return (
    <div className="cp-exam-report-shell">
      <header className="cp-report-topbar">
        <div className="cp-report-top-left">
          <Link
            className="cp-btn cp-btn--ghost cp-btn--sm"
            to={chatHref(origin)}
            aria-label={copy("返回聊天", "Back to chat")}
          >
            <Icon name="arrow-left" size={15} />
            <span>{copy("返回聊天", "Back to chat")}</span>
          </Link>
          <h1 className="cp-report-top-title">
            {loadedReport?.title ?? attempt.title}
            <svg className="cp-report-underline" aria-hidden="true" viewBox="0 0 220 14" fill="none">
              <path
                d="M3 9C42 3 98 11 152 5C182 2 204 8 217 6M18 12C74 7 148 12 206 9"
                stroke="currentColor"
                strokeWidth="1.65"
                strokeLinecap="round"
              />
            </svg>
          </h1>
          <span className="cp-report-provenance">
            {examPhase === "pre"
              ? copy("学前基线测", "Pre-test baseline")
              : examPhase === "post"
                ? copy("陌生域迁移后测", "Transfer post-test")
                : practice
                  ? copy("自由练习回顾", "Practice review")
                  : copy("考试回顾", "Exam review")}
          </span>
          {rows.length > 0 && (
            <span className="ib-v5-prov-badge is-rubric">
              {copy("已评分", "Scored")} {rows.filter((q) => q.graded).length}/{rows.length}
            </span>
          )}
          {isAiLive ? (
            <span className="cp-report-provenance is-live">
              <Icon name="sparkles" size={12} />
              {mixed ? copy("AI 与题库组卷", "AI + question bank") : copy("AI 实时出卷", "AI Live")}
            </span>
          ) : null}
        </div>
        {loadedReport?.status === "COMPLETED" && rows.some((q) => q.graded) && (
          <div className={`cp-report-top-actions${gapCount > 0 ? " has-primary" : ""}${sourceNoteId ? " has-lesson-links" : ""}`}>
            {sourceNoteId ? (
              <Link
                className="cp-btn cp-btn--secondary cp-btn--sm"
                data-testid="report-back-to-note-hake-btn"
                to={studyNoteHref(sourceNoteId, { originSessionId: origin, tab: "read" })}
              >
                {copy("回到讲义对比 Hake", "Compare Hake in lesson")}
              </Link>
            ) : null}
            {sourceNoteId && !practice && gapCount > 0 ? (
              <Link
                className="cp-btn cp-btn--secondary cp-btn--sm"
                data-testid="report-patch-note-gaps-btn"
                to={studyNoteHref(sourceNoteId, {
                  originSessionId: origin,
                  tab: "read",
                  patchExamId: attempt.id,
                })}
              >
                {copy("按本次失分给讲义打补丁", "Patch lesson from gaps")}
              </Link>
            ) : null}
            <Link
              className="cp-btn cp-btn--secondary cp-btn--sm cp-report-open-ai-secondary"
              to={chatHref(origin, attempt.id)}
            >
              {copy("打开 AI 复盘", "Open AI review")}
            </Link>
            {gapCount > 0 ? (
              <Link
                className="cp-btn cp-btn--primary cp-btn--sm"
                to={chatHref(
                  origin,
                  attempt.id,
                  caps.canCodeIde
                    ? copy(
                        `请结合这份试卷中的 ${gapCount} 项失分与部分覆盖题，带我逐题复盘并安排针对练习。`,
                        `Review my ${gapCount} gap/partial questions from this exam and plan targeted follow-up drills.`,
                      )
                    : copy(
                        `请结合这份测评中的 ${gapCount} 项失分与部分覆盖题，带我逐题复盘 MECE 逻辑与定量口径，并安排针对案例演练。`,
                        `Review my ${gapCount} gap/partial case questions and plan targeted MECE & sizing drills.`,
                      ),
                )}
              >
                {copy(`专项复盘 · ${gapCount} 题`, `Review ${gapCount} gaps`)}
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
