import type { RsiOverviewData } from "../../api/devTelemetry";
import { judgeFailureTagLabel, sourceLabel, variantLabel } from "./consoleLabels";
import { fmtShortTime } from "./rsiHelpers";

type LowEvalItem = RsiOverviewData["low_score_evals"][number];

export function RsiLowScoreQueueCard({
  lowEvals,
  onOpenTrace,
}: {
  lowEvals: LowEvalItem[];
  onOpenTrace?: (traceRef: string) => void;
}) {
  return (
    <section className="cp-dev-card" data-testid="rsi-low-score-section">
      <div className="cp-dev-card-head">
        <div>
          <h3>低分待优化样本队列（综合评分 &le; 3.0）</h3>
          <span className="cp-dev-card-sub">
            直接作为下一轮 RSI 飞轮的输入证据（脱敏，不含用户原文）
          </span>
        </div>
      </div>

      {lowEvals.length === 0 ? (
        <p className="cp-dev-empty">当前时间窗口内无低分样本，在线质量表现稳定。</p>
      ) : (
        <div className="cp-dev-table-wrap">
          <table className="cp-dev-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>场景</th>
                <th>评分</th>
                <th>失分标签</th>
                <th>评委理由</th>
                <th>变体</th>
                <th className="is-right">样本现场</th>
              </tr>
            </thead>
            <tbody>
              {lowEvals.map((ev) => (
                <tr
                  key={ev.id}
                  className={ev.trace_ref && onOpenTrace ? "is-clickable" : ""}
                  onClick={() => ev.trace_ref && onOpenTrace?.(ev.trace_ref)}
                >
                  <td className="cp-dev-tabular">{fmtShortTime(ev.created_at)}</td>
                  <td>{sourceLabel(ev.target_kind)}</td>
                  <td className="cp-dev-tabular">
                    <span className="cp-dev-status-pill is-err">{ev.overall_score.toFixed(1)}</span>
                  </td>
                  <td>
                    <div className="cp-dev-pill-row">
                      {ev.failure_tags.map((t) => (
                        <span key={t} className="cp-dev-tag-chip">
                          {judgeFailureTagLabel(t)}
                        </span>
                      ))}
                    </div>
                  </td>
                  <td>{ev.rationale}</td>
                  <td className="cp-dev-tabular">{variantLabel(ev.variant)}</td>
                  <td className="is-right">
                    {ev.trace_ref && onOpenTrace ? (
                      <button
                        type="button"
                        className="cp-dev-trace-pill cp-dev-tabular"
                        data-testid={`rsi-low-eval-trace-${ev.id}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          onOpenTrace(ev.trace_ref!);
                        }}
                      >
                        {ev.trace_ref} →
                      </button>
                    ) : (
                      <span className="cp-dev-cell-muted">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
