import { useEffect, useRef } from "react";
import type { OpsTraceDetailData } from "../../api/devTelemetry";
import GenAISpanTree, { type OTelSpanNode } from "../../components/observability/GenAISpanTree";
import { SkeletonRows } from "../kit/MotionFeedback";
import { feedbackReasonLabel, judgeFailureTagLabel, prefixBreakZoneLabel } from "./consoleLabels";
import { fmtCny, fmtMs, fmtTokens, formatSnapshotBlocks } from "./devTelemetryHelpers";

interface TraceSlideOverDrawerProps {
  traceRef: string | null;
  detail: OpsTraceDetailData | null;
  loading: boolean;
  error: string | null;
  onClose: () => void;
  onRetry: () => void;
  onOpenFullTrace: (traceRef: string, subTab?: "waterfall" | "context" | "fork", trajectoryId?: number | null) => void;
}

export function TraceSlideOverDrawer({
  traceRef,
  detail,
  loading,
  error,
  onClose,
  onRetry,
  onOpenFullTrace,
}: TraceSlideOverDrawerProps) {
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const openerRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!traceRef) return;
    const active = typeof document !== "undefined" ? document.activeElement : null;
    openerRef.current =
      active && typeof (active as HTMLElement).focus === "function"
        ? (active as HTMLElement)
        : null;
    closeBtnRef.current?.focus?.();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      openerRef.current?.focus?.();
    };
  }, [traceRef, onClose]);

  if (!traceRef) return null;

  const shortCode = detail?.short_code || traceRef;
  const rounds = detail?.four_zone_rounds ?? [];
  const brokenRound =
    rounds.find((r) => r.prefix_break_zone === "z1_system_or_tools") ??
    rounds.find(
      (r) => r.prefix_break_zone && r.prefix_break_zone !== "none" && r.prefix_break_zone !== "cold_start",
    );
  const snap = detail?.prompt_assembly_snapshot;
  const judge = detail?.judge_eval;
  const spans = (detail?.spans ?? []) as OTelSpanNode[];

  return (
    <div
      className="cp-dev-drawer-backdrop"
      data-testid="dev-trace-drawer-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <aside
        className="cp-dev-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={`${shortCode} 现场抽屉`}
        data-testid="dev-inline-otel-drawer"
      >
        <header className="cp-dev-drawer-head">
          <div className="cp-dev-drawer-title-wrap">
            <h2 className="cp-dev-drawer-title cp-dev-tabular">{shortCode} · 现场抽屉</h2>
            <div className="cp-dev-drawer-meta cp-dev-tabular">
              <span>{fmtMs(detail?.duration_ms)}</span>
              {rounds.length > 0 && <span>· {rounds.length} 轮</span>}
              {detail?.cost_cny != null && <span>· {fmtCny(detail.cost_cny)}</span>}
              {detail?.title && <span className="cp-dev-drawer-meta-title">· {detail.title}</span>}
            </div>
          </div>
          <div className="cp-dev-drawer-actions">
            {detail?.linked_trajectory_id ? (
              <>
                <button
                  type="button"
                  className="cp-dev-btn is-primary"
                  data-testid="drawer-open-fork"
                  onClick={() => onOpenFullTrace(shortCode, "fork", detail.linked_trajectory_id)}
                >
                  进入轨迹分叉 →
                </button>
                <button
                  type="button"
                  className="cp-dev-btn"
                  data-testid="drawer-open-waterfall"
                  onClick={() => onOpenFullTrace(shortCode, "waterfall", detail.linked_trajectory_id)}
                >
                  完整瀑布 →
                </button>
              </>
            ) : (
              <button
                type="button"
                className="cp-dev-btn is-primary"
                data-testid="drawer-open-fork"
                onClick={() => onOpenFullTrace(shortCode, "waterfall", null)}
              >
                完整现场 →
              </button>
            )}
            <button
              ref={closeBtnRef}
              type="button"
              className="cp-dev-btn"
              data-testid="drawer-close-btn"
              onClick={onClose}
            >
              关闭
            </button>
          </div>
        </header>

        <div className="cp-dev-drawer-body">
          {loading && <SkeletonRows rows={6} />}

          {!loading && error && (
            <div className="cp-dev-alert-box is-err">
              <div className="cp-dev-alert-title">加载 Trace 现场失败</div>
              <p className="cp-dev-alert-copy">{error}</p>
              <button type="button" className="cp-dev-btn" onClick={onRetry}>
                重新加载
              </button>
            </div>
          )}

          {!loading && !error && detail && (
            <>
              {detail.fail_reason && (
                <section className="cp-dev-alert-box is-err" data-testid="drawer-fail-reason">
                  <div className="cp-dev-alert-title">链路失败原因</div>
                  <div className="cp-dev-alert-copy">{detail.fail_reason}</div>
                </section>
              )}

              {judge?.is_blindspot && (
                <section className="cp-dev-alert-box is-err" data-testid="drawer-judge-blindspot">
                  <div className="cp-dev-alert-title">
                    Judge 盲区 · 用户点踩「{feedbackReasonLabel(judge.user_reason)}」，但裁判打分{" "}
                    {judge.overall_score?.toFixed(1)} / 5.0
                  </div>
                  <div className="cp-dev-alert-copy cp-dev-tabular">
                    裁判模型 {judge.judge_model || "未知"}
                    {judge.failure_tags.length > 0
                      ? ` · 标签 ${judge.failure_tags.map((t) => judgeFailureTagLabel(t)).join(" / ")}`
                      : ""}
                  </div>
                </section>
              )}

              {brokenRound && (
                <section className="cp-dev-alert-box is-err" data-testid="drawer-four-zone-break">
                  <div className="cp-dev-alert-title">
                    根因定位：{prefixBreakZoneLabel(brokenRound.prefix_break_zone)}（第 {brokenRound.round} 轮）
                  </div>
                  <div className="cp-dev-alert-copy cp-dev-tabular">
                    {brokenRound.z1_sha && <span>Z1 {brokenRound.z1_sha} · </span>}
                    {brokenRound.z2_sha && <span>Z2 {brokenRound.z2_sha} · </span>}
                    {brokenRound.expected_cacheable_tokens != null && (
                      <span>
                        预期可缓存 {fmtTokens(brokenRound.expected_cacheable_tokens)} · 实命中{" "}
                        {fmtTokens(brokenRound.cached_tokens)}
                      </span>
                    )}
                  </div>
                </section>
              )}

              {snap && (
                <section className="cp-dev-subpanel" data-testid="drawer-prompt-snapshot">
                  <h3 className="cp-dev-subpanel-title">Prompt 装配明细（Layer 0 / 1 / 2 与跳过块）</h3>
                  <dl className="cp-dev-kv-list cp-dev-tabular">
                    <div className="cp-dev-kv-row">
                      <dt>L0 静态前缀</dt>
                      <dd>{formatSnapshotBlocks(snap.layer0_blocks, "系统提示与工具契约")}</dd>
                    </div>
                    <div className="cp-dev-kv-row">
                      <dt>L1 显式注入</dt>
                      <dd>{formatSnapshotBlocks(snap.layer1_injected, "无额外注入")}</dd>
                    </div>
                    <div className="cp-dev-kv-row">
                      <dt>L2 按需工具</dt>
                      <dd>{formatSnapshotBlocks(snap.layer2_tool_pulls, "无")}</dd>
                    </div>
                    {(snap.skipped_blocks ?? []).length > 0 && (
                      <div className="cp-dev-kv-row is-warn">
                        <dt>已跳过 / 裁剪</dt>
                        <dd>{formatSnapshotBlocks(snap.skipped_blocks, "")}</dd>
                      </div>
                    )}
                  </dl>
                </section>
              )}

              <section className="cp-dev-subpanel">
                <div className="cp-dev-subpanel-head">
                  <h3 className="cp-dev-subpanel-title">执行瀑布树（含子代理嵌套 Span）</h3>
                  <button
                    type="button"
                    className="cp-dev-link-btn"
                    onClick={() => onOpenFullTrace(shortCode, "context", detail.linked_trajectory_id)}
                  >
                    查看 4-Zone 逐轮 Diff →
                  </button>
                </div>
                {spans.length > 0 ? (
                  <GenAISpanTree
                    shortCode={shortCode}
                    otelTraceId={detail.otel_trace_id}
                    spans={spans}
                    totalDurationMs={detail.duration_ms}
                    totalCostCny={detail.cost_cny}
                    cacheHitRate={detail.cache_summary?.cache_hit_rate ?? null}
                    cacheSavingsCny={detail.cache_summary?.cache_savings_cny ?? null}
                    compact
                  />
                ) : (
                  <p className="cp-dev-empty-line">当前 Trace 未记录明细 Span。</p>
                )}
              </section>
            </>
          )}
        </div>
      </aside>
    </div>
  );
}
