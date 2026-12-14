import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useLocation, useParams, useSearchParams } from 'react-router-dom';
import { useLocale } from "../../i18n";
import { api, normalizeError } from '../../api/client';
import { invalidateExamState, useAppQuery, useOptionalQueryClient } from '../../query/client';
import { examsListQuery } from '../../query/keys';
import { ErrorNotice, type ErrorLike } from '../kit/ErrorNotice';
import { ExamTuningForkDoodle } from '../kit/ConsoleArtwork';
import { useIsMobile } from '../mobile/useMobileViewport';
import { VoiceCallPod } from '../voice/VoiceCallPod';
import { ExamConfiguration } from './ExamConfiguration';
import { ExamReport } from './ExamReport';
import { TimedExam } from './TimedExam';
import { chatHref, errorMessage, examHref, positiveId, reportStatuses, useCopy, type Attempt } from './examState';
import './exam.css';

export { ExamConfiguration } from './ExamConfiguration';

type AttemptSummary = {
  id: number;
  title: string;
  kind?: string;
  status: string;
  score?: number | null;
  question_count?: number;
  origin_session_id?: number | null;
  interview_agent?: boolean;
};

function ConfigurationPage({ sessionId, topic }: { sessionId?: number; topic?: string }) {
  const copy = useCopy();
  const isMobile = useIsMobile();
  const english = useLocale() === 'en';
  const queryClient = useOptionalQueryClient();
  const [searchParams] = useSearchParams();
  const examsQuery = useAppQuery(examsListQuery());
  const [voiceMinutes, setVoiceMinutes] = useState(() => {
    const value = Number(searchParams.get("minutes"));
    return [10, 15, 25, 30, 45].includes(value) ? value : 30;
  });
  const [voicePodOpen, setVoicePodOpen] = useState(() => searchParams.get('voice') === '1');

  const { attempts, activeAttempt, activeVoiceAttempt } = useMemo(() => {
    if (!examsQuery.data) {
      return {
        attempts: undefined as AttemptSummary[] | undefined,
        activeAttempt: null as AttemptSummary | null,
        activeVoiceAttempt: null as AttemptSummary | null,
      };
    }
    const history: AttemptSummary[] = examsQuery.data.history ?? [];
    const activeWritten =
      history.find(
        attempt =>
          attempt.status === 'ACTIVE' &&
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
            (attempt.kind !== 'voice_mock' && (attempt.interview_agent || attempt.status === 'ACTIVE'))) &&
          (!sessionId || attempt.origin_session_id === sessionId || attempt.kind === 'voice_mock'),
      )
      .slice(0, 10);
    return {
      attempts: filtered,
      activeAttempt: activeWritten,
      activeVoiceAttempt: activeVoice,
    };
  }, [examsQuery.data, sessionId]);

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
            <span>{copy('● 开启全屏口述模拟面', '● Full-Screen Voice Mock')}</span>
          </button>
          <Link
            to="/twin"
            className="ib-v5-btn"
            data-testid="exam-competency-tab-link"
          >
            {copy('数字分身 & JD →', 'Digital Twin & JD →')}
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
            {activeVoiceAttempt.title} · #{activeVoiceAttempt.id}
          </h2>
          <p className="ib-v5-section-sub">
            {copy(
              '有一场尚未结束的全屏口述模拟练习，可随时恢复继续作答（不计入正式笔试成绩）。',
              'An active voice mock practice session is ready to resume (unscored practice).',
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
            {activeAttempt.title} · #{activeAttempt.id}
          </h2>
          <p className="ib-v5-section-sub">
            {copy(
              `有一份尚未交卷的答卷${
                activeAttempt.question_count ? `（共 ${activeAttempt.question_count} 题）` : ''
              }，草稿已自动保存。`,
              `An active paper${
                activeAttempt.question_count ? ` (${activeAttempt.question_count} questions)` : ''
              } is saved and ready to resume.`,
            )}
          </p>
        </div>
        <div className="ib-v5-hub-toolbar">
          <Link
            className="ib-v5-btn ib-v5-btn--primary"
            data-testid="resume-active-exam-btn"
            to={examHref(activeAttempt.id, false)}
          >
            {copy(`继续作答 #${activeAttempt.id} →`, `Resume Exam #${activeAttempt.id} →`)}
          </Link>
        </div>
      </section>
    ) : null}
    <ExamConfiguration
      sessionId={sessionId}
      topic={topic}
      onOpenVoiceMock={(minutes) => { setVoiceMinutes(minutes); setVoicePodOpen(true); }}
    />
    {isMobile ? (
      <section className="cp-m-exam-recent-wrap" data-testid="mobile-recent-exams-section">
        <div className="cp-m-exam-recent-head">
          <span>{copy('最近模拟与速测', 'Recent mocks & tests')}</span>
          <Link to="/twin" className="cp-m-inline-link" data-testid="exam-competency-tab-link">
            {copy('数字分身 & JD →', 'Digital Twin & JD →')}
          </Link>
        </div>
        {error && <ErrorNotice error={error} compact onRetry={triggerRetry} />}
        {attempts?.length ? (
          <ul className="cp-m-hairline-list">
            {attempts.slice(0, 6).map((attempt) => (
              <li key={attempt.id} className="cp-m-hairline-row">
                <Link className="cp-m-hairline-link" to={examHref(attempt.id, attempt.status !== 'ACTIVE')}>
                  <span className="cp-m-hairline-title">
                    {attempt.title}
                    {typeof attempt.score === 'number' ? ` · ${Math.round(attempt.score)}分` : ''}
                  </span>
                  <span className="cp-m-hairline-meta cp-tabular">
                    {attempt.status === 'ACTIVE' ? copy('继续作答 →', 'Resume →') : copy('查看战报 →', 'Report →')}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        ) : !error ? (
          <p className="cp-m-empty-hint">
            {copy('完成首套速测后，成绩与复盘记录会展示在这里。', 'Completed quick tests appear here.')}
          </p>
        ) : null}
      </section>
    ) : (attempts?.length || error) ? (
      <details className="ia-exam-card ia-exam-recent" open>
        <summary>{copy('最近的考核与语音面战报', 'Recent papers & voice reports')}</summary>
        {error && <ErrorNotice error={error} compact onRetry={triggerRetry} />}
        <ul>{attempts?.map(attempt => <li key={attempt.id}>
          <span>
            {attempt.title} · #{attempt.id}
            {typeof attempt.score === 'number' ? ` · ${Math.round(attempt.score)}分` : ''}
          </span>
          <Link className="ia-exam-text-button" to={examHref(attempt.id, attempt.status !== 'ACTIVE')}>
            {attempt.status === 'ACTIVE' ? copy('打开答卷', 'Open paper') : copy('查看战报', 'View report')}
          </Link>
        </li>)}</ul>
      </details>
    ) : null}
  </div>;
}

type LoadState = { kind: 'loading' } | { kind: 'error'; error: ErrorLike } | { kind: 'ready'; attempt: Attempt; receivedAt: number };

function AttemptPage({ id, reportRoute, session }: { id: number; reportRoute: boolean; session?: number }) {
  const copy = useCopy();
  const [load, setLoad] = useState<LoadState>({ kind: 'loading' });
  const [refreshError, setRefreshError] = useState<ErrorLike>(null);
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
      const err = normalizeError(failure, errorMessage(failure));
      setLoad(previous => previous.kind === 'ready' ? previous : { kind: 'error', error: err });
      setRefreshError(err);
    }
  }, [id]);

  useEffect(() => {
    void refresh();
    return () => { request.current++; };
  }, [refresh, reportRoute]);

  if (load.kind === 'loading') return <main className="ia-exam-page"><p role="status">{copy('正在读取答卷…', 'Loading paper…')}</p></main>;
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
  return <main className="ia-exam-page"><section className="ia-exam-card">
    <h1>{expired ? copy('考试时间已到', 'Time limit reached') : copy('本次作答已关闭', 'This attempt is closed')}</h1>
    <p>{expired
      ? copy('服务器保留了到期前已同步的答案。未交卷的答卷没有评分报告。', 'Answers synced before the deadline are saved. There is no report for an unsubmitted paper.')
      : copy('当前答卷没有可查看的评分报告。', 'There is no scoring report for this attempt.')}</p>
    <div className="ia-exam-actions">
      <Link className="ia-exam-button ia-exam-primary" to={examHref(undefined, false, positiveId(attempt.origin_session_id) ?? routeSession)}>{copy('重新组卷', 'Configure another paper')}</Link>
      <Link className="ia-exam-button" to={chatHref(attempt.origin_session_id ?? routeSession)}>{copy('返回对话', 'Return to chat')}</Link>
    </div>
  </section></main>;
}

export default function ExamWorkspace() {
  const { attemptId } = useParams();
  const { pathname } = useLocation();
  const [search] = useSearchParams();
  const sessionId = positiveId(search.get('session'));
  const topic = search.get('topic') ?? undefined;
  const id = positiveId(attemptId);
  return <div className="ia-exam ia-exam-workspace">
    {attemptId && !id ? <Navigate replace to={examHref(undefined, false, sessionId)} />
      : id ? <AttemptPage key={`${id}${/\/report\/?$/.test(pathname) ? '/report' : ''}`} id={id}
          reportRoute={/\/report\/?$/.test(pathname)} session={sessionId} />
        : <ConfigurationPage key={sessionId + ':' + topic} sessionId={sessionId} topic={topic} />}
  </div>;
}
