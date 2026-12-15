import { sourceLabel, statusLabel } from "./consoleLabels";
import { useState, type FormEvent } from "react";
import type {
  RsiCohortMetrics,
  RsiExperimentItem,
  RsiExperimentStatus,
  RsiLedgerData,
  RsiOverviewData,
} from "../../api/devTelemetry";

export type RsiTargetDomain =
  | "prompt"
  | "react"
  | "rag"
  | "routing"
  | "workflow"
  | "scoring"
  | "voice"
  | "edge"
  | "bugfix"
  | "feedback";

export interface RsiCreatePayload {
  slug: string;
  tier: "tier1_config" | "tier2_release";
  target_domain: RsiTargetDomain;
  hypothesis: string;
  override_payload?: Record<string, unknown>;
}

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

const ACTIVE_STATUSES = new Set<RsiExperimentStatus>([
  "DEV_ONLY",
  "CANARY_10",
  "CANARY_30",
  "FULL_100",
  "SOAK",
]);

const DOMAIN_OPTIONS: { value: RsiTargetDomain; label: string }[] = [
  { value: "prompt", label: "提示词" },
  { value: "rag", label: "检索重排" },
  { value: "react", label: "工具编排" },
  { value: "routing", label: "意图路由" },
  { value: "scoring", label: "考核判分" },
  { value: "voice", label: "语音模拟面" },
  { value: "edge", label: "本地边缘通道" },
  { value: "workflow", label: "业务流" },
  { value: "feedback", label: "用户反馈" },
  { value: "bugfix", label: "缺陷修复" },
];

function domainLabel(domain: string) {
  return DOMAIN_OPTIONS.find((option) => option.value === domain)?.label ?? "其他";
}

function nextPromoteStage(exp: RsiExperimentItem): {
  status: RsiExperimentStatus;
  label: string;
} | null {
  if (exp.tier === "tier2_release") {
    if (exp.status === "DRAFT") return { status: "SOAK", label: "开始 24h 观察期" };
    if (exp.status === "SOAK") return { status: "COMPLETED", label: "确认通过并结束" };
    return null;
  }
  switch (exp.status) {
    case "DRAFT":
      return { status: "DEV_ONLY", label: "开启开发者内测" };
    case "DEV_ONLY":
      return { status: "CANARY_10", label: "放量至 10% 灰度" };
    case "CANARY_10":
      return { status: "CANARY_30", label: "放量至 30% 灰度" };
    case "CANARY_30":
      return { status: "FULL_100", label: "全量 100% 发布" };
    case "FULL_100":
      return { status: "COMPLETED", label: "标记实验完成" };
    default:
      return null;
  }
}

function statusPillClass(status: string): string {
  const s = status.toUpperCase();
  if (s === "COMPLETED" || s === "FULL_100" || s === "KEEP") return "is-ok";
  if (s === "ROLLED_BACK" || s === "FAILED") return "is-err";
  if (s === "DRAFT" || s === "DISCARDED") return "";
  return "is-warn";
}

function fmtScore(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return val.toFixed(2);
}

function fmtPct(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return `${val.toFixed(1)}%`;
}

function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val >= 1000) return `${(val / 1000).toFixed(2)}s`;
  return `${Math.round(val)}ms`;
}

function fmtTokens(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1000) return `${(val / 1000).toFixed(1)}k`;
  return String(Math.round(val));
}

function fmtShortTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}`;
}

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

  // Create Tier 1 / Tier 2 Experiment Drawer state
  const [createOpen, setCreateOpen] = useState(false);
  const [slug, setSlug] = useState("");
  const [tier, setTier] = useState<"tier1_config" | "tier2_release">("tier1_config");
  const [targetDomain, setTargetDomain] = useState<RsiTargetDomain>("rag");
  const [hypothesis, setHypothesis] = useState("");
  const [overrideText, setOverrideText] = useState("{}");
  const [createError, setCreateError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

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
  const skippedNoKeyCount =
    queue.SKIPPED_NO_KEY ?? fuse?.skipped_no_key_jobs ?? 0;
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

  async function handleCreateSubmit(e: FormEvent) {
    e.preventDefault();
    if (!onCreateExperiment) return;
    setCreateError(null);
    const cleanSlug = slug.trim().toLowerCase().replace(/[^a-z0-9._-]+/g, "-");
    if (cleanSlug.length < 3) {
      setCreateError("实验标识 Slug 至少需要 3 个字母或数字字符。");
      return;
    }
    if (hypothesis.trim().length < 5) {
      setCreateError("请填写至少 5 个字的实验假设与预期改善指标。");
      return;
    }
    let parsedOverride: Record<string, unknown> = {};
    if (overrideText.trim()) {
      try {
        const obj = JSON.parse(overrideText);
        if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
          setCreateError("Override Payload 必须是 JSON 对象。");
          return;
        }
        parsedOverride = obj as Record<string, unknown>;
      } catch {
        setCreateError("Override Payload 不是合法的 JSON 格式。");
        return;
      }
    }
    setCreating(true);
    try {
      await onCreateExperiment({
        slug: cleanSlug,
        tier,
        target_domain: targetDomain,
        hypothesis: hypothesis.trim(),
        override_payload: parsedOverride,
      });
      setSlug("");
      setHypothesis("");
      setOverrideText("{}");
      setCreateOpen(false);
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "创建实验失败");
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="cp-dev-main-col cp-dev-rsi-root" data-testid="dev-view-rsi">
      {/* Top 4 KPI strip */}
      <div className="cp-dev-kpi-grid cp-dev-rsi-kpi-grid">
        <article className="cp-dev-kpi-card" data-testid="rsi-kpi-judge">
          <span className="cp-dev-kpi-label">Online Judge 综合评分</span>
          <strong className="cp-dev-kpi-value cp-dev-tabular">
            {fmtScore(judge?.avg_overall_score)} / 5.0
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            已评 {judge?.total_evaluated ?? 0} 条 · 同源裁判占比{" "}
            {fmtPct(judge?.same_family_ratio)}
          </span>
        </article>

        <article className="cp-dev-kpi-card" data-testid="rsi-kpi-fuse">
          <span className="cp-dev-kpi-label">Judge 安全熔断器 (Token 限额)</span>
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
          <strong className="cp-dev-kpi-value cp-dev-tabular">
            {pendingCount} 待处理
          </strong>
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
          <form
            className="cp-dev-rsi-create-form"
            data-testid="rsi-create-form"
            onSubmit={(e) => void handleCreateSubmit(e)}
          >
            <div className="cp-dev-rsi-form-grid">
              <label className="cp-dev-traj-field">
                <span>实验标识 (Slug)</span>
                <input
                  type="text"
                  className="cp-dev-input"
                  data-testid="rsi-create-slug"
                  placeholder="exp-voice-rubric-v2"
                  value={slug}
                  onChange={(e) => setSlug(e.target.value)}
                  required
                />
              </label>
              <label className="cp-dev-traj-field">
                <span>实验层级</span>
                <select
                  className="cp-dev-select"
                  data-testid="rsi-create-tier"
                  value={tier}
                  onChange={(e) => setTier(e.target.value as "tier1_config" | "tier2_release")}
                >
                  <option value="tier1_config">Tier 1 参数灰度（毫秒热回滚）</option>
                  <option value="tier2_release">Tier 2 架构发布（24h Soak Watchdog）</option>
                </select>
              </label>
              <label className="cp-dev-traj-field">
                <span>目标进化域</span>
                <select
                  className="cp-dev-select"
                  data-testid="rsi-create-domain"
                  value={targetDomain}
                  onChange={(e) => setTargetDomain(e.target.value as RsiTargetDomain)}
                >
                  {DOMAIN_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <label className="cp-dev-traj-field">
              <span>实验假设与验证指标</span>
              <input
                type="text"
                className="cp-dev-input"
                data-testid="rsi-create-hypothesis"
                placeholder="例如：微调 RAG 阈值以降低无依据幻觉并保持 P95 TTFT <= 1.2x"
                value={hypothesis}
                onChange={(e) => setHypothesis(e.target.value)}
                required
              />
            </label>

            <label className="cp-dev-traj-field">
              <span>Override Payload (JSON)</span>
              <textarea
                rows={2}
                className="cp-dev-traj-textarea cp-dev-mono"
                data-testid="rsi-create-override"
                value={overrideText}
                onChange={(e) => setOverrideText(e.target.value)}
              />
            </label>

            {createError && <div className="cp-dev-error-banner">{createError}</div>}

            <div className="cp-dev-action-row">
              <button
                type="submit"
                className="cp-dev-btn is-primary"
                disabled={creating}
                data-testid="rsi-create-submit"
              >
                {creating ? "创建中…" : "创建实验草稿 (DRAFT)"}
              </button>
              <button
                type="button"
                className="cp-dev-btn"
                onClick={() => setCreateOpen(false)}
              >
                取消
              </button>
            </div>
          </form>
        )}

        <div className="cp-dev-rsi-dim-strip">
          {Object.entries(judge?.dimension_averages ?? {}).length === 0 ? (
            <span className="cp-dev-card-sub">暂无维度评分数据</span>
          ) : (
            Object.entries(judge?.dimension_averages ?? {}).map(([dim, score]) => (
              <div key={dim} className="cp-dev-rsi-dim-chip cp-dev-tabular">
                <span className="cp-dev-rsi-dim-name">{dim}</span>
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

        {experiments.length === 0 ? (
          <p className="cp-dev-empty">
            暂无 RSI 实验记录。点击上方「+ 新建 Tier 1 实验」或运行 rsi-flywheel 后可在此管理放量与回滚。
          </p>
        ) : (
          <div className="cp-dev-rsi-exp-list">
            {experiments.map((exp) => {
              const nextStage = nextPromoteStage(exp);
              const canRollback =
                exp.status !== "COMPLETED" && exp.status !== "ROLLED_BACK";
              const isBusy = busyExpId === exp.id;
              const isConfirming = confirmRollbackId === exp.id;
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
                <article
                  key={exp.id}
                  className="cp-dev-rsi-exp-card"
                  data-testid={`rsi-exp-card-${exp.id}`}
                >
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
                          onClick={() => void handleAction(exp.id, nextStage.status)}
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
                          onClick={() => setConfirmRollbackId(exp.id)}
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
                              void handleAction(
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
                            onClick={() => setConfirmRollbackId(null)}
                          >
                            取消
                          </button>
                        </>
                      )}
                    </div>
                  </div>

                  <p className="cp-dev-rsi-exp-hyp">{exp.hypothesis}</p>

                  {exp.rollback_reason && (
                    <div className="cp-dev-rsi-rollback-banner">
                      回滚原因：{exp.rollback_reason}
                    </div>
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
                            {comp.deltas.p95_ttft_ratio === null
                              ? "--"
                              : `${comp.deltas.p95_ttft_ratio}x`}
                          </strong>
                        </span>
                        <span>
                          Token 倍率:{" "}
                          <strong>
                            {comp.deltas.avg_tokens_ratio == null
                              ? "--"
                              : `${comp.deltas.avg_tokens_ratio}x`}
                          </strong>
                        </span>
                      </div>
                    </div>
                  )}
                </article>
              );
            })}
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
                  <span
                    className={`cp-dev-status-pill ${
                      dc.in_cooldown ? "is-err" : "is-ok"
                    }`}
                  >
                    {dc.in_cooldown ? "冷却中" : "可进化"}
                  </span>
                </div>
                <span className="cp-dev-card-sub cp-dev-tabular">
                  保留 {dc.keep_count}/{dc.total_runs} · 最近 {statusLabel(dc.last_verdict)} ({dc.last_run_id || "--"})
                </span>
              </div>
            ))}
          </div>
        )}

        {ledgerRuns.length === 0 ? (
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
