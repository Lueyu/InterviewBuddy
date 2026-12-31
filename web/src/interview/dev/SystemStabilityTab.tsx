import type { SystemStabilityData } from "../../api/devTelemetry";
import { SkeletonGrid, SkeletonRows } from "../kit/MotionFeedback";
import {
  alertMonitorLabel,
  alertStatusLabel,
  alertStatusTone,
  obsTableLabel,
  providerDisplayLabel,
  providerErrorLabel,
  queueNameLabel,
} from "./consoleLabels";
import { fmtCny, fmtMs, fmtNum, fmtPct } from "./devTelemetryHelpers";

interface SystemStabilityTabProps {
  data: SystemStabilityData | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onOpenTrace: (traceRef: string) => void;
}

function rowActivate(e: React.KeyboardEvent, fn: () => void) {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    fn();
  }
}

export function SystemStabilityTab({
  data,
  loading,
  error,
  onRetry,
  onOpenTrace,
}: SystemStabilityTabProps) {
  if (loading && !data) {
    return (
      <div className="cp-dev-page-stack" data-testid="dev-view-stability">
        <SkeletonGrid cards={4} />
        <SkeletonRows rows={6} />
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="cp-dev-card" data-testid="dev-view-stability">
        <div className="cp-dev-alert-box is-err">
          <div className="cp-dev-alert-title">加载系统稳定性与并发数据失败</div>
          <p className="cp-dev-alert-copy">{error}</p>
          <button type="button" className="cp-dev-btn" onClick={onRetry}>
            重新加载
          </button>
        </div>
      </div>
    );
  }

  const http = data?.http;
  const conc = data?.concurrency;
  const db = data?.database;
  const host = data?.host;
  const qa = data?.queues_and_alerts;
  const ef = data?.edge_fleet;
  const storage = data?.storage;
  const spend = data?.spend_fuse;
  const sec = data?.security_guardrails;

  const total429 =
    (conc?.study_capacity_429 ?? 0) +
    (conc?.rate_limit_429?.read ?? 0) +
    (conc?.rate_limit_429?.write ?? 0) +
    (conc?.rate_limit_429?.llm ?? 0);
  const rssMb = host?.process_rss_mb ?? null;
  const rssPct = rssMb != null && host?.host_ram_budget_mb ? (100 * rssMb) / host.host_ram_budget_mb : null;
  const spendToday = spend?.spent_cny ?? spend?.today_cny ?? null;
  const spendLimit = spend?.daily_limit_cny !== undefined ? spend.daily_limit_cny : (spend?.limit_cny ?? null);
  const spendPct = spendToday != null && spendLimit != null && spendLimit > 0 ? (100 * spendToday) / spendLimit : null;
  const spendQueryFailed = spend?.reason === "spend_fuse_query_failed" || spend?.tripped === null;
  const alertsTotal = qa?.alerts?.total_monitors ?? 0;
  const alertsFiring = qa?.alerts?.active_firing ?? 0;
  const alertsStaleOrUnknown = (qa?.alerts?.monitors ?? []).some(
    (m) => String(m.observation || "").toUpperCase() === "UNKNOWN",
  );
  const alertsTone =
    alertsFiring > 0 ? "is-err" : alertsTotal === 0 || alertsStaleOrUnknown ? "is-warn" : "is-ok";
  const alertsHeadline =
    alertsFiring > 0
      ? `告警 ${alertsFiring}`
      : alertsTotal === 0
        ? "待巡检"
        : alertsStaleOrUnknown
          ? "部分巡检过期"
          : "告警 正常";
  const winLabel = data?.window_days === 1 ? "24h" : `${data?.window_days ?? 14}d`;

  const storageTables = Object.entries(storage?.tables ?? {})
    .map(([name, info]) => ({ name, mb: Number(info?.total_mb ?? 0) }))
    .sort((a, b) => b.mb - a.mb);
  const topTable = storageTables[0];
  const topTablePct =
    topTable && (storage?.total_mb ?? 0) > 0 ? Math.round((1000 * topTable.mb) / (storage?.total_mb ?? 1)) / 10 : 0;

  return (
    <div className="cp-dev-page-stack" data-testid="dev-view-stability">
      {error && data && (
        <div className="cp-dev-alert-box is-err" role="alert" data-testid="stability-refresh-error">
          <div className="cp-dev-alert-title">刷新系统稳定性数据失败（当前显示上次快照）</div>
          <p className="cp-dev-alert-copy">{error}</p>
          <button type="button" className="cp-dev-btn is-sm" onClick={onRetry}>重试</button>
        </div>
      )}
      {/* 4 De-Boxed Swiss Hairline Stability KPIs */}
      <section className="cp-dev-kpi-strip" data-testid="stability-kpi-strip">
        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">HTTP 可用率 &amp; P95（本次进程启动以来）</span>
          <strong className={`cp-dev-kpi-value cp-dev-tabular ${(http?.count_5xx ?? 0) > 0 ? "is-err" : ""}`}>
            {http?.availability_pct != null ? `${http.availability_pct.toFixed(1)}%` : "--"} · {fmtMs(http?.p95_ms)}
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            5xx {http?.count_5xx ?? 0} 次 · 4xx {http?.count_4xx ?? 0} 次 · 总请求 {fmtNum(http?.total_requests)}
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">实时伴学并发 / 429 拦截</span>
          <strong className={`cp-dev-kpi-value cp-dev-tabular ${total429 > 0 ? "is-warn" : ""}`}>
            {conc?.active_study_turns ?? 0} / {conc?.global_limit ?? 12} 槽 · {total429} 次
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            单工作区上限 {conc?.workspace_limit ?? 4} · 峰值 {conc?.peak_active_study_turns ?? 0} · 容量满{" "}
            {conc?.study_capacity_429 ?? 0}
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">PG 连接池 &amp; 事件循环延迟</span>
          <strong className={`cp-dev-kpi-value cp-dev-tabular ${(db?.lock_waits ?? 0) > 0 ? "is-err" : ""}`}>
            {db?.checked_out ?? 0} / {db?.pool_size ?? "--"} ·{" "}
            {host?.event_loop_lag?.p95_ms != null ? `${host.event_loop_lag.p95_ms}ms` : "--"}
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            空闲 {db?.checked_in ?? 0} · 溢出 {db?.overflow ?? 0} · 锁等待 {db?.lock_waits ?? 0}
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">2C2G 进程内存 / 日成本熔断</span>
          <strong className={`cp-dev-kpi-value cp-dev-tabular ${spend?.tripped ? "is-err" : spendQueryFailed ? "is-warn" : "is-accent"}`}>
            {rssMb != null ? `${Math.round(rssMb)} MB` : "--"} ·{" "}
            {spendQueryFailed ? "查询异常" : spendLimit == null ? "未启用熔断" : fmtCny(spendToday)}
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            {rssPct != null ? `占 2GB 宿主机 ${rssPct.toFixed(1)}% · ` : ""}
            {spendQueryFailed
              ? "计费熔断状态读取失败"
              : spendLimit != null
                ? `日上限 ${fmtCny(spendLimit)}`
                : "未配置日费用熔断上限"}
            {spendPct != null ? ` (${spendPct.toFixed(1)}%)` : ""}
          </span>
        </article>
      </section>

      {/* Middle 2-Col Row: Concurrency/Pool/EventLoop vs Queues/Worker/Edge WSS */}
      <div className="cp-dev-two-col">
        <section className="cp-dev-card cp-dev-equal-card" data-testid="stability-concurrency-card">
          <h2 className="cp-dev-card-title">并发准入、数据库连接池与事件循环</h2>
          <div className="cp-dev-kv-rows">
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">伴学 SSE 在途槽位（全局 / 峰值）</div>
                <div className="cp-dev-cell-sub">容量满触发 429 拒绝 {conc?.study_capacity_429 ?? 0} 次</div>
              </div>
              <span className="cp-dev-tabular">
                {conc?.active_study_turns ?? 0} / {conc?.global_limit ?? 12} · 峰值 {conc?.peak_active_study_turns ?? 0}
              </span>
            </div>
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">API 共享令牌桶限流（读 / 写 / 模型）</div>
                <div className="cp-dev-cell-sub">当前活跃令牌桶 {conc?.active_rate_buckets ?? 0} 个</div>
              </div>
              <span className={`cp-dev-tabular ${total429 > 0 ? "is-warn-text" : ""}`}>
                读 {conc?.rate_limit_429?.read ?? 0} · 写 {conc?.rate_limit_429?.write ?? 0} · 模型{" "}
                {conc?.rate_limit_429?.llm ?? 0}
              </span>
            </div>
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">PostgreSQL 连接池水位</div>
                <div className="cp-dev-cell-sub cp-dev-tabular">
                  实时阻塞锁等待 {db?.lock_waits ?? 0} 条
                  {db?.pg_active_conns != null ? ` · PG 活跃 ${db.pg_active_conns} / 空闲 ${db.pg_idle_conns ?? 0}` : ""}
                </div>
              </div>
              <span className="cp-dev-tabular">
                已借出 {db?.checked_out ?? 0} · 空闲 {db?.checked_in ?? 0} · 溢出 {db?.overflow ?? 0}
              </span>
            </div>
            {(http?.slowest_routes?.length ?? 0) > 0 && (
              <div className="cp-dev-list-row">
                <div>
                  <div className="cp-dev-row-title">最慢 HTTP 路由（Top 3 P95）</div>
                  <div className="cp-dev-cell-sub cp-dev-tabular">
                    {(http?.slowest_routes ?? [])
                      .slice(0, 3)
                      .map((r) => `${r.route} ${fmtMs(r.p95_ms)} (${r.requests})`)
                      .join(" · ")}
                  </div>
                </div>
              </div>
            )}
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">Asyncio 事件循环卡顿 &amp; 进程 RSS</div>
                <div className="cp-dev-cell-sub">2C2G 安全红线 &lt; 1,400 MB</div>
              </div>
              <span className="cp-dev-tabular">
                P95 {host?.event_loop_lag?.p95_ms != null ? `${host.event_loop_lag.p95_ms}ms` : "--"} · RSS{" "}
                {rssMb != null ? `${Math.round(rssMb)} MB` : "--"}
              </span>
            </div>
          </div>
        </section>

        <section className="cp-dev-card cp-dev-equal-card" data-testid="stability-queues-card">
          <div className="cp-dev-card-head">
            <h2 className="cp-dev-card-title">后台队列、Worker 与 Edge WSS 通道</h2>
            <span
              className={`cp-dev-pill cp-dev-tabular ${alertsTone}`}
              data-testid="dev-alerts-health-pill"
            >
              {alertsHeadline} · {alertsTotal} 项巡检
            </span>
          </div>
          <div className="cp-dev-kv-rows">
            {Object.entries(qa?.queues ?? {}).map(([qName, qVal]) => {
              const failed = (qVal.counts.FAILED ?? 0) + (qVal.counts.script_failed ?? 0) + (qVal.counts.audio_failed ?? 0);
              const queued = (qVal.counts.QUEUED ?? 0) + (qVal.counts.RETRY_WAIT ?? 0);
              const running = (qVal.counts.RUNNING ?? 0) + (qVal.counts.generating ?? 0) + (qVal.counts.synthesizing ?? 0);
              const skipped = (qVal.counts.SKIPPED_FUSE ?? 0) + (qVal.counts.SKIPPED_NO_KEY ?? 0);
              return (
                <div key={qName} className="cp-dev-list-row">
                  <div>
                    <div className="cp-dev-row-title">{queueNameLabel(qName)}</div>
                    <div className={`cp-dev-cell-sub cp-dev-tabular ${failed > 0 ? "is-warn-text" : ""}`}>
                      待跑 {queued} · 运行 {running} · 失败 {failed}
                      {skipped > 0 ? ` · 跳过 ${skipped}` : ""}
                    </div>
                  </div>
                  <span className="cp-dev-tabular cp-dev-cell-muted">最老 {qVal.oldest_pending_seconds}s</span>
                </div>
              );
            })}
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">后台 Worker 心跳与 Edge WSS 舰队</div>
                <div className="cp-dev-cell-sub cp-dev-tabular">
                  Worker {qa?.worker?.alive ? `在线 (${qa.worker.age_seconds ?? 0}s)` : "待机"} · Edge{" "}
                  {ef?.online_devices ?? 0} 台在线
                  {ef?.avg_rtt_ms != null ? ` (${Math.round(ef.avg_rtt_ms)}ms RTT)` : ""}
                </div>
              </div>
              <span className={`cp-dev-tabular ${(ef?.recent_error_count ?? 0) > 0 ? "is-warn-text" : "cp-dev-cell-muted"}`}>
                端侧报错 {ef?.recent_error_count ?? 0} 次
              </span>
            </div>
          </div>
          {(qa?.alerts?.monitors?.length ?? 0) > 0 && (
            <div className="cp-dev-inline-foot" data-testid="dev-alert-monitors">
              {(qa?.alerts?.monitors ?? []).map((m) => {
                const rawStatus =
                  String(m.incident_state ?? "").trim().toUpperCase() === "ACTIVE"
                    ? "ACTIVE"
                    : m.observation || m.incident_state || "";
                const tone = alertStatusTone(rawStatus);
                return (
                  <span
                    key={m.monitor}
                    className={`cp-dev-pill ${tone}`}
                    title={m.reason || undefined}
                  >
                    {alertMonitorLabel(m.monitor)} · {alertStatusLabel(rawStatus)}
                  </span>
                );
              })}
            </div>
          )}
        </section>
      </div>

      {/* Bottom 2-Col Row: Provider Resilience vs Storage / Spend Fuse / Security */}
      <div className="cp-dev-two-col">
        <section className="cp-dev-card cp-dev-equal-card" data-testid="stability-providers-card">
          <h2 className="cp-dev-card-title">模型通道韧性与错误分布</h2>
          {(data?.providers?.length ?? 0) === 0 ? (
            <p className="cp-dev-empty-line">当前时间窗内暂无模型通道调用样本。</p>
          ) : (
            <div className="cp-dev-kv-rows">
              {(data?.providers ?? []).map((p) => {
                const errPairs = Object.entries(p.errors ?? {});
                const hasErr = errPairs.length > 0;
                return (
                  <div
                    key={p.provider}
                    className={`cp-dev-list-row ${p.sample_trace_ref ? "is-clickable" : ""}`}
                    tabIndex={p.sample_trace_ref ? 0 : undefined}
                    role={p.sample_trace_ref ? "button" : undefined}
                    onClick={() => p.sample_trace_ref && onOpenTrace(p.sample_trace_ref)}
                    onKeyDown={(e) => p.sample_trace_ref && rowActivate(e, () => onOpenTrace(p.sample_trace_ref!))}
                  >
                    <div>
                      <div className="cp-dev-row-title">
                        {providerDisplayLabel(p.provider)}
                        {p.top_models.length > 0 ? ` (${p.top_models[0]})` : ""}
                      </div>
                      <div className={`cp-dev-cell-sub ${hasErr ? "is-warn-text" : ""}`}>
                        {hasErr
                          ? errPairs.map(([k, v]) => `${providerErrorLabel(k)} ×${v}`).join(" · ")
                          : `0 报错 · ${p.calls} 次调用稳定`}
                      </div>
                    </div>
                    <div className="cp-dev-row-right cp-dev-tabular">
                      <strong>{fmtPct(p.success_rate_pct)}</strong>
                      <span className="cp-dev-cell-muted">P95 {fmtMs(p.ttft_p95_ms)}</span>
                      {p.sample_trace_ref && <span className="cp-dev-trace-pill">{p.sample_trace_ref} →</span>}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        <section className="cp-dev-card cp-dev-equal-card" data-testid="stability-guardrails-card">
          <div className="cp-dev-card-head">
            <h2 className="cp-dev-card-title">存储水位、成本熔断与安全红线</h2>
            {storage && storage.total_mb > 0 && (
              <span className={`cp-dev-pill cp-dev-tabular ${storage.total_mb >= 50 || topTablePct >= 60 ? "is-warn" : ""}`}>
                观测库 {storage.total_mb.toFixed(1)} MB · 最高占 {topTablePct}%
              </span>
            )}
          </div>
          <div className="cp-dev-kv-rows">
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">观测表体积 Top 3（{storage?.retention_days ?? 90} 天分批 TTL）</div>
                <div className="cp-dev-cell-sub cp-dev-tabular">
                  {storageTables.length > 0
                    ? storageTables
                        .slice(0, 3)
                        .map((t) => `${obsTableLabel(t.name)} ${t.mb.toFixed(1)}M`)
                        .join(" · ")
                    : "暂无体积采样"}
                </div>
              </div>
            </div>
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">站点日花销熔断器</div>
                <div className={`cp-dev-cell-sub cp-dev-tabular ${spend?.tripped ? "is-err-text" : spendQueryFailed ? "is-warn-text" : ""}`}>
                  {spendQueryFailed
                    ? "状态查询失败（非正常）"
                    : spendLimit == null
                      ? "未启用日费用熔断"
                      : `今日 ${fmtCny(spendToday)} / ${fmtCny(spendLimit)}${spend?.tripped ? " · 已触发降级熔断" : " · 降级开关未触发"}`}
                  {(spend?.degraded_features?.length ?? 0) > 0 ? `（受限：${spend?.degraded_features?.join("、")}）` : ""}
                </div>
              </div>
            </div>
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">静默无模型降级零容忍审计（近 {winLabel}）</div>
                <div
                  className={`cp-dev-cell-sub cp-dev-tabular ${(sec?.degraded_no_llm_count ?? 0) > 0 ? "is-err-text" : ""}`}
                >
                  {sec?.degraded_no_llm_count ?? 0} 次无模型降级回复
                </div>
              </div>
            </div>
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">安全与隐私边界防线（本次启动以来）</div>
                <div className="cp-dev-cell-sub cp-dev-tabular">
                  凭据脱敏 {sec?.secret_redacted_count ?? 0} · 出站拦截 {sec?.outbound_blocked_count ?? 0} · 预算拦截{" "}
                  {sec?.budget_blocked_count ?? 0} · 403 越权 {sec?.http_403_count ?? 0}
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
