import { useEffect, useRef, useState } from "react";
import {
  devTelemetryApi,
  type OpsTraceDetailData,
  type OpsTraceListItem,
} from "../../api/devTelemetry";
import GenAISpanTree, { type OTelSpanNode } from "../../components/observability/GenAISpanTree";
import { SkeletonRows } from "../kit/MotionFeedback";
import { errorCodeLabel, faultTagLabel, prefixBreakZoneLabel, sourceLabel } from "./consoleLabels";
import { fmtCny, fmtMs, fmtRatioPct, fmtShortTime, fmtTokens, formatSnapshotBlocks } from "./devTelemetryHelpers";
import { TrajectoryReplayTab } from "./TrajectoryReplayTab";

export type TraceSubView = "waterfall" | "context" | "fork";

const FAULT_FILTERS: ReadonlyArray<{ key: string; label: string }> = [
  { key: "", label: "全部" },
  { key: "tool_error", label: "工具报错" },
  { key: "cache_break", label: "缓存断链" },
  { key: "context_heal", label: "上下文裁剪" },
  { key: "fuse_loop", label: "熔断循环" },
  { key: "cognitive_fault", label: "记忆与检索" },
  { key: "channel_error", label: "通道异常" },
  { key: "judge_blindspot", label: "Judge 盲区" },
];

interface TraceInspectorTabProps {
  days: number;
  modelFilter: string;
  availableModels: string[];
  initialTraceRef: string | null;
  initialSubView: TraceSubView;
  initialTrajectoryId: number | null;
  onToast: (msg: string) => void;
}

export function TraceInspectorTab({
  days,
  modelFilter,
  availableModels,
  initialTraceRef,
  initialSubView,
  initialTrajectoryId,
  onToast,
}: TraceInspectorTabProps) {
  const [searchQ, setSearchQ] = useState("");
  const [faultFilter, setFaultFilter] = useState("");
  const [items, setItems] = useState<OpsTraceListItem[]>([]);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  const [selectedRef, setSelectedRef] = useState<string | null>(initialTraceRef);
  const [subView, setSubView] = useState<TraceSubView>(initialSubView);
  const [detail, setDetail] = useState<OpsTraceDetailData | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const pinnedRef = useRef<string | null>(initialTraceRef);

  useEffect(() => {
    if (initialTraceRef) {
      pinnedRef.current = initialTraceRef;
      setSelectedRef(initialTraceRef);
    }
  }, [initialTraceRef]);

  useEffect(() => {
    setSubView(initialSubView);
  }, [initialSubView]);

  const listCtrlRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const qTrim = searchQ.trim();
    const timer = setTimeout(
      () => {
        listCtrlRef.current?.abort();
        const ctrl = new AbortController();
        listCtrlRef.current = ctrl;
        setListLoading(true);
        setListError(null);
        void devTelemetryApi
          .listTraces(
            {
              days,
              q: qTrim || undefined,
              fault: faultFilter || undefined,
              model: modelFilter !== "all" ? modelFilter : undefined,
              limit: 40,
            },
            ctrl.signal,
          )
          .then((res) => {
            if (ctrl.signal.aborted) return;
            const next = res.items ?? [];
            setItems(next);
            setSelectedRef((cur) => {
              if (cur && next.some((it) => it.short_code === cur || it.otel_trace_id === cur)) {
                return cur;
              }
              if (cur && pinnedRef.current === cur) return cur;
              return next[0]?.short_code || null;
            });
          })
          .catch((err) => {
            if (ctrl.signal.aborted || (err as Error)?.name === "AbortError") return;
            setListError(err instanceof Error ? err.message : "加载 Trace 列表失败");
          })
          .finally(() => {
            if (!ctrl.signal.aborted) setListLoading(false);
          });
      },
      qTrim ? 220 : 0,
    );
    return () => {
      clearTimeout(timer);
      listCtrlRef.current?.abort();
    };
  }, [days, searchQ, faultFilter, modelFilter]);

  useEffect(() => {
    if (!selectedRef) {
      setDetail(null);
      return;
    }
    const ctrl = new AbortController();
    setDetailLoading(true);
    setDetailError(null);
    void devTelemetryApi
      .getTraceDetail(selectedRef, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setDetail(res);
      })
      .catch((err) => {
        if ((err as Error)?.name === "AbortError") return;
        setDetail(null);
        setDetailError(err instanceof Error ? err.message : "加载 Trace 现场失败");
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setDetailLoading(false);
      });
    return () => ctrl.abort();
  }, [selectedRef]);

  const rounds = detail?.four_zone_rounds ?? [];
  const brokenRound =
    rounds.find((r) => r.prefix_break_zone === "z1_system_or_tools") ??
    rounds.find(
      (r) => r.prefix_break_zone && r.prefix_break_zone !== "none" && r.prefix_break_zone !== "cold_start",
    );
  const snap = detail?.prompt_assembly_snapshot;
  const spans = (detail?.spans ?? []) as OTelSpanNode[];
  const errorSpans = spans.filter((s) => (s.status || "").toUpperCase() === "ERROR");
  const errSpan =
    errorSpans.filter((s) => !String(s.name || "").startsWith("turn.")).slice(-1)[0] ?? errorSpans[0];
  const isInitialTraceMatch =
    Boolean(initialTraceRef) &&
    (selectedRef === initialTraceRef || detail?.short_code === initialTraceRef || detail?.otel_trace_id === initialTraceRef);
  const resolvedLinkedTrajId =
    detail?.linked_trajectory_id ?? (isInitialTraceMatch ? initialTrajectoryId : null);

  return (
    <div className="cp-dev-trace-layout" data-testid="dev-view-traces">
      {/* Left Filterable Trace Stream */}
      <aside className="cp-dev-trace-sidebar">
        <input
          type="search"
          className="cp-dev-search-input"
          placeholder="按 TR-xxxx / 工具名 / 模型搜索…"
          value={searchQ}
          data-testid="trace-search-input"
          onChange={(e) => setSearchQ(e.target.value)}
        />

        <div className="cp-dev-fault-chips" role="group" aria-label="按故障类型筛选">
          {FAULT_FILTERS.map((f) => (
            <button
              key={f.key || "all"}
              type="button"
              className={`cp-dev-chip-toggle ${faultFilter === f.key ? "is-active" : ""}`}
              data-testid={`trace-fault-${f.key || "all"}`}
              onClick={() => setFaultFilter(f.key)}
            >
              {f.label}
            </button>
          ))}
        </div>

        <div className="cp-dev-trace-list">
          {listLoading && items.length === 0 && <SkeletonRows rows={5} />}
          {listError && <p className="cp-dev-alert-copy is-err-text">{listError}</p>}
          {!listLoading && !listError && items.length === 0 && (
            <p className="cp-dev-empty-line">当前筛选条件下无匹配 Trace。</p>
          )}
          {items.map((it) => {
            const active =
              selectedRef === it.short_code ||
              selectedRef === it.otel_trace_id ||
              (detail != null && detail.id === it.id);
            return (
              <button
                key={it.id}
                type="button"
                className={`cp-dev-trace-item ${active ? "is-active" : ""}`}
                data-testid={`trace-item-${it.short_code}`}
                onClick={() => {
                  pinnedRef.current = null;
                  setSelectedRef(it.short_code);
                }}
              >
                <div className="cp-dev-trace-item-top">
                  <strong className="cp-dev-tabular">{it.short_code}</strong>
                  <div className="cp-dev-trace-item-tags">
                    {it.fault_tags.slice(0, 2).map((tag) => (
                      <span key={tag} className="cp-dev-pill is-err">
                        {faultTagLabel(tag)}
                      </span>
                    ))}
                  </div>
                </div>
                <div className="cp-dev-trace-item-title">{it.title || sourceLabel(it.kind)}</div>
                <div className="cp-dev-trace-item-meta cp-dev-tabular">
                  {fmtShortTime(it.started_at)} · {fmtMs(it.duration_ms)}
                  {it.rounds > 0 ? ` · ${it.rounds} 轮` : ""}
                  {it.model ? ` · ${it.model}` : ""}
                </div>
              </button>
            );
          })}
        </div>
      </aside>

      {/* Right Full Inspector */}
      <section className="cp-dev-trace-main">
        <header className="cp-dev-trace-main-head">
          <div>
            <h2 className="cp-dev-card-title cp-dev-tabular">
              {detail ? `${detail.short_code} · ${detail.title || (detail.kind ? sourceLabel(detail.kind) : "执行现场")}` : "选择左侧 Trace 查看现场"}
            </h2>
            {detail && (
              <div className="cp-dev-card-meta cp-dev-tabular">
                追踪号 {(detail.otel_trace_id || "").slice(0, 14) || "--"}… · 耗时 {fmtMs(detail.duration_ms)} · 费用{" "}
                {fmtCny(detail.cost_cny)}
                {detail.judge_eval?.overall_score != null
                  ? ` · Judge ${detail.judge_eval.overall_score.toFixed(1)} / 5.0`
                  : ""}
              </div>
            )}
          </div>
          {detail?.linked_trajectory_id && subView !== "fork" && (
            <button
              type="button"
              className="cp-dev-btn is-primary"
              data-testid="trace-enter-fork-btn"
              onClick={() => setSubView("fork")}
            >
              进入 Step-K 分叉重放
            </button>
          )}
        </header>

        <div className="cp-dev-seg-group" role="tablist" aria-label="Trace 现场子视图">
          <button
            type="button"
            role="tab"
            aria-selected={subView === "waterfall"}
            className={`cp-dev-seg-btn ${subView === "waterfall" ? "is-active" : ""}`}
            data-testid="trace-sub-waterfall"
            onClick={() => setSubView("waterfall")}
          >
            OTel 瀑布树与子代理
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={subView === "context"}
            className={`cp-dev-seg-btn ${subView === "context" ? "is-active" : ""}`}
            data-testid="trace-sub-context"
            onClick={() => setSubView("context")}
          >
            上下文装配与 4-Zone 指纹
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={subView === "fork"}
            className={`cp-dev-seg-btn ${subView === "fork" ? "is-active" : ""}`}
            data-testid="trace-sub-fork"
            onClick={() => setSubView("fork")}
          >
            Step-K 轨迹分叉重放
          </button>
        </div>

        {subView === "fork" ? (
          detailLoading && selectedRef ? (
            <SkeletonRows rows={6} />
          ) : (
            <TrajectoryReplayTab
              availableModels={availableModels}
              onToast={onToast}
              initialTrajectoryId={resolvedLinkedTrajId}
              traceId={detail?.id ?? null}
              traceShortCode={detail?.short_code ?? null}
            />
          )
        ) : detailLoading ? (
          <SkeletonRows rows={6} />
        ) : detailError ? (
          <div className="cp-dev-alert-box is-err">
            <div className="cp-dev-alert-title">加载 Trace 详情失败</div>
            <p className="cp-dev-alert-copy">{detailError}</p>
          </div>
        ) : !detail ? (
          <p className="cp-dev-empty-line">请从左侧列表选择一条 Trace 记录。</p>
        ) : subView === "waterfall" ? (
          <div className="cp-dev-page-stack">
            {rounds.length > 0 && (
              <div className="cp-dev-four-zone-bar" data-testid="trace-four-zone-summary">
                <div className="cp-dev-four-zone-head">
                  <strong>
                    4-Zone 前缀指纹对比（共 {rounds.length} 轮{rounds.length > 4 ? " · 切至上下文子视图看全部" : ""}）
                  </strong>
                  {brokenRound ? (
                    <span className="cp-dev-pill is-err">
                      第 {brokenRound.round} 轮 · {prefixBreakZoneLabel(brokenRound.prefix_break_zone)}
                    </span>
                  ) : (
                    <span className="cp-dev-cell-muted">前缀稳定</span>
                  )}
                </div>
                <div className="cp-dev-four-zone-grid cp-dev-tabular">
                  {rounds.slice(0, 4).map((r) => (
                    <div
                      key={r.round}
                      className={`cp-dev-zone-box ${
                        r.prefix_break_zone === "z1_system_or_tools"
                          ? "is-err"
                          : r.prefix_break_zone && r.prefix_break_zone !== "none" && r.prefix_break_zone !== "cold_start"
                            ? "is-warn"
                            : ""
                      }`}
                    >
                      <div className="cp-dev-zone-title">Round {r.round}</div>
                      <div className="cp-dev-zone-sha">
                        Z1 {r.z1_sha || "--"} {r.z2_sha ? `· Z2 ${r.z2_sha}` : ""}
                      </div>
                      <div className="cp-dev-cell-sub">
                        {prefixBreakZoneLabel(r.prefix_break_zone)} · 命中 {fmtTokens(r.cached_tokens)}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <GenAISpanTree
              shortCode={detail.short_code}
              otelTraceId={detail.otel_trace_id}
              spans={spans}
              totalDurationMs={detail.duration_ms}
              totalCostCny={detail.cost_cny}
              cacheHitRate={detail.cache_summary?.cache_hit_rate ?? null}
              cacheSavingsCny={detail.cache_summary?.cache_savings_cny ?? null}
            />

            <div className="cp-dev-two-col">
              <section className="cp-dev-subpanel">
                <h3 className="cp-dev-subpanel-title">Prompt 装配快照</h3>
                {snap ? (
                  <dl className="cp-dev-kv-list cp-dev-tabular">
                    <div className="cp-dev-kv-row">
                      <dt>L0 静态前缀</dt>
                      <dd>{formatSnapshotBlocks(snap.layer0_blocks, "系统提示与工具契约")}</dd>
                    </div>
                    <div className="cp-dev-kv-row">
                      <dt>L1 显式注入</dt>
                      <dd>{formatSnapshotBlocks(snap.layer1_injected, "无")}</dd>
                    </div>
                    <div className="cp-dev-kv-row">
                      <dt>L2 按需拉取</dt>
                      <dd>{formatSnapshotBlocks(snap.layer2_tool_pulls, "无")}</dd>
                    </div>
                    <div className="cp-dev-kv-row">
                      <dt>跳过 / 裁剪块</dt>
                      <dd>{formatSnapshotBlocks(snap.skipped_blocks, "无裁剪")}</dd>
                    </div>
                  </dl>
                ) : (
                  <p className="cp-dev-empty-line">该条非伴学对话或未记录装配快照。</p>
                )}
              </section>

              <section className="cp-dev-subpanel">
                <h3 className="cp-dev-subpanel-title">
                  {errSpan ? `异常 Span 现场：${errSpan.name}` : "执行异常摘要"}
                </h3>
                {errSpan ? (
                  <dl className="cp-dev-kv-list cp-dev-tabular">
                    <div className="cp-dev-kv-row is-err">
                      <dt>错误类型</dt>
                      <dd>
                        {errorCodeLabel(String(errSpan.detail?.error_code || errSpan.detail?.error_kind || ""))}
                      </dd>
                    </div>
                    <div className="cp-dev-kv-row">
                      <dt>耗时</dt>
                      <dd>{fmtMs(errSpan.duration_ms)}</dd>
                    </div>
                    {(errSpan.detail?.result_preview || errSpan.detail?.message) != null && (
                      <div className="cp-dev-kv-row">
                        <dt>脱敏返回</dt>
                        <dd>{String(errSpan.detail?.result_preview || errSpan.detail?.message).slice(0, 220)}</dd>
                      </div>
                    )}
                    {errSpan.detail?.arguments_preview != null && (
                      <div className="cp-dev-kv-row">
                        <dt>调用参数</dt>
                        <dd>{String(errSpan.detail.arguments_preview).slice(0, 180)}</dd>
                      </div>
                    )}
                    {Array.isArray(errSpan.detail?.validation_fields) && errSpan.detail.validation_fields.length > 0 && (
                      <div className="cp-dev-kv-row">
                        <dt>校验失败字段</dt>
                        <dd>{(errSpan.detail.validation_fields as string[]).join("、")}</dd>
                      </div>
                    )}
                  </dl>
                ) : (
                  <p className="cp-dev-empty-line">本条 Trace 全部 Span 执行正常。</p>
                )}
              </section>
            </div>
          </div>
        ) : (
          /* Sub-view: Context Assembly & 4-Zone Fingerprint Round Table */
          <div className="cp-dev-page-stack" data-testid="trace-context-detail">
            <section className="cp-dev-subpanel">
              <h3 className="cp-dev-subpanel-title">逐轮 4-Zone 前缀指纹与缓存对账</h3>
              {rounds.length === 0 ? (
                <p className="cp-dev-empty-line">暂无逐轮 4-Zone 指纹记录。</p>
              ) : (
                <div className="cp-dev-table-wrap">
                  <table className="cp-dev-table cp-dev-tabular">
                    <thead>
                      <tr>
                        <th>轮次</th>
                        <th>模型</th>
                        <th>Z1 / Z2 / Z3 SHA</th>
                        <th>断链归因</th>
                        <th>预期可缓存 / 实命中</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rounds.map((r) => (
                        <tr key={r.round}>
                          <td>Round {r.round}</td>
                          <td>{r.model || "--"}</td>
                          <td className="cp-dev-cell-mono-title">
                            {r.z1_sha || "--"} / {r.z2_sha || "--"} / {r.z3_sha || "--"}
                          </td>
                          <td>
                            <span
                              className={`cp-dev-pill ${
                                r.prefix_break_zone === "z1_system_or_tools"
                                  ? "is-err"
                                  : r.prefix_break_zone && r.prefix_break_zone !== "none" && r.prefix_break_zone !== "cold_start"
                                    ? "is-warn"
                                    : ""
                              }`}
                            >
                              {prefixBreakZoneLabel(r.prefix_break_zone)}
                            </span>
                          </td>
                          <td>
                            {fmtTokens(r.expected_cacheable_tokens)} / {fmtTokens(r.cached_tokens)}
                            {r.cache_hit_rate != null ? ` (${fmtRatioPct(r.cache_hit_rate)})` : ""}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section className="cp-dev-subpanel">
              <h3 className="cp-dev-subpanel-title">上下文自愈标记与 Prompt 装配快照</h3>
              <div className="cp-dev-inline-foot">
                <span className={`cp-dev-pill ${detail.context_flags?.shrink_applied ? "is-warn" : ""}`}>
                  收缩重排：{detail.context_flags?.shrink_applied ? "已触发" : "未触发"}
                </span>
                <span className={`cp-dev-pill ${detail.context_flags?.observation_masked ? "is-warn" : ""}`}>
                  观察遮蔽：{detail.context_flags?.observation_masked ? "已触发" : "未触发"}
                </span>
                <span className={`cp-dev-pill ${detail.context_flags?.headroom_pruned ? "is-warn" : ""}`}>
                  工具余量裁剪：{detail.context_flags?.headroom_pruned ? "已触发" : "未触发"}
                </span>
              </div>
              {snap && (
                <dl className="cp-dev-kv-list cp-dev-tabular">
                  <div className="cp-dev-kv-row">
                    <dt>L0 静态前缀</dt>
                    <dd>{formatSnapshotBlocks(snap.layer0_blocks, "系统提示与工具契约")}</dd>
                  </div>
                  <div className="cp-dev-kv-row">
                    <dt>L1 显式注入</dt>
                    <dd>{formatSnapshotBlocks(snap.layer1_injected, "无")}</dd>
                  </div>
                  <div className="cp-dev-kv-row">
                    <dt>L2 按需拉取</dt>
                    <dd>{formatSnapshotBlocks(snap.layer2_tool_pulls, "无")}</dd>
                  </div>
                  <div className="cp-dev-kv-row">
                    <dt>跳过 / 裁剪块</dt>
                    <dd>{formatSnapshotBlocks(snap.skipped_blocks, "无裁剪")}</dd>
                  </div>
                </dl>
              )}
            </section>
          </div>
        )}
      </section>
    </div>
  );
}
