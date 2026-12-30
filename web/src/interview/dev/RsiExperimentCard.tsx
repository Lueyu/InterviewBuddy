import type {
  RsiCohortMetrics,
  RsiExperimentItem,
  RsiExperimentStatus,
} from "../../api/devTelemetry";
import { rollbackReasonLabel, statusLabel } from "./consoleLabels";
import {
  domainLabel,
  fmtMs,
  fmtPct,
  fmtScore,
  fmtTokens,
  nextPromoteStage,
  statusPillClass,
} from "./rsiHelpers";

function CohortCell({ cohort, label }: { cohort: RsiCohortMetrics; label: string }) {
  return (
    <div className="cp-dev-rsi-cohort">
      <div className="cp-dev-rsi-cohort-head">
        <strong>{label}</strong>
        <span className="cp-dev-card-sub cp-dev-tabular">
          {cohort.calls} calls
          {typeof cohort.distinct_sessions === "number" && cohort.distinct_sessions > 0
            ? ` · ${cohort.distinct_sessions} 会话`
            : ""}
        </span>
      </div>
      <div className="cp-dev-rsi-cohort-metrics cp-dev-tabular">
        <div>
          <span>错误率</span>
          <strong>{fmtPct(cohort.error_rate_pct)}</strong>
        </div>
        <div>
          <span>P95 TTFT</span>
          <strong>{fmtMs(cohort.p95_ttft_ms)}</strong>
        </div>
        <div>
          <span>Judge 均分</span>
          <strong>{fmtScore(cohort.judge_avg_score)}</strong>
        </div>
        <div>
          <span>单次 Token</span>
          <strong>{fmtTokens(cohort.avg_total_tokens)}</strong>
        </div>
        <div>
          <span>点踩率</span>
          <strong>{fmtPct(cohort.feedback_down_rate_pct)}</strong>
        </div>
      </div>
    </div>
  );
}

interface RsiExperimentCardProps {
  exp: RsiExperimentItem;
  isBusy: boolean;
  isConfirming: boolean;
  onAction: (expId: number, targetStatus: RsiExperimentStatus, reason?: string) => Promise<void>;
  onArmRollback: (expId: number | null) => void;
}

export function RsiExperimentCard({
  exp,
  isBusy,
  isConfirming,
  onAction,
  onArmRollback,
}: RsiExperimentCardProps) {
  const nextStage = nextPromoteStage(exp);
  const canRollback = exp.status !== "COMPLETED" && exp.status !== "ROLLED_BACK";
  const comp = exp.comparison;
  const controlLabel =
    exp.tier === "tier1_config"
      ? "Control (Baseline)"
      : `Baseline (${exp.baseline_release_sha?.slice(0, 7) || "prev"})`;
  const canaryLabel =
    exp.tier === "tier1_config"
      ? `Canary (${exp.traffic_pct}%)`
      : `Candidate (${exp.release_sha?.slice(0, 7) || "curr"})`;

  return (
    <article className="cp-dev-rsi-exp-card" data-testid={`rsi-exp-card-${exp.id}`}>
      <div className="cp-dev-rsi-exp-head">
        <div className="cp-dev-rsi-exp-meta">
          <span className="cp-dev-tag-chip">
            {exp.tier === "tier1_config" ? "Tier 1 参数灰度" : "Tier 2 架构发布"}
          </span>
          <span className={`cp-dev-status-pill ${statusPillClass(exp.status)}`}>
            <span className="cp-dev-dot" />
            {statusLabel(exp.status)}
          </span>
          <strong className="cp-dev-rsi-exp-slug">{exp.slug}</strong>
          <span className="cp-dev-card-sub">{domainLabel(exp.target_domain)}</span>
        </div>

        <div className="cp-dev-rsi-exp-actions">
          {nextStage && (
            <button
              type="button"
              className="cp-dev-btn is-primary"
              disabled={isBusy}
              data-testid={`rsi-exp-promote-${exp.id}`}
              onClick={() => void onAction(exp.id, nextStage.status)}
            >
              {nextStage.label}
            </button>
          )}
          {canRollback && !isConfirming && (
            <button
              type="button"
              className="cp-dev-btn is-danger"
              disabled={isBusy}
              data-testid={`rsi-exp-rollback-${exp.id}`}
              onClick={() => onArmRollback(exp.id)}
            >
              紧急回滚
            </button>
          )}
          {canRollback && isConfirming && (
            <>
              <button
                type="button"
                className="cp-dev-btn is-danger"
                disabled={isBusy}
                data-testid={`rsi-exp-confirm-rollback-${exp.id}`}
                onClick={() =>
                  void onAction(
                    exp.id,
                    "ROLLED_BACK",
                    "owner_console_emergency_rollback",
                  )
                }
              >
                确认回滚
              </button>
              <button
                type="button"
                className="cp-dev-btn"
                disabled={isBusy}
                onClick={() => onArmRollback(null)}
              >
                取消
              </button>
            </>
          )}
        </div>
      </div>

      <p className="cp-dev-rsi-exp-hyp">{exp.hypothesis}</p>

      {exp.rollback_reason && (
        <div className="cp-dev-rsi-rollback-banner">回滚原因：{rollbackReasonLabel(exp.rollback_reason)}</div>
      )}

      {comp && (
        <div className="cp-dev-rsi-compare-grid">
          <CohortCell cohort={comp.control} label={controlLabel} />
          <CohortCell cohort={comp.canary} label={canaryLabel} />
          <div className="cp-dev-rsi-delta-bar cp-dev-tabular">
            <span>
              Δ错误率:{" "}
              <strong>
                {comp.deltas.error_rate_pp === null
                  ? "--"
                  : `${comp.deltas.error_rate_pp >= 0 ? "+" : ""}${comp.deltas.error_rate_pp}pp`}
              </strong>
            </span>
            <span>
              ΔJudge:{" "}
              <strong>
                {comp.deltas.judge_score_delta === null
                  ? "--"
                  : `${comp.deltas.judge_score_delta >= 0 ? "+" : ""}${comp.deltas.judge_score_delta}`}
              </strong>
            </span>
            <span>
              TTFT 倍率:{" "}
              <strong>
                {comp.deltas.p95_ttft_ratio === null ? "--" : `${comp.deltas.p95_ttft_ratio}x`}
              </strong>
            </span>
            <span>
              Token 倍率:{" "}
              <strong>
                {comp.deltas.avg_tokens_ratio == null ? "--" : `${comp.deltas.avg_tokens_ratio}x`}
              </strong>
            </span>
          </div>
        </div>
      )}
    </article>
  );
}
