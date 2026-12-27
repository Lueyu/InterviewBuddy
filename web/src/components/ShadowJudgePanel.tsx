import React, { useState } from 'react';
import {
  getShadowReviews,
  runShadowReview,
  ShadowReviewRecord,
} from '../api/client';
import { useLocale, useT } from '../i18n';
import { humanizeInternalEnum } from '../interview/kit/EditorialProvenance';
import './shadowJudgePanel.css';

interface ShadowJudgePanelProps {
  examId: number;
  initialReviews?: ShadowReviewRecord[];
}

function formatScore(val: number | null | undefined): string {
  return val == null ? '—' : `${val}`;
}

function formatPct(val: number | null | undefined): string {
  return val == null ? '—' : `${Math.round(val * 1000) / 10}%`;
}

function formatDelta(val: number | null | undefined): { text: string; cls: string } {
  if (val == null) return { text: '—', cls: 'shadow-judge-delta-zero' };
  if (val > 0) return { text: `+${val}`, cls: 'shadow-judge-delta-pos' };
  if (val < 0) return { text: `${val}`, cls: 'shadow-judge-delta-neg' };
  return { text: '0', cls: 'shadow-judge-delta-zero' };
}

export default function ShadowJudgePanel({
  examId,
  initialReviews,
}: ShadowJudgePanelProps) {
  const t = useT();
  const english = useLocale() === 'en';
  const [route, setRoute] = useState<'default' | 'study_strong'>('default');
  const [reviews, setReviews] = useState<ShadowReviewRecord[]>(initialReviews ?? []);
  const [selectedId, setSelectedId] = useState<string | null>(
    initialReviews?.[0]?.review_id ?? null,
  );
  const [running, setRunning] = useState(false);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [historyLoaded, setHistoryLoaded] = useState(Boolean(initialReviews?.length));
  const [error, setError] = useState<string | null>(null);

  const active =
    reviews.find((r) => r.review_id === selectedId) ?? reviews[0] ?? null;

  const handleRun = async () => {
    if (running) return;
    setRunning(true);
    setError(null);
    try {
      const rec = await runShadowReview(examId, { route, use_cache: false });
      setReviews((prev) => [rec, ...prev.filter((x) => x.review_id !== rec.review_id)]);
      setSelectedId(rec.review_id);
      setHistoryLoaded(true);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRunning(false);
    }
  };

  const handleLoadHistory = async () => {
    if (loadingHistory) return;
    setLoadingHistory(true);
    setError(null);
    try {
      const resp = await getShadowReviews(examId);
      setReviews(resp.reviews);
      setSelectedId(resp.reviews[0]?.review_id ?? null);
      setHistoryLoaded(true);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingHistory(false);
    }
  };

  return (
    <section
      className="card shadow-judge-card"
      data-testid="shadow-judge-panel"
      aria-label={t('study.shadowJudgeTitle')}
    >
      <div className="shadow-judge-head">
        <div className="shadow-judge-title-wrap">
          <span className="card-title">{t('study.shadowJudgeTitle')}</span>
          <span className="shadow-judge-badge">
            {t('study.shadowJudgeReadOnlyBadge')}
          </span>
        </div>

        <div className="shadow-judge-controls">
          <select
            className="shadow-judge-select"
            aria-label={t('study.shadowJudgeRouteLabel')}
            value={route}
            onChange={(e) =>
              setRoute(e.target.value === 'study_strong' ? 'study_strong' : 'default')
            }
            disabled={running}
          >
            <option value="default">{t('study.shadowJudgeRouteDefault')}</option>
            <option value="study_strong">{t('study.shadowJudgeRouteStrong')}</option>
          </select>

          <button
            type="button"
            className="btn btn-outline"
            disabled={loadingHistory || running}
            onClick={() => void handleLoadHistory()}
          >
            {loadingHistory
              ? t('study.shadowJudgeLoadingHistory')
              : t('study.shadowJudgeLoadHistory')}
          </button>

          <button
            type="button"
            className="btn btn-primary"
            disabled={running}
            onClick={() => void handleRun()}
          >
            {running ? t('study.shadowJudgeRunning') : t('study.shadowJudgeRunBtn')}
          </button>
        </div>
      </div>

      <p className="hint" style={{ marginTop: 0, marginBottom: active || error ? 12 : 0 }}>
        {t('study.shadowJudgeSubtitle')}
      </p>

      {error && (
        <div className="demo-banner demo-banner-err" role="alert" style={{ marginBottom: 12 }}>
          {t('study.shadowJudgeFailed', { reason: error })}
        </div>
      )}

      {historyLoaded && !active && !error && (
        <p className="hint" style={{ margin: '8px 0 0' }}>
          {t('study.shadowJudgeNoHistory')}
        </p>
      )}

      {active && (
        <>
          {(active.config_changed_detected || active.non_official_source) && (
            <div className="shadow-judge-notice" data-testid="shadow-config-notice">
              <span>
                {active.config_changed_detected
                  ? t('study.shadowJudgeConfigChangedNotice')
                  : t('study.shadowJudgeNonOfficialNotice')}
              </span>
            </div>
          )}

          <div className="shadow-judge-kpis">
            <div className="shadow-judge-kpi">
              <div className="shadow-judge-kpi-label">
                {t('study.shadowJudgeScoreCompare')}
              </div>
              <div className="shadow-judge-kpi-val">
                {formatScore(active.metrics.official_score_100)} →{' '}
                {formatScore(active.metrics.shadow_score_100)}
              </div>
              <div className="shadow-judge-kpi-sub">
                {active.model || active.route}
              </div>
            </div>

            <div className="shadow-judge-kpi">
              <div className="shadow-judge-kpi-label">{t('study.shadowJudgeMae')}</div>
              <div className="shadow-judge-kpi-val">
                {active.metrics.mean_abs_error == null
                  ? '—'
                  : `${active.metrics.mean_abs_error} pts`}
              </div>
              <div className="shadow-judge-kpi-sub">
                {t('study.shadowJudgeMaxError', {
                  max: formatScore(active.metrics.max_abs_error),
                })}
              </div>
            </div>

            <div className="shadow-judge-kpi">
              <div className="shadow-judge-kpi-label">
                {t('study.shadowJudgeAgreement')}
              </div>
              <div className="shadow-judge-kpi-val">
                {formatPct(active.metrics.verdict_agreement_rate)}
              </div>
              <div className="shadow-judge-kpi-sub">
                {t('study.shadowJudgeComparedCount', {
                  compared: active.metrics.compared_count,
                  total: active.metrics.question_count,
                })}
              </div>
            </div>

            <div className="shadow-judge-kpi">
              <div className="shadow-judge-kpi-label">
                {t('study.shadowJudgeWithin1Pt')}
              </div>
              <div className="shadow-judge-kpi-val">
                {formatPct(active.metrics.within_1pt_rate)}
              </div>
              <div className="shadow-judge-kpi-sub">
                {active.judge_version || 'judge'}
              </div>
            </div>
          </div>

          <div className="shadow-judge-table-wrap">
            <table className="shadow-judge-table">
              <thead>
                <tr>
                  <th>{t('study.shadowJudgeColQuestion')}</th>
                  <th>{t('study.shadowJudgeColType')}</th>
                  <th>{t('study.shadowJudgeColOfficial')}</th>
                  <th>{t('study.shadowJudgeColShadow')}</th>
                  <th>{t('study.shadowJudgeColDelta')}</th>
                  <th>{t('study.shadowJudgeColReasoning')}</th>
                </tr>
              </thead>
              <tbody>
                {active.questions.map((q) => {
                  const delta = formatDelta(q.delta_points);
                  return (
                    <tr key={q.order_no}>
                      <td>
                        <b>Q{q.order_no}</b> · {q.title}
                      </td>
                      <td>{humanizeInternalEnum(q.qtype, english)}</td>
                      <td>
                        {formatScore(q.official_points)}/{formatScore(q.max_points)}
                        {q.official_verdict ? ` (${humanizeInternalEnum(q.official_verdict, english)})` : ''}
                      </td>
                      <td>
                        {formatScore(q.shadow_points)}/{formatScore(q.max_points)}
                        {q.shadow_verdict ? ` (${humanizeInternalEnum(q.shadow_verdict, english)})` : ''}
                      </td>
                      <td className={delta.cls}>{delta.text}</td>
                      <td>{q.reasoning || '—'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="shadow-judge-foot">
            <div className="shadow-judge-history">
              {reviews.map((rev, idx) => (
                <button
                  key={rev.review_id}
                  type="button"
                  title={rev.review_id}
                  className={`shadow-judge-pill ${
                    rev.review_id === active.review_id ? 'is-active' : ''
                  }`}
                  onClick={() => setSelectedId(rev.review_id)}
                >
                  {humanizeInternalEnum(rev.route, english)} #{idx + 1}
                </button>
              ))}
            </div>
            <span className="shadow-judge-immutable">
              {t('study.shadowJudgeImmutableProof')}
            </span>
          </div>
        </>
      )}
    </section>
  );
}
