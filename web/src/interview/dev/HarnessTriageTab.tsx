import { useState } from "react";
import type { HarnessTriageData } from "../../api/devTelemetry";
import { SkeletonGrid, SkeletonRows } from "../kit/MotionFeedback";
import {
  faultFamilyLabel,
  obsTableLabel,
  prefixBreakZoneLabel,
  stopReasonLabel,
} from "./consoleLabels";
import { fmtCny, fmtMs, fmtNum, fmtPct, fmtRatioPct, fmtTokens } from "./devTelemetryHelpers";

type HarnessSubPanel = "tools" | "context" | "fuse";

interface HarnessTriageTabProps {
  data: HarnessTriageData | null;
  loading: boolean;
  error: string | null;
  includeExpectedGuard: boolean;
  onToggleExpectedGuard: () => void;
  onRetry: () => void;
  onExportBundle: () => void;
  exportBusy: boolean;
  onOpenTrace: (traceRef: string) => void;
  onOpenStability?: () => void;
}

function rowActivate(e: React.KeyboardEvent, fn: () => void) {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    fn();
  }
}

export function HarnessTriageTab({
  data,
  loading,
  error,
  includeExpectedGuard,
  onToggleExpectedGuard,
  onRetry,
  onExportBundle,
  exportBusy,
  onOpenTrace,
  onOpenStability,
}: HarnessTriageTabProps) {
  const [subPanel, setSubPanel] = useState<HarnessSubPanel>("tools");

  if (loading && !data) {
    return (
      <div className="cp-dev-page-stack" data-testid="dev-view-overview">
        <SkeletonGrid cards={4} />
        <SkeletonRows rows={6} />
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="cp-dev-card" data-testid="dev-view-overview">
        <div className="cp-dev-alert-box is-err">
          <div className="cp-dev-alert-title">加载 Harness 排障数据失败</div>
          <p className="cp-dev-alert-copy">{error}</p>
          <button type="button" className="cp-dev-btn" onClick={onRetry}>
            重新加载
          </button>
        </div>
      </div>
    );
  }

  const hb = data?.health_bar;
  const ns = data?.north_star;
  const slo = ns?.slo;
  const fb = slo?.failure_breakdown ?? {};
  const cache = ns?.cache;
  const tools = ns?.tools;
  const stream = ns?.stream;
  const triage = data?.tool_triage;
  const ctx = data?.context_and_routing;
  const fuse = data?.turn_fuse_and_subagents;
  const stopBuckets = fuse?.trajectory?.turn_outcomes?.stop_reason_buckets ?? {};
  const turnTotal = fuse?.trajectory?.turn_outcomes?.turns ?? 0;
  const subagents = fuse?.trajectory?.subagents;

  const breakZones = cache?.prefix_break_zones ?? {};
  const z1Breaks = breakZones.z1_system_or_tools ?? 0;
  const z2Compacts = breakZones.z2_epoch_compacted ?? 0;
  const z3Issues =
    (breakZones.z3_shrink_refit ?? 0) +
    (breakZones.z3_observation_masked ?? 0) +
    (breakZones.z3_history_evicted ?? 0);
  const providerTtlMiss = breakZones.provider_ttl_or_miss ?? 0;
  const storageAlert = (hb?.storage?.total_mb ?? 0) >= 50 || (hb?.storage?.top_table_pct ?? 0) >= 60;
  const contextSampleTotal = (ctx?.break_samples?.length ?? 0) + (ctx?.routing?.low_conf_samples?.length ?? 0);
  const harnessSubTabs: ReadonlyArray<{
    id: HarnessSubPanel;
    testId: string;
    label: string;
    mobileLabel: string;
  }> = [
    {
      id: "tools",
      testId: "harness-sub-tools",
      label: `工具与 MCP 契约 (${triage?.clusters?.length ?? 0})`,
      mobileLabel: `工具与 MCP (${triage?.clusters?.length ?? 0})`,
    },
    {
      id: "context",
      testId: "harness-sub-context",
      label: `上下文、4-Zone 与路由 (${contextSampleTotal})`,
      mobileLabel: `4-Zone 路由 (${contextSampleTotal})`,
    },
    {
      id: "fuse",
      testId: "harness-sub-fuse",
      label: `TurnFuse、子代理与检查点 (${fuse?.samples?.length ?? 0})`,
      mobileLabel: `TurnFuse (${fuse?.samples?.length ?? 0})`,
    },
  ];

  return (
    <div className="cp-dev-page-stack" data-testid="dev-view-overview">
      {error && data && (
        <div className="cp-dev-alert-box is-err" role="alert" data-testid="harness-refresh-error">
          <div className="cp-dev-alert-title">刷新 Harness 数据失败（当前显示上次快照）</div>
          <p className="cp-dev-alert-copy">{error}</p>
          <button type="button" className="cp-dev-btn is-sm" onClick={onRetry}>重试</button>
        </div>
      )}
      {/* Calm Single-Line Health Bar (Desktop top, compact on mobile) */}
      <section className="cp-dev-health-bar" data-testid="harness-health-bar">
        <div className="cp-dev-health-items">
          <span className="cp-dev-health-item">
            <span className={`cp-dev-dot-flat ${hb?.db_ok === false ? "is-err" : ""}`} />
            {hb?.db_ok === false ? "数据库异常" : "DB 正常"}
          </span>
          <span className="cp-dev-health-item">
            <span className={`cp-dev-dot-flat ${hb?.worker && !hb.worker.alive ? "is-warn" : ""}`} />
            {hb?.worker?.alive
              ? `Worker 在线 (${hb.worker.age_seconds ?? 0}s)`
              : "Worker 待机"}
          </span>
          <span className="cp-dev-health-item">
            <span className="cp-dev-dot-flat" />
            Edge WSS {hb?.edge_fleet?.online_devices ?? 0} 台
            {hb?.edge_fleet?.avg_rtt_ms != null ? ` · ${Math.round(hb.edge_fleet.avg_rtt_ms)}ms` : ""}
          </span>
          <span className="cp-dev-health-item">
            <span className={`cp-dev-dot-flat ${hb?.judge?.tripped ? "is-err" : ""}`} />
            {hb?.judge?.tripped
              ? "Online Judge 已熔断"
              : hb?.judge?.configured
                ? `Online Judge 就绪`
                : "Online Judge 未配置"}
          </span>
        </div>
        <div className="cp-dev-health-actions">
          {(hb?.active_alerts ?? 0) > 0 && (
            onOpenStability ? (
              <button
                type="button"
                className="cp-dev-pill is-err cp-dev-tabular"
                data-testid="harness-alerts-jump-btn"
                onClick={onOpenStability}
              >
                活跃告警 {hb?.active_alerts} →
              </button>
            ) : (
              <span className="cp-dev-pill is-err cp-dev-tabular">活跃告警 {hb?.active_alerts}</span>
            )
          )}
          {hb?.storage && hb.storage.total_mb > 0 && (
            <span className={`cp-dev-pill cp-dev-tabular ${storageAlert ? "is-warn" : ""}`}>
              观测库 {hb.storage.total_mb.toFixed(1)} MB
              {hb.storage.top_table ? ` · ${obsTableLabel(hb.storage.top_table)}占 ${hb.storage.top_table_pct}%` : ""}
            </span>
          )}
          <button
            type="button"
            className="cp-dev-btn"
            disabled={exportBusy}
            data-testid="btn-export-redacted-bundle"
            onClick={onExportBundle}
          >
            {exportBusy ? "正在导出…" : "导出脱敏排障包"}
          </button>
        </div>
      </section>

      {/* 4 De-Boxed Swiss Hairline North Star Metrics */}
      <section className="cp-dev-kpi-strip" data-testid="harness-northstar-strip">
        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">
            <span>有效回合成功率</span>
            <span className="cp-dev-kpi-tag">北极星 SLO</span>
          </span>
          <strong className="cp-dev-kpi-value cp-dev-tabular">
            {fmtPct(slo?.effective_turn_success_rate_pct)}
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            <span>
              {slo?.effective_successful_turns ?? 0} / {slo?.total_turns ?? 0} 轮
            </span>
            <span>失败 {fb.failed_or_interrupted ?? 0}</span>
            <span>熔断 {fb.fuse_or_loop_truncated ?? 0}</span>
            <span>工具未愈 {fb.unhealed_tool_error ?? 0}</span>
            <span>低分 {fb.low_judge_score ?? 0}</span>
            {(fb.user_thumbs_down ?? 0) > 0 && <span>点踩 {fb.user_thumbs_down}</span>}
            {(fb.degraded_no_llm ?? 0) > 0 && <span>降级 {fb.degraded_no_llm}</span>}
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">
            <span>有效缓存命中率</span>
            <span className="cp-dev-kpi-tag">4-Zone 温调用</span>
          </span>
          <strong className="cp-dev-kpi-value is-accent cp-dev-tabular">
            {fmtRatioPct(cache?.effective_cache_hit_rate)}
          </strong>
          <span className="cp-dev-kpi-sub is-separated cp-dev-tabular">
            <span className="cp-dev-kpi-pair">
              <span>Z1 断链 {z1Breaks} 次</span>
              <span className="cp-dev-kpi-sep" aria-hidden="true">·</span>
              <span>Z2 压缩 {z2Compacts} 次</span>
            </span>
            <span className="cp-dev-kpi-sep is-desktop" aria-hidden="true">·</span>
            <span>省 {fmtCny(cache?.cache_savings_cny)}</span>
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">工具可修复错误 / 重试浪费</span>
          <strong
            className={`cp-dev-kpi-value is-paired cp-dev-tabular ${(tools?.actionable_errors ?? 0) > 0 ? "is-err" : ""}`}
            data-testid="harness-kpi-tool-errors"
          >
            <span className="cp-dev-kpi-val-part">{fmtNum(tools?.actionable_errors)} 次</span>
            <span className="cp-dev-kpi-sep" aria-hidden="true">·</span>
            <span className="cp-dev-kpi-val-part">{fmtTokens(tools?.retry_waste_tokens)} tok</span>
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            <span>总调用 {fmtNum(tools?.total_calls)} 次</span>
            <span>重复 {fmtPct(tools?.duplicate_call_rate)}</span>
            <span>已剥离正常拦截</span>
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">流式首字 P95 / 推理占比</span>
          <strong
            className="cp-dev-kpi-value is-paired cp-dev-tabular"
            data-testid="harness-kpi-stream-ttft"
          >
            <span className="cp-dev-kpi-val-part">{fmtMs(stream?.ttft_p95_ms)}</span>
            <span className="cp-dev-kpi-sep" aria-hidden="true">·</span>
            <span className="cp-dev-kpi-val-part">{fmtPct(stream?.reasoning_token_share_pct)}</span>
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            <span>P50 {fmtMs(stream?.ttft_p50_ms)}</span>
            <span>{stream?.avg_output_tps != null ? `${Math.round(stream.avg_output_tps)} tok/s` : "-- tok/s"}</span>
            <span>零进展循环 {fmtPct(ns?.zero_progress_loop_rate_pct)}</span>
          </span>
        </article>
      </section>

      {/* 3-Way Segmented Harness Execution Switcher */}
      <div className="cp-dev-toolbar-row">
        <div className="cp-dev-seg-group is-three-up" role="tablist" aria-label="Harness 排障维度">
          {harnessSubTabs.map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={subPanel === item.id}
              aria-label={item.label}
              title={item.label}
              className={`cp-dev-seg-btn ${subPanel === item.id ? "is-active" : ""}`}
              data-testid={item.testId}
              onClick={() => setSubPanel(item.id)}
            >
              <span className="cp-dev-desktop-only">{item.label}</span>
              <span className="cp-dev-mobile-only">{item.mobileLabel}</span>
            </button>
          ))}
        </div>

        {subPanel === "tools" && (
          <div className="cp-dev-toolbar-right">
            <button
              type="button"
              className={`cp-dev-chip-toggle ${includeExpectedGuard ? "is-active" : ""}`}
              data-testid="toggle-expected-guard"
              onClick={onToggleExpectedGuard}
            >
              {includeExpectedGuard
                ? `显示正常策略拦截 · ${triage?.expected_guard_hidden_count ?? 0} 次`
                : `已隐藏正常策略拦截 · ${triage?.expected_guard_hidden_count ?? 0} 次`}
            </button>
          </div>
        )}
      </div>

      {/* Primary Active Harness Detail Card */}
      {subPanel === "tools" && (
        <section className="cp-dev-card" data-testid="harness-tool-clusters-card">
          <div className="cp-dev-card-head">
            <h2 className="cp-dev-card-title">工具错误簇归因</h2>
            <span className="cp-dev-card-meta">按影响工作区数 × 频次排序 · 自愈恢复轮次已计入重试浪费 Token</span>
          </div>

          {(triage?.clusters?.length ?? 0) === 0 ? (
            <p className="cp-dev-empty-line">当前时间窗内无未豁免的工具错误簇。</p>
          ) : (
            <div className="cp-dev-table-wrap">
              <table className="cp-dev-table">
                <thead>
                  <tr>
                    <th>工具目标与错误码</th>
                    <th>故障家族</th>
                    <th>频次 / 自愈率</th>
                    <th>P95 耗时</th>
                    <th>分模型首通率对比</th>
                    <th className="is-right">样本现场</th>
                  </tr>
                </thead>
                <tbody>
                  {(triage?.clusters ?? []).map((cl) => {
                    const trRef = cl.sample_trace_codes?.[0] || null;
                    const slowP95 = (cl.p95_elapsed_ms ?? 0) >= 3000;
                    const modelEntries = (cl.models ?? []).slice(0, 2);
                    const preview = cl.sample_result_preview || cl.sample_arguments_preview || "";
                    return (
                      <tr
                        key={cl.fingerprint}
                        className={trRef ? "is-clickable" : ""}
                        tabIndex={trRef ? 0 : undefined}
                        role={trRef ? "button" : undefined}
                        onClick={() => trRef && onOpenTrace(trRef)}
                        onKeyDown={(e) => trRef && rowActivate(e, () => onOpenTrace(trRef))}
                      >
                        <td>
                          <div className="cp-dev-cell-mono-title">
                            {cl.tool_target} · {cl.error_code}
                          </div>
                          {(cl.validation_fields?.length || preview) && (
                            <div className="cp-dev-cell-sub">
                              {cl.validation_fields?.length ? `字段: ${cl.validation_fields.join(", ")} · ` : ""}
                              {preview}
                            </div>
                          )}
                        </td>
                        <td>
                          <span
                            className={`cp-dev-pill ${
                              cl.error_family === "runtime_bug"
                                ? "is-err"
                                : cl.error_family === "contract_friction" || cl.error_family === "loop_budget"
                                  ? "is-warn"
                                  : ""
                            }`}
                          >
                            {faultFamilyLabel(cl.error_family)}
                          </span>
                        </td>
                        <td className="cp-dev-tabular">
                          {cl.occurrence_count} 次 · 自愈 {fmtPct(cl.self_heal_rate)}
                        </td>
                        <td className={`cp-dev-tabular ${slowP95 ? "is-err-text" : ""}`}>{fmtMs(cl.p95_elapsed_ms)}</td>
                        <td className="cp-dev-tabular cp-dev-cell-muted">
                          {modelEntries.length > 0
                            ? modelEntries
                                .map((m) => `${m.model} ${fmtPct(m.target_first_pass_rate)}`)
                                .join(" · ")
                            : "—"}
                        </td>
                        <td className="is-right">
                          {trRef ? (
                            <span className="cp-dev-trace-pill cp-dev-tabular">{trRef} →</span>
                          ) : (
                            <span className="cp-dev-cell-muted">—</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {(triage?.mcp_breakers?.length ?? 0) > 0 && (
            <div className="cp-dev-inline-foot">
              <span>MCP 网关熔断器：</span>
              {(triage?.mcp_breakers ?? []).map((b) => (
                <span
                  key={b.name}
                  className={`cp-dev-pill cp-dev-tabular ${b.state === "OPEN" ? "is-err" : b.state === "HALF_OPEN" ? "is-warn" : ""}`}
                >
                  {b.name.replace(/:\d+$/, "")} · {b.state === "OPEN" ? "熔断断开" : b.state === "HALF_OPEN" ? "半开探测" : "闭合正常"}
                </span>
              ))}
            </div>
          )}
        </section>
      )}

      {subPanel === "context" && (
        <section className="cp-dev-card" data-testid="harness-context-breaks-card">
          <div className="cp-dev-card-head">
            <h2 className="cp-dev-card-title">上下文装配、4-Zone 断链与路由降级样本</h2>
            <span className="cp-dev-card-meta cp-dev-tabular">
              路由总计 {ctx?.routing?.total_calls ?? 0} 次 · 一阶规则 {ctx?.routing?.fast_rule_calls ?? 0}
              {(ctx?.routing?.prototype_calls ?? 0) > 0 ? ` · 原型匹配 ${ctx?.routing?.prototype_calls}` : ""} · 澄清{" "}
              {ctx?.routing?.clarification_calls ?? 0} · LLM 降级 {ctx?.routing?.llm_fallback_calls ?? 0} · 低置信{" "}
              {ctx?.routing?.low_conf_count ?? 0} · P95 {fmtMs(ctx?.routing?.p95_ms)}
            </span>
          </div>
          {(ctx?.break_samples?.length ?? 0) === 0 ? (
            <p className="cp-dev-empty-line">当前时间窗内未检测到非冷启动的 4-Zone 前缀断链样本。</p>
          ) : (
            <div className="cp-dev-table-wrap">
              <table className="cp-dev-table">
                <thead>
                  <tr>
                    <th>断链分区</th>
                    <th>模型</th>
                    <th>损失预期缓存</th>
                    <th>实命中率</th>
                    <th className="is-right">样本现场</th>
                  </tr>
                </thead>
                <tbody>
                  {(ctx?.break_samples ?? []).map((b) => (
                    <tr
                      key={b.metric_id}
                      className={b.trace_ref ? "is-clickable" : ""}
                      tabIndex={b.trace_ref ? 0 : undefined}
                      role={b.trace_ref ? "button" : undefined}
                      onClick={() => b.trace_ref && onOpenTrace(b.trace_ref)}
                      onKeyDown={(e) => b.trace_ref && rowActivate(e, () => onOpenTrace(b.trace_ref!))}
                    >
                      <td>
                        <span className={`cp-dev-pill ${b.zone === "z1_system_or_tools" ? "is-err" : "is-warn"}`}>
                          {prefixBreakZoneLabel(b.zone)}
                        </span>
                      </td>
                      <td className="cp-dev-tabular">{b.model || "--"}</td>
                      <td className="cp-dev-tabular">{fmtTokens(b.lost_cache_tokens)} tok</td>
                      <td className="cp-dev-tabular">{fmtRatioPct(b.cache_hit_rate)}</td>
                      <td className="is-right">
                        {b.trace_ref ? (
                          <span className="cp-dev-trace-pill cp-dev-tabular">{b.trace_ref} →</span>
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

          {(ctx?.routing?.low_conf_samples?.length ?? 0) > 0 && (
            <div className="cp-dev-inline-foot-col" data-testid="harness-routing-low-conf">
              <div className="cp-dev-card-meta">低置信度与澄清路由样本（{ctx?.routing?.low_conf_count ?? 0} 条）</div>
              <div className="cp-dev-kv-rows">
                {(ctx?.routing?.low_conf_samples ?? []).slice(0, 5).map((rs) => (
                  <div
                    key={rs.id}
                    className={`cp-dev-list-row ${rs.trace_ref ? "is-clickable" : ""}`}
                    tabIndex={rs.trace_ref ? 0 : undefined}
                    role={rs.trace_ref ? "button" : undefined}
                    onClick={() => rs.trace_ref && onOpenTrace(rs.trace_ref)}
                    onKeyDown={(e) => rs.trace_ref && rowActivate(e, () => onOpenTrace(rs.trace_ref!))}
                  >
                    <div>
                      <div className="cp-dev-row-title">{rs.headline}</div>
                      <div className="cp-dev-cell-sub cp-dev-tabular">
                        {rs.chosen_route ? `候选路由 ${rs.chosen_route}` : "触发澄清门控"}
                        {rs.confidence != null ? ` · 置信度 ${(rs.confidence * 100).toFixed(0)}%` : ""}
                      </div>
                    </div>
                    <div className="cp-dev-row-right">
                      {rs.trace_ref ? (
                        <span className="cp-dev-trace-pill cp-dev-tabular">{rs.trace_ref} →</span>
                      ) : (
                        <span className="cp-dev-cell-muted">—</span>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>
      )}

      {subPanel === "fuse" && (
        <section className="cp-dev-card" data-testid="harness-fuse-samples-card">
          <div className="cp-dev-card-head">
            <h2 className="cp-dev-card-title">TurnFuse 熔断循环样本与检查点状态</h2>
            <span className="cp-dev-card-meta cp-dev-tabular">
              检查点：待审批 {fuse?.checkpoints?.WAITING_APPROVAL ?? 0} · 中断 {fuse?.checkpoints?.INTERRUPTED ?? 0} ·
              分叉 {fuse?.checkpoints?.FORKED ?? 0}
            </span>
          </div>
          {(fuse?.samples?.length ?? 0) === 0 ? (
            <p className="cp-dev-empty-line">当前时间窗内无 TurnFuse 熔断或零进展循环拦截样本。</p>
          ) : (
            <div className="cp-dev-table-wrap">
              <table className="cp-dev-table">
                <thead>
                  <tr>
                    <th>会话摘要</th>
                    <th>终止归因</th>
                    <th>总耗时</th>
                    <th className="is-right">样本现场</th>
                  </tr>
                </thead>
                <tbody>
                  {(fuse?.samples ?? []).map((s) => (
                    <tr
                      key={`${s.trace_ref}-${s.stop_reason}`}
                      className="is-clickable"
                      tabIndex={0}
                      role="button"
                      onClick={() => onOpenTrace(s.trace_ref)}
                      onKeyDown={(e) => rowActivate(e, () => onOpenTrace(s.trace_ref))}
                    >
                      <td>{s.title || s.trace_ref}</td>
                      <td>
                        <span className="cp-dev-pill is-err">{stopReasonLabel(s.stop_reason)}</span>
                      </td>
                      <td className="cp-dev-tabular">{fmtMs(s.duration_ms)}</td>
                      <td className="is-right">
                        <span className="cp-dev-trace-pill cp-dev-tabular">{s.trace_ref} →</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* Equal-Height Bottom 2-Col Summary Cards */}
      <div className="cp-dev-two-col">
        <section className="cp-dev-card cp-dev-equal-card">
          <h3 className="cp-dev-card-title">上下文装配与 4-Zone 缓存断链分布</h3>
          <div className="cp-dev-kv-rows">
            <div className="cp-dev-list-row">
              <span>Z1 静态系统提示 + 工具契约</span>
              <span className={`cp-dev-tabular ${z1Breaks > 0 ? "is-err-text" : "cp-dev-cell-muted"}`}>
                {z1Breaks > 0 ? `${z1Breaks} 次断链` : "0 次断链 · 稳定"}
              </span>
            </div>
            <div className="cp-dev-list-row">
              <span>Z2 Epoch 历史检查点</span>
              <span className={`cp-dev-tabular ${z2Compacts > 0 ? "is-warn-text" : "cp-dev-cell-muted"}`}>
                {z2Compacts} 次压缩重排
              </span>
            </div>
            <div className="cp-dev-list-row">
              <span>Z3 活跃多轮工具轨迹</span>
              <span className="cp-dev-tabular cp-dev-cell-muted">
                {z3Issues > 0 ? `${z3Issues} 次收缩 / 遮蔽` : "0 次异常遮蔽 · 正常"}
              </span>
            </div>
            <div className="cp-dev-list-row">
              <span>上游缓存 TTL 失效 / 未命中</span>
              <span className={`cp-dev-tabular ${providerTtlMiss > 0 ? "is-warn-text" : "cp-dev-cell-muted"}`}>
                {providerTtlMiss > 0 ? `${providerTtlMiss} 次上游未命中` : "0 次 · 正常"}
              </span>
            </div>
          </div>
          <p className="cp-dev-card-foot cp-dev-tabular">
            上下文自愈：收缩 {fmtPct(ctx?.self_heal?.context_shrink_rate_pct)} · 观察遮蔽{" "}
            {fmtPct(ctx?.self_heal?.observation_mask_rate_pct)} · 工具裁剪{" "}
            {fmtPct(ctx?.self_heal?.tool_headroom_prune_rate_pct)}
          </p>
        </section>

        <section className="cp-dev-card cp-dev-equal-card">
          <h3 className="cp-dev-card-title">TurnFuse 终止归因与子代理背压</h3>
          <div className="cp-dev-kv-rows">
            <div className="cp-dev-list-row">
              <span>正常完成</span>
              <span className="cp-dev-tabular">
                {stopBuckets.completed ?? 0} 轮
                {turnTotal > 0 ? ` · ${fmtPct((100 * (stopBuckets.completed ?? 0)) / turnTotal)}` : ""}
              </span>
            </div>
            <div className="cp-dev-list-row">
              <span>零进展循环拦截</span>
              <span
                className={`cp-dev-tabular ${(stopBuckets.zero_progress_loop ?? 0) > 0 ? "is-err-text" : "cp-dev-cell-muted"}`}
              >
                {stopBuckets.zero_progress_loop ?? 0} 轮 · {fmtPct(ns?.zero_progress_loop_rate_pct)}
              </span>
            </div>
            <div className="cp-dev-list-row">
              <span>外层超时 / 流静默 / 预算熔断</span>
              <span className="cp-dev-tabular cp-dev-cell-muted">
                {(stopBuckets.fuse_wall_timeout ?? 0) +
                  (stopBuckets.fuse_idle_timeout ?? 0) +
                  (stopBuckets.fuse_token_or_budget_limit ?? 0)}{" "}
                轮
              </span>
            </div>
            <div className="cp-dev-list-row">
              <span>用户主动取消（不计入熔断率）</span>
              <span className="cp-dev-tabular cp-dev-cell-muted">{stopBuckets.user_cancelled ?? 0} 轮 · 已剔除</span>
            </div>
          </div>
          <p className="cp-dev-card-foot cp-dev-tabular">
            子代理排队 P95: {fmtMs(subagents?.p95_queue_wait_ms)} · 父预留触发:{" "}
            {fmtPct(subagents?.reserve_trigger_rate)} · 子代理缓存: {fmtRatioPct(subagents?.avg_cache_hit_rate)}
          </p>
        </section>
      </div>
    </div>
  );
}
