import { useState } from "react";
import type {
  RsiExperimentStatus,
  RsiLedgerData,
  RsiOverviewData,
} from "../../api/devTelemetry";
import { SkeletonRows } from "../kit/MotionFeedback";
import { judgeDimensionLabel, sourceLabel, statusLabel } from "./consoleLabels";
import { RsiExperimentCard } from "./RsiExperimentCard";
import { RsiExperimentCreateForm } from "./RsiExperimentCreateForm";
import { RsiFlywheelOverview } from "./RsiFlywheelOverview";
import {
  ACTIVE_STATUSES,
  domainLabel,
  fmtPct,
  fmtScore,
  fmtShortTime,
  fmtTokens,
  statusPillClass,
  type RsiCreatePayload,
} from "./rsiHelpers";

export type { RsiCreatePayload };

interface RsiLabTabProps {
  overview: RsiOverviewData | null;
  ledger?: RsiLedgerData | null;
  loading: boolean;
  onTransition: (
    expId: number,
    targetStatus: RsiExperimentStatus,
    reason?: string,
  ) => Promise<void>;
  onCreateExperiment?: (payload: RsiCreatePayload) => Promise<void>;
  onRefresh: () => void;
  onCopyPullCommand: () => void;
}

export function RsiLabTab({
  overview,
  ledger,
  loading,
  onTransition,
  onCreateExperiment,
  onRefresh,
  onCopyPullCommand,
}: RsiLabTabProps) {
  const [busyExpId, setBusyExpId] = useState<number | null>(null);
  const [confirmRollbackId, setConfirmRollbackId] = useState<number | null>(null);
  const [createOpen, setCreateOpen] = useState(false);

  const judge = overview?.online_judge;
  const fuse = judge?.safety_fuse;
  const experiments = overview?.experiments ?? [];
  const activeExperiments = experiments.filter((e) => ACTIVE_STATUSES.has(e.status));
  const lowEvals = overview?.low_score_evals ?? [];

  const queue = judge?.queue_by_status ?? {};
  const pendingCount =
    (queue.QUEUED ?? queue.pending ?? 0) + (queue.RUNNING ?? queue.running ?? 0);
  const completedCount = queue.COMPLETED ?? queue.done ?? 0;
  const skippedFuseCount = queue.SKIPPED_FUSE ?? queue.skipped_fuse ?? 0;
  const skippedNoKeyCount = queue.SKIPPED_NO_KEY ?? fuse?.skipped_no_key_jobs ?? 0;
  const failedCount = queue.FAILED ?? queue.failed ?? 0;

  const judgeConfigured = fuse?.judge_configured !== false;
  const dailyTokens = fuse?.daily_tokens ?? 0;
  const dailyMaxTokens = fuse?.daily_max_tokens ?? 2_000_000;

  const ledgerSummary = ledger?.summary;
  const domainCooldowns = ledger?.domain_cooldowns ?? [];
  const ledgerRuns = ledger?.runs ?? [];

  async function handleAction(
    expId: number,
    targetStatus: RsiExperimentStatus,
    reason?: string,
  ) {
    setBusyExpId(expId);
    try {
      await onTransition(expId, targetStatus, reason);
      setConfirmRollbackId(null);
    } finally {
      setBusyExpId(null);
    }
  }

  return (
    <div className="cp-dev-main-col cp-dev-rsi-root" data-testid="dev-view-rsi">
      {/* 4-Stage SOTA RSI Flywheel Status Strip */}
      <RsiFlywheelOverview overview={overview} ledger={ledger} />

      {/* Top 4 KPI strip */}
      <div className="cp-dev-kpi-grid cp-dev-rsi-kpi-grid">
        <article className="cp-dev-kpi-card" data-testid="rsi-kpi-judge">
          <span className="cp-dev-kpi-label">在线评委综合评分</span>
          <strong className="cp-dev-kpi-value cp-dev-tabular">
            {fmtScore(judge?.avg_overall_score)} / 5.0
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            已评 {judge?.total_evaluated ?? 0} 条 · 同源裁判占比{" "}
            {fmtPct(judge?.same_family_ratio)}
          </span>
        </article>

        <article className="cp-dev-kpi-card" data-testid="rsi-kpi-fuse">
          <span className="cp-dev-kpi-label">评委用量限制</span>
          <strong className="cp-dev-kpi-value">
            <span
              className={`cp-dev-status-pill ${
                fuse?.tripped ? "is-err" : !judgeConfigured ? "is-warn" : "is-ok"
              }`}
              data-testid="rsi-fuse-badge"
            >
              <span className="cp-dev-dot" />
              {fuse?.tripped
                ? `已熔断 (${fuse.reason || "limit"})`
                : !judgeConfigured
                  ? "未配置 Judge Key"
                  : "运行正常"}
            </span>
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            近1h {fuse?.hourly_calls ?? 0} / {fuse?.hourly_max_calls ?? 200} 次 · 今日{" "}
            {fmtTokens(dailyTokens)} / {fmtTokens(dailyMaxTokens)} tok
          </span>
        </article>

        <article className="cp-dev-kpi-card" data-testid="rsi-kpi-queue">
          <span className="cp-dev-kpi-label">异步评测队列</span>
          <strong className="cp-dev-kpi-value cp-dev-tabular">{pendingCount} 待处理</strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            完成 {completedCount} · 熔断 {skippedFuseCount} · 无Key跳过 {skippedNoKeyCount} · 失败{" "}
            {failedCount}
          </span>
        </article>

        <article className="cp-dev-kpi-card" data-testid="rsi-kpi-experiments">
          <span className="cp-dev-kpi-label">灰度实验与进化台账</span>
          <strong className="cp-dev-kpi-value cp-dev-tabular">
            {activeExperiments.length} 进行中
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            总实验 {experiments.length} 项 · 台账保留 {ledgerSummary?.keep ?? 0} /{" "}
            {ledgerSummary?.total ?? 0} · 冷却域 {ledgerSummary?.cooldown_domains ?? 0}
          </span>
        </article>
      </div>

      {/* 4D Dimension Averages + Top Failure Tags */}
      <section className="cp-dev-card">
        <div className="cp-dev-card-head">
          <div>
            <h3>Online Judge 4D 维度与高频失分标签</h3>
            <span className="cp-dev-card-sub">
              后台异步评估伴学对话、出卷、测评评分与语音复盘，分数只代表已评样本。
            </span>
          </div>
          <div className="cp-dev-action-row">
            {onCreateExperiment && (
              <button
                type="button"
                className="cp-dev-btn is-primary"
                data-testid="rsi-open-create-btn"
                onClick={() => setCreateOpen((v) => !v)}
              >
                {createOpen ? "收起表单" : "+ 新建 Tier 1 实验"}
              </button>
            )}
            <button type="button" className="cp-dev-btn" onClick={onCopyPullCommand}>
              复制 rsi_cli pull 命令
            </button>
            <button type="button" className="cp-dev-btn" disabled={loading} onClick={onRefresh}>
              刷新实验台
            </button>
          </div>
        </div>

        {createOpen && onCreateExperiment && (
          <RsiExperimentCreateForm
            onSubmit={onCreateExperiment}
            onCancel={() => setCreateOpen(false)}
          />
        )}

        <div className="cp-dev-rsi-dim-strip">
          {loading && !overview ? (
            <SkeletonRows rows={1} compact label="正在加载维度评分…" />
          ) : Object.entries(judge?.dimension_averages ?? {}).length === 0 ? (
            <span className="cp-dev-card-sub">暂无维度评分数据</span>
          ) : (
            Object.entries(judge?.dimension_averages ?? {}).map(([dim, score]) => (
              <div key={dim} className="cp-dev-rsi-dim-chip cp-dev-tabular" title={dim}>
                <span className="cp-dev-rsi-dim-name">{judgeDimensionLabel(dim)}</span>
                <strong>{score.toFixed(2)}</strong>
              </div>
            ))
          )}
        </div>

        {(judge?.top_failure_tags?.length ?? 0) > 0 && (
          <div className="cp-dev-pill-row">
            {judge!.top_failure_tags.map((item) => (
              <span key={item.tag} className="cp-dev-tag-chip cp-dev-tabular">
                {item.tag} × {item.count}
              </span>
            ))}
          </div>
        )}
      </section>

      {/* Active & Recent Experiments */}
      <section className="cp-dev-card" data-testid="rsi-experiments-section">
        <div className="cp-dev-card-head">
          <div>
            <h3>RSI 灰度实验与发布观察期（Control vs Canary）</h3>
            <span className="cp-dev-card-sub">
              参数实验按会话分流。架构发布观察 24 小时，跟踪错误率、词元用量与流式首个输出耗时。
            </span>
          </div>
        </div>

        {loading && experiments.length === 0 ? (
          <SkeletonRows rows={3} compact label="正在加载 RSI 实验记录…" />
        ) : experiments.length === 0 ? (
          <p className="cp-dev-empty">
            暂无 RSI 实验记录，新建实验或运行 rsi-flywheel 后可在此管理放量与回滚。
          </p>
        ) : (
          <div className="cp-dev-rsi-exp-list">
            {experiments.map((exp) => (
              <RsiExperimentCard
                key={exp.id}
                exp={exp}
                isBusy={busyExpId === exp.id}
                isConfirming={confirmRollbackId === exp.id}
                onAction={handleAction}
                onArmRollback={setConfirmRollbackId}
              />
            ))}
          </div>
        )}
      </section>

      {/* Git Dual-Ledger & Domain Cooldown Table */}
      <section className="cp-dev-card" data-testid="rsi-ledger-section">
        <div className="cp-dev-card-head">
          <div>
            <h3>Git 双账本与域冷却状态（docs/rsi/ledger.jsonl）</h3>
            <span className="cp-dev-card-sub">
              连续放弃两次或回滚一次后，对应领域进入冷却期。
            </span>
          </div>
          {ledgerSummary && (
            <div className="cp-dev-pill-row">
              <span className="cp-dev-status-pill is-ok cp-dev-tabular">
                保留 {ledgerSummary.keep}
              </span>
              <span className="cp-dev-tag-chip cp-dev-tabular">
                放弃 {ledgerSummary.discarded}
              </span>
              <span
                className={`cp-dev-status-pill ${
                  ledgerSummary.rolled_back > 0 ? "is-err" : ""
                } cp-dev-tabular`}
              >
                回滚 {ledgerSummary.rolled_back}
              </span>
            </div>
          )}
        </div>

        {domainCooldowns.length > 0 && (
          <div className="cp-dev-rsi-cooldown-grid" data-testid="rsi-domain-cooldowns">
            {domainCooldowns.map((dc) => (
              <div
                key={dc.domain}
                className={`cp-dev-rsi-cooldown-chip${dc.in_cooldown ? " is-cooling" : ""}`}
              >
                <div className="cp-dev-rsi-cooldown-top">
                  <strong>{domainLabel(dc.domain)}</strong>
                  <span className={`cp-dev-status-pill ${dc.in_cooldown ? "is-err" : "is-ok"}`}>
                    {dc.in_cooldown ? "冷却中" : "可进化"}
                  </span>
                </div>
                <span className="cp-dev-card-sub cp-dev-tabular">
                  保留 {dc.keep_count}/{dc.total_runs} · 最近 {statusLabel(dc.last_verdict)} (
                  {dc.last_run_id || "--"})
                </span>
              </div>
            ))}
          </div>
        )}

        {loading && !ledger ? (
          <SkeletonRows rows={3} compact label="正在加载 Git 双账本…" />
        ) : ledgerRuns.length === 0 ? (
          <p className="cp-dev-empty">
            暂无 Git RSI 双账本历史记录（仓库中尚未生成 docs/rsi/ledger.jsonl 条目）。
          </p>
        ) : (
          <div className="cp-dev-table-wrap">
            <table className="cp-dev-table">
              <thead>
                <tr>
                  <th>Run ID</th>
                  <th>进化域</th>
                  <th>裁决</th>
                  <th>假设 / 摘要</th>
                  <th>指标变化</th>
                </tr>
              </thead>
              <tbody>
                {ledgerRuns.slice(0, 15).map((run, idx) => {
                  const verdict = String(run.verdict || run.status || "UNKNOWN").toUpperCase();
                  const dom = String(run.domain || run.target_domain || "--");
                  const delta = String(run.metric_delta || run.delta || run.notes || "--");
                  return (
                    <tr key={`${run.run_id || idx}`}>
                      <td className="cp-dev-tabular cp-dev-mono">
                        {String(run.run_id || "—")}
                      </td>
                      <td>
                        <span className="cp-dev-tag-chip">{domainLabel(dom)}</span>
                      </td>
                      <td>
                        <span className={`cp-dev-status-pill ${statusPillClass(verdict)}`}>
                          {statusLabel(verdict)}
                        </span>
                      </td>
                      <td>
                        <details>
                          <summary>查看实验原文</summary>
                          {String(run.hypothesis || run.title || "--")}
                        </details>
                      </td>
                      <td className="cp-dev-tabular">{delta}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Low-Score Eval Queue */}
      <section className="cp-dev-card" data-testid="rsi-low-score-section">
        <div className="cp-dev-card-head">
          <div>
            <h3>低分待优化样本队列（Overall Score &lt; 3.0）</h3>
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
                  <th>目标</th>
                  <th>评分</th>
                  <th>失分标签</th>
                  <th>评委理由</th>
                  <th>变体</th>
                </tr>
              </thead>
              <tbody>
                {lowEvals.map((ev) => (
                  <tr key={ev.id}>
                    <td className="cp-dev-tabular">{fmtShortTime(ev.created_at)}</td>
                    <td>{sourceLabel(ev.target_kind)}</td>
                    <td className="cp-dev-tabular">{ev.target_id}</td>
                    <td className="cp-dev-tabular">
                      <span className="cp-dev-status-pill is-err">
                        {ev.overall_score.toFixed(1)}
                      </span>
                    </td>
                    <td>
                      <div className="cp-dev-pill-row">
                        {ev.failure_tags.map((t) => (
                          <span key={t} className="cp-dev-tag-chip">
                            {t}
                          </span>
                        ))}
                      </div>
                    </td>
                    <td>{ev.rationale}</td>
                    <td className="cp-dev-tabular">{ev.variant || "--"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
