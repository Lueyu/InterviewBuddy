import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useLocation, useParams, useSearchParams } from 'react-router-dom';
import { useLocale } from "../../i18n";
import { api, normalizeError } from '../../api/client';
import { invalidateExamState, useAppQuery, useOptionalQueryClient } from '../../query/client';
import { examsListQuery, type ExamAttemptSummary } from '../../query/keys';
import { ErrorNotice, type ErrorLike } from '../kit/ErrorNotice';
import { SkeletonArticle, SkeletonRows } from '../kit/MotionFeedback';
import { ExamTuningForkDoodle } from '../kit/ConsoleArtwork';
import { useIsMobile } from '../mobile/useMobileViewport';
import { VoiceCallPod } from '../voice/VoiceCallPod';
import { ExamConfiguration } from './ExamConfiguration';
import { ExamReadyGate } from './ExamReadyGate';
import { ExamReport } from './ExamReport';
import { TimedExam } from './TimedExam';
import { isStarterCode } from '../../lib/coreLoop';
import { attemptRouteStatuses, chatHref, errorMessage, examHref, normalizeExamError, pendingStatuses, positiveId, reportStatuses, useCopy, type Attempt } from './examState';
import './exam.css';

export { ExamConfiguration } from './ExamConfiguration';

function paperTime(attempt: ExamAttemptSummary, english: boolean) {
  const when = Date.parse(attempt.started_at ?? attempt.created_at ?? "");
  if (!Number.isFinite(when)) return "";
  return new Date(when).toLocaleString(english ? "en" : "zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
  });
}

function paperTitle(attempt: ExamAttemptSummary, english: boolean) {
  return [attempt.title, paperTime(attempt, english)].filter(Boolean).join(" · ");
}

function ConfigurationPage({
  sessionId,
  topic,
  skillKey,
  sourceNoteId,
  examPhase,
}: {
  sessionId?: number;
  topic?: string;
  skillKey?: string;
  sourceNoteId?: number;
  examPhase?: 'pre' | 'post';
}) {
  const copy = useCopy();
  const isMobile = useIsMobile();
  const english = useLocale() === 'en';
  const queryClient = useOptionalQueryClient();
  const [searchParams] = useSearchParams();
  const examsQuery = useAppQuery(examsListQuery());
  const { data, dataUpdatedAt, refetch } = examsQuery;
  useEffect(() => {
    if (!data?.history) return;
    const next = Math.min(...data.history
      .filter((paper) => paper.status === "ACTIVE" && paper.deadline_at)
      .map((paper) => Date.parse(paper.deadline_at!)));
    // Schedule one recheck, never expire a paper using the phone's clock or
    // poll repeatedly if the local clock runs ahead of the server.
    if (!Number.isFinite(next) || dataUpdatedAt >= next) return;
    const timer = window.setTimeout(() => void refetch(), Math.max(0, next - Date.now()) + 150);
    return () => window.clearTimeout(timer);
  }, [data, dataUpdatedAt, refetch]);
  const [voiceMinutes, setVoiceMinutes] = useState(() => {
    const value = Number(searchParams.get("minutes"));
    return [10, 15, 25, 30, 45].includes(value) ? value : 30;
  });
  const [voicePodOpen, setVoicePodOpen] = useState(() => searchParams.get('voice') === '1');

  const { attempts, activeAttempt, readyAttempt, activeVoiceAttempt } = useMemo(() => {
    if (!examsQuery.data) {
      return {
        attempts: undefined as ExamAttemptSummary[] | undefined,
        activeAttempt: null as ExamAttemptSummary | null,
        readyAttempt: null as ExamAttemptSummary | null,
        activeVoiceAttempt: null as ExamAttemptSummary | null,
      };
    }
    const history: ExamAttemptSummary[] = examsQuery.data.history ?? [];
    const activeWritten =
      history.find(
        attempt =>
          attempt.status === 'ACTIVE' &&
          attempt.kind !== 'voice_mock' &&
          (!sessionId || attempt.origin_session_id === sessionId),
      ) ?? null;
    const readyWritten =
      history.find(
        attempt =>
          attempt.status === 'CREATED' &&
          attempt.kind !== 'voice_mock' &&
          (!sessionId || attempt.origin_session_id === sessionId),
      ) ?? null;
    const activeVoice =
      history.find(
        attempt =>
          attempt.status === 'ACTIVE' &&
          attempt.kind === 'voice_mock' &&
          (!sessionId || attempt.origin_session_id === sessionId),
      ) ?? null;
    const filtered = history
      .filter(
        attempt =>
          ((attempt.kind === 'voice_mock' && attempt.status === 'COMPLETED') ||
            (attempt.kind !== 'voice_mock' && (attempt.interview_agent || attemptRouteStatuses.has(attempt.status)))) &&
          (!sessionId || attempt.origin_session_id === sessionId || attempt.kind === 'voice_mock'),
      )
      .slice(0, 10);
    return {
      attempts: filtered,
      activeAttempt: activeWritten,
      readyAttempt: readyWritten,
      activeVoiceAttempt: activeVoice,
    };
  }, [examsQuery.data, sessionId]);

  const actionLabel = (status: string) => {
    if (status === "EXPIRED") return copy("已到期", "Expired");
    if (status === "CREATED") return copy("开始考试 →", "Start →");
    if (status === "ACTIVE") return copy("继续作答 →", "Resume →");
    if (pendingStatuses.has(status)) return copy("评分中 →", "Scoring →");
    return copy("查看战报 →", "Report →");
  };
  const loadingHistory = examsQuery.isPending
    ? <SkeletonRows rows={3} compact label={copy("正在读取测评记录…", "Loading assessment history…")} />
    : null;
  const error: ErrorLike = examsQuery.error
    ? normalizeError(examsQuery.error, errorMessage(examsQuery.error))
    : null;
  const triggerRetry = () => {
    if (queryClient) {
      invalidateExamState(queryClient);
      return;
    }
    void examsQuery.refetch();
  };
  return <div className="ia-exam-page ia-exam-setup-page ib-v32-console-canvas" data-testid="hub-exam-stage">
    {!isMobile && (
      <header className="ib-v32-hub-head">
        <div className="ib-v32-hub-head-left">
          <h1 className="ib-v32-hub-title">{copy('模拟考核', 'Assessment Studio')}</h1>
          <ExamTuningForkDoodle />
        </div>
        <div className="ib-v5-hub-toolbar">
          <button
            type="button"
            className="ib-v32-cinnabar-pill"
            data-testid="exam-open-voice-mock-btn"
            onClick={() => setVoicePodOpen(true)}
          >
            <span>{copy('● 全屏口述模拟面试', '● Full-Screen Voice Mock')}</span>
          </button>
          <Link
            to="/twin"
            className="ib-v5-btn"
            data-testid="exam-competency-tab-link"
          >
            {copy('备战档案与 JD →', 'Profile & job fit →')}
          </Link>
        </div>
      </header>
    )}
    {voicePodOpen ? (
      <VoiceCallPod
        sessionId={sessionId}
        defaultDurationMinutes={voiceMinutes}
        english={english}
        onClose={() => {
          setVoicePodOpen(false);
          triggerRetry();
        }}
      />
    ) : null}
    {activeVoiceAttempt ? (
      <section
        className="cp-active-frozen-exam-card"
        data-testid="active-voice-mock-card"
        aria-label={copy('进行中的口述模拟面', 'Active Voice Mock')}
      >
        <div className="ib-v5-page-title-block">
          <span className="ib-v5-prov-badge is-code">
            {copy('进行中的口述模拟', 'Voice Mock In Progress')}
          </span>
          <h2 className="ib-v5-section-title">
            {paperTitle(activeVoiceAttempt, english)}
          </h2>
          <p className="ib-v5-section-sub">
            {copy(
              '可随时继续口述，不计入笔试成绩。',
              'Resume anytime. This practice does not affect your written score.',
            )}
          </p>
        </div>
        <div className="ib-v5-hub-toolbar">
          <button
            type="button"
            className="ib-v5-btn ib-v5-btn--primary"
            data-testid="resume-active-voice-mock-btn"
            onClick={() => setVoicePodOpen(true)}
          >
            {copy('继续口述模拟 →', 'Resume Voice Mock →')}
          </button>
        </div>
      </section>
    ) : null}
    {activeAttempt ? (
      <section
        className="cp-active-frozen-exam-card"
        data-testid="active-frozen-exam-card"
        aria-label={copy('进行中的闭卷定级考', 'Active Frozen Exam')}
      >
        <div className="ib-v5-page-title-block">
          <span className="ib-v5-prov-badge is-code">
            {copy('进行中的答卷', 'In Progress')}
          </span>
          <h2 className="ib-v5-section-title">
            {paperTitle(activeAttempt, english)}
          </h2>
          <p className="ib-v5-section-sub">
            {copy(
              activeAttempt.question_count
                ? `共 ${activeAttempt.question_count} 题，离开后仍会计时。`
                : '离开后仍会计时。',
              activeAttempt.question_count
                ? `The timer keeps running on this ${activeAttempt.question_count}-question paper while you're away.`
                : "The timer keeps running while you're away.",
            )}
          </p>
        </div>
        <div className="ib-v5-hub-toolbar">
          <Link
            className="ib-v5-btn ib-v5-btn--primary"
            data-testid="resume-active-exam-btn"
            to={examHref(activeAttempt.id, false)}
          >
            {copy("继续作答 →", "Resume exam →")}
          </Link>
        </div>
      </section>
    ) : null}
    {readyAttempt ? (
      <section
        className="cp-active-frozen-exam-card is-ready-paused"
        data-testid="ready-created-exam-card"
        aria-label={copy('待开始的试卷', 'Paper Ready to Start')}
      >
        <div className="ib-v5-page-title-block">
          <span className="ib-v5-prov-badge is-code">
            {copy('待开始的试卷', 'Ready to Start')}
          </span>
          <h2 className="ib-v5-section-title">
            {paperTitle(readyAttempt, english)}
          </h2>
          <p className="ib-v5-section-sub">
            {copy(
              [
                readyAttempt.question_count ? `共 ${readyAttempt.question_count} 题` : '',
                readyAttempt.duration_minutes ? `限时 ${readyAttempt.duration_minutes} 分钟` : '',
                '尚未开始计时，准备就绪后再进入考场。',
              ].filter(Boolean).join(' · '),
              [
                readyAttempt.question_count ? `${readyAttempt.question_count} questions` : '',
                readyAttempt.duration_minutes ? `${readyAttempt.duration_minutes} min` : '',
                'Timer starts only after you begin.',
              ].filter(Boolean).join(' · '),
            )}
          </p>
        </div>
        <div className="ib-v5-hub-toolbar">
          <Link
            className="ib-v5-btn ib-v5-btn--primary"
            data-testid="start-ready-exam-btn"
            to={examHref(readyAttempt.id, false)}
          >
            {copy("开始考试 →", "Start exam →")}
          </Link>
        </div>
      </section>
    ) : null}
    <ExamConfiguration
      sessionId={sessionId}
      topic={topic}
      skillKey={skillKey}
      sourceNoteId={sourceNoteId}
      examPhase={examPhase}
      onOpenVoiceMock={(minutes) => { setVoiceMinutes(minutes); setVoicePodOpen(true); }}
    />
    {isMobile ? (
      <section className="cp-m-exam-recent-wrap" data-testid="mobile-recent-exams-section">
        <div className="cp-m-exam-recent-head">
          <span>{copy('最近模拟与速测', 'Recent mocks & tests')}</span>
          <Link to="/twin" className="cp-m-inline-link" data-testid="exam-competency-tab-link">
            {copy('备战档案与 JD →', 'Profile & job fit →')}
          </Link>
        </div>
        {error && <ErrorNotice error={error} compact onRetry={triggerRetry} />}
        {attempts?.length ? (
          <ul className="cp-m-hairline-list">
            {attempts.slice(0, 6).map((attempt) => (
              <li key={attempt.id} className="cp-m-hairline-row">
                <Link className="cp-m-hairline-link" to={examHref(attempt.id, !attemptRouteStatuses.has(attempt.status))}>
                  <span className="cp-m-hairline-title">
                    {attempt.title}
                    <small>
                      {[paperTime(attempt, english), typeof attempt.score === "number" ? `${attempt.score}%` : ""]
                        .filter(Boolean).join(" · ")}
                    </small>
                  </span>
                  <span className="cp-m-hairline-meta cp-tabular">
                    {actionLabel(attempt.status)}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        ) : loadingHistory ?? (!error ? (
          <p className="cp-m-empty-hint">
            {copy('完成首套速测后，成绩与复盘记录会展示在这里。', 'Completed quick tests appear here.')}
          </p>
        ) : null)}
      </section>
    ) : (attempts?.length || error || loadingHistory) ? (
      <details className="ia-exam-card ia-exam-recent" open>
        <summary>{copy('最近测评与口述报告', 'Recent papers & voice reports')}</summary>
        {loadingHistory}
        {error && <ErrorNotice error={error} compact onRetry={triggerRetry} />}
        <ul>{attempts?.map(attempt => <li key={attempt.id}>
          <Link className="ia-exam-recent-link" to={examHref(attempt.id, !attemptRouteStatuses.has(attempt.status))}>
            <span className="ia-exam-recent-title">
              {paperTitle(attempt, english)}
              {typeof attempt.score === 'number' ? ` · ${attempt.score}%` : ''}
            </span>
            <span className="ia-exam-text-button">
              {actionLabel(attempt.status)}
            </span>
          </Link>
        </li>)}</ul>
      </details>
    ) : null}
  </div>;
}

type LoadState = { kind: 'loading' } | { kind: 'error'; error: ErrorLike } | { kind: 'ready'; attempt: Attempt; receivedAt: number };

function AttemptPage({ id, reportRoute, session }: { id: number; reportRoute: boolean; session?: number }) {
  const copy = useCopy();
  const english = useLocale() === 'en';
  const [load, setLoad] = useState<LoadState>({ kind: 'loading' });
  const [refreshError, setRefreshError] = useState<ErrorLike>(null);
  const [gradingExpired, setGradingExpired] = useState(false);
  const [gradeExpiredError, setGradeExpiredError] = useState<ErrorLike>(null);
  const request = useRef(0);
  const refresh = useCallback(async () => {
    const latest = ++request.current;
    try {
      const attempt = await api.get<Attempt>(`/exams/${id}`);
      if (latest !== request.current) return;
      setLoad({ kind: 'ready', attempt, receivedAt: performance.now() });
      setRefreshError(null);
      return attempt;
    } catch (failure) {
      if (latest !== request.current) return;
      const err = normalizeExamError(failure, english);
      setLoad(previous => previous.kind === 'ready' ? previous : { kind: 'error', error: err });
      setRefreshError(err);
    }
  }, [english, id]);

  const invalidateRequest = useCallback(() => {
    request.current += 1;
  }, []);

  useEffect(() => {
    void refresh();
    return invalidateRequest;
  }, [refresh, reportRoute, invalidateRequest]);

  if (load.kind === 'loading') return <main className="ia-exam-page"><SkeletonArticle label={copy('正在读取答卷…', 'Loading paper…')} /></main>;
  if (load.kind === 'error') return <main className="ia-exam-page"><section className="ia-exam-card">
    <h1>{copy('无法打开答卷', 'The paper is unavailable')}</h1>
    <ErrorNotice error={load.error} onRetry={() => void refresh()} />
    <div className="ia-exam-actions">
      <button type="button" className="ia-exam-button ia-exam-primary" onClick={() => void refresh()}>{copy('重试', 'Retry')}</button>
      <Link className="ia-exam-button" to={examHref(undefined, false, session)}>{copy('返回组卷', 'Back to exam setup')}</Link>
    </div>
  </section></main>;

  const { attempt, receivedAt } = load;
  const routeSession = attempt.interview_agent ? undefined : session;
  if (attempt.status === 'CREATED') {
    if (reportRoute && !refreshError) {
      return <Navigate replace to={examHref(id, false, routeSession)} />;
    }
    return <>
      {refreshError && <ErrorNotice error={refreshError} compact onRetry={() => void refresh()} />}
      <ExamReadyGate
        attempt={attempt}
        routeSession={routeSession}
        onRefresh={refresh}
        onStarted={(started) => {
          request.current += 1;
          setLoad({ kind: 'ready', attempt: started, receivedAt: performance.now() });
          setRefreshError(null);
        }}
      />
    </>;
  }
  if (attempt.status === 'ACTIVE') {
    if (reportRoute && !refreshError) {
      // A direct visit to the report route for an active paper resumes the attempt.
      return <Navigate replace to={examHref(id, false, routeSession)} />;
    }
    return <>
      {refreshError && <ErrorNotice error={refreshError} compact onRetry={() => void refresh()} />}
      <TimedExam attempt={attempt} receivedAt={receivedAt} refresh={refresh} routeSession={routeSession} />
    </>;
  }
  if (!reportRoute) return <Navigate replace to={examHref(id, true, routeSession)} />;
  if (reportStatuses.has(attempt.status)) return <ExamReport attempt={attempt} routeSession={routeSession} />;

  const expired = attempt.status === 'EXPIRED';
  const hasSavedAnswers = attempt.kind !== 'voice_mock' && attempt.questions.some((q) => {
    const a = q.answer;
    if (!a) return false;
    if (typeof a.choice_index === 'number' && a.choice_index >= 0) return true;
    const trimmedText = typeof a.text_answer === 'string' ? a.text_answer.trim() : '';
    if (trimmedText && !isStarterCode(q, trimmedText)) return true;
    if (typeof a.transcript === 'string' && a.transcript.trim()) return true;
    const sa = a.structured_answer;
    if (!sa || typeof sa !== 'object') return false;
    if (Array.isArray(sa.choice_indices) && sa.choice_indices.length > 0) return true;
    if (Array.isArray(sa.blanks) && sa.blanks.some((slot) => Boolean(String(slot ?? '').trim()))) return true;
    if (
      Array.isArray(sa.sections)
      && sa.sections.some((sec) => {
        const s = sec as { body?: string; content?: string } | null | undefined;
        return Boolean(String(s?.body ?? s?.content ?? '').trim());
      })
    ) return true;
    if (typeof sa.choice_index === 'number' && sa.choice_index >= 0) return true;
    if (typeof sa.reason === 'string' && sa.reason.trim()) return true;
    return false;
  });
  const gradeExpired = async () => {
    if (gradingExpired) return;
    setGradingExpired(true);
    setGradeExpiredError(null);
    try {
      await api.post(`/exams/${attempt.id}/submit`, { answers: [] });
      invalidateExamState();
      await refresh();
    } catch (failure) {
      setGradeExpiredError(normalizeError(failure, errorMessage(failure)));
      await refresh();
    } finally {
      setGradingExpired(false);
    }
  };
  return <main className="ia-exam-page"><section className="ia-exam-card">
    <h1>{expired ? copy('考试时间已到', 'Time limit reached') : copy('本次作答已关闭', 'This attempt is closed')}</h1>
    <p>{expired
      ? (hasSavedAnswers
        ? copy('服务器已保留到期前同步的答案。点击下方按钮即可按已保存答案进行自动评分。', 'Answers synced before the deadline are saved. Click below to grade your saved answers.')
        : copy('本次作答在到期前未保存任何题目答案，未生成评分报告。', 'No answers were saved before the deadline, so no report was generated.'))
      : copy('当前答卷没有可查看的评分报告。', 'There is no scoring report for this attempt.')}</p>
    {gradeExpiredError ? <ErrorNotice error={gradeExpiredError} compact /> : null}
    <div className="ia-exam-actions">
      {expired && hasSavedAnswers ? (
        <button
          type="button"
          className="ia-exam-button ia-exam-primary"
          data-testid="grade-expired-exam-btn"
          disabled={gradingExpired}
          onClick={() => void gradeExpired()}
        >
          {gradingExpired ? copy('正在提交评分…', 'Submitting for grading…') : copy('对已保存作答进行评分', 'Grade saved answers')}
        </button>
      ) : null}
      <Link className={expired && hasSavedAnswers ? 'ia-exam-button' : 'ia-exam-button ia-exam-primary'} to={examHref(undefined, false, positiveId(attempt.origin_session_id) ?? routeSession)}>{copy('重新组卷', 'Configure another paper')}</Link>
      <Link className="ia-exam-button" to={chatHref(attempt.origin_session_id ?? routeSession)}>{copy('返回对话', 'Return to chat')}</Link>
    </div>
  </section></main>;
}

export default function ExamWorkspace() {
  const { attemptId } = useParams();
  const { pathname } = useLocation();
  const [search] = useSearchParams();
  const sessionId = positiveId(search.get('session'));
  const skillKey = search.get('skill')?.trim() || undefined;
  const topic = search.get('topic')?.trim() || skillKey || undefined;
  const sourceNoteId = positiveId(search.get('note_id'));
  const rawPhase = search.get('phase')?.trim().toLowerCase();
  const examPhase: 'pre' | 'post' | undefined =
    sourceNoteId && (rawPhase === 'pre' || rawPhase === 'post') ? rawPhase : undefined;
  const id = positiveId(attemptId);
  return <div className="ia-exam ia-exam-workspace">
    {attemptId && !id ? <Navigate replace to={examHref(undefined, false, sessionId)} />
      : id ? <AttemptPage key={`${id}${/\/report\/?$/.test(pathname) ? '/report' : ''}`} id={id}
          reportRoute={/\/report\/?$/.test(pathname)} session={sessionId} />
        : <ConfigurationPage key={`${sessionId ?? ''}:${skillKey ?? ''}:${topic ?? ''}:${sourceNoteId ?? ''}:${examPhase ?? ''}`} sessionId={sessionId} topic={topic} skillKey={skillKey} sourceNoteId={sourceNoteId} examPhase={examPhase} />}
  </div>;
}
