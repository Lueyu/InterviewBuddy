import { useEffect, useMemo, useState } from "react";
import { Download, GitBranch } from "lucide-react";
import "./genaiSpanTree.css";

export interface OTelSpanNode {
  id?: number | string;
  otel_trace_id?: string | null;
  otel_span_id?: string | null;
  parent_span_id?: string | null;
  span_kind?: string | null;
  name: string;
  status: string;
  duration_ms: number;
  offset_ms?: number;
  cost_cny?: number | null;
  depth?: number;
  started_at?: string | null;
  ended_at?: string | null;
  attributes?: Record<string, unknown> | null;
  detail?: Record<string, unknown> | null;
}

interface GenAISpanTreeProps {
  shortCode?: string;
  otelTraceId?: string | null;
  spans: OTelSpanNode[];
  totalDurationMs?: number | null;
  totalCostCny?: number | null;
  cacheHitRate?: number | null;
  cacheSavingsCny?: number | null;
  compact?: boolean;
  locale?: string;
  onExportOtlp?: () => void | Promise<unknown>;
  exportingOtlp?: boolean;
  exportNotice?: string | null;
}

type VisualTone = "ok" | "cache-hit" | "healed" | "error";

function numAttr(attrs: Record<string, unknown>, detail: Record<string, unknown>, ...keys: string[]): number | null {
  for (const key of keys) {
    const a = attrs[key];
    if (typeof a === "number" && Number.isFinite(a)) return a;
    const d = detail[key];
    if (typeof d === "number" && Number.isFinite(d)) return d;
  }
  return null;
}

function strAttr(attrs: Record<string, unknown>, detail: Record<string, unknown>, ...keys: string[]): string | null {
  for (const key of keys) {
    const a = attrs[key];
    if (typeof a === "string" && a.trim()) return a.trim();
    const d = detail[key];
    if (typeof d === "string" && d.trim()) return d.trim();
  }
  return null;
}

function formatDurationMs(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "—";
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`;
  return `${Math.round(ms)}ms`;
}

export function formatCnyCost(cost: number | null | undefined, unknownLabel = "未知"): string {
  if (cost == null || !Number.isFinite(cost)) return unknownLabel;
  if (cost === 0) return "¥0.0000";
  if (cost < 0.01) return `¥${cost.toFixed(4)}`;
  return `¥${cost.toFixed(2)}`;
}

function formatTok(n: number | null): string {
  if (n == null || !Number.isFinite(n)) return "—";
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(Math.round(n));
}

function spanVisualTone(span: OTelSpanNode): VisualTone {
  const attrs = span.attributes || {};
  const det = span.detail || {};
  const st = (span.status || "").toUpperCase();
  if (st === "ERROR" || st === "FAILED") return "error";
  if (
    st === "HEALED" ||
    Boolean(attrs["interviewbuddy.self_healed"]) ||
    Boolean(attrs["careerpilot.self_healed"]) ||
    Boolean(det.self_healed) ||
    Boolean(det.tool_self_healed) ||
    Boolean(det.degraded) ||
    Boolean(det.fallback_used)
  ) {
    return "healed";
  }
  const cached = numAttr(attrs, det, "gen_ai.usage.cached_tokens", "cached_tokens");
  if (cached != null && cached > 0) return "cache-hit";
  return "ok";
}

function spanPillText(span: OTelSpanNode, tone: VisualTone, isEn: boolean): string | null {
  const attrs = span.attributes || {};
  const det = span.detail || {};
  const errType = strAttr(attrs, det, "error.type", "error_code", "error_kind");
  if (tone === "error") {
    return errType ? `${errType.toUpperCase()} · ${isEn ? "error" : "异常"}` : isEn ? "ERROR" : "异常";
  }
  if (tone === "healed") {
    return errType
      ? `${isEn ? "HEALED" : "自愈"} · ${errType}`
      : isEn
        ? "HEALED · Retry"
        : "自愈重放";
  }
  const cached = numAttr(attrs, det, "gen_ai.usage.cached_tokens", "cached_tokens");
  const prompt = numAttr(attrs, det, "gen_ai.usage.input_tokens", "prompt_tokens");
  if (tone === "cache-hit" && cached != null) {
    const pct = prompt && prompt > 0 ? Math.round((cached / prompt) * 100) : null;
    return pct != null ? `CACHE HIT ${pct}%` : `CACHED ${formatTok(cached)}`;
  }
  const totalTok = numAttr(attrs, det, "gen_ai.usage.total_tokens", "total_tokens");
  if (totalTok != null && totalTok > 0) {
    const kind = strAttr(attrs, det, "tool.name") || strAttr(attrs, det, "gen_ai.operation.name");
    return kind ? `${kind} · ${formatTok(totalTok)} tok` : `${formatTok(totalTok)} tok`;
  }
  const toolStatus = strAttr(attrs, det, "tool.status");
  if (toolStatus) return toolStatus;
  return null;
}

export function buildClientOtlpBundle(shortCode: string | undefined, otelTraceId: string | null | undefined, spans: OTelSpanNode[]) {
  const traceId = otelTraceId || "0".repeat(32);
  return {
    resourceSpans: [
      {
        resource: {
          attributes: [
            { key: "service.name", value: { stringValue: "interviewbuddy-web-client" } },
            ...(shortCode ? [{ key: "interviewbuddy.trace.short_code", value: { stringValue: shortCode } }] : []),
          ],
        },
        scopeSpans: [
          {
            scope: { name: "interviewbuddy.genai.tracing", version: "k3-v1" },
            spans: spans.map((s, idx) => ({
              traceId: s.otel_trace_id || traceId,
              spanId: s.otel_span_id || String(idx + 1).padStart(16, "0"),
              ...(s.parent_span_id ? { parentSpanId: s.parent_span_id } : {}),
              name: s.name,
              durationMs: s.duration_ms,
              status: { code: (s.status || "").toUpperCase() === "ERROR" ? 2 : 1 },
              attributes: Object.entries(s.attributes || {}).map(([key, val]) => ({
                key,
                value:
                  typeof val === "number"
                    ? { doubleValue: val }
                    : typeof val === "boolean"
                      ? { boolValue: val }
                      : { stringValue: Array.isArray(val) ? JSON.stringify(val) : String(val) },
              })),
            })),
          },
        ],
      },
    ],
  };
}

export function triggerOtlpDownload(filename: string, payload: unknown) {
  if (typeof document === "undefined" || typeof URL?.createObjectURL !== "function") return;
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const href = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = href;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(href);
}

function GenAISpanTree({
  shortCode,
  otelTraceId,
  spans,
  totalDurationMs,
  totalCostCny,
  cacheHitRate,
  compact = false,
  locale = "zh-CN",
  onExportOtlp,
  exportingOtlp = false,
  exportNotice,
}: GenAISpanTreeProps) {
  const isEn = locale.startsWith("en");
  const L = (zh: string, en: string) => (isEn ? en : zh);

  const normalizedSpans = useMemo(() => {
    return spans.map((s, index) => ({
      ...s,
      _key: String(s.otel_span_id || s.id || `${s.name}-${index}`),
      depth: typeof s.depth === "number" ? s.depth : 0,
      offset_ms: typeof s.offset_ms === "number" ? Math.max(0, s.offset_ms) : 0,
    }));
  }, [spans]);

  const [selectedKey, setSelectedKey] = useState<string | null>(() => {
    const interesting = normalizedSpans.find((s) => {
      const tone = spanVisualTone(s);
      return tone === "cache-hit" || tone === "healed" || tone === "error";
    });
    return (interesting || normalizedSpans[0])?._key ?? null;
  });

  useEffect(() => {
    if (!normalizedSpans.length) {
      setSelectedKey(null);
      return;
    }
    if (!selectedKey || !normalizedSpans.some((s) => s._key === selectedKey)) {
      const interesting = normalizedSpans.find((s) => {
        const tone = spanVisualTone(s);
        return tone === "cache-hit" || tone === "healed" || tone === "error";
      });
      setSelectedKey((interesting || normalizedSpans[0])._key);
    }
  }, [normalizedSpans, selectedKey]);

  const selected = normalizedSpans.find((s) => s._key === selectedKey) || normalizedSpans[0] || null;
  const maxSpanEnd = normalizedSpans.reduce(
    (acc, s) => Math.max(acc, (s.offset_ms || 0) + Math.max(0, s.duration_ms || 0)),
    0,
  );
  const timelineTotal = Math.max(1, totalDurationMs || 0, maxSpanEnd);

  const handleExport = () => {
    if (onExportOtlp) {
      void onExportOtlp();
      return;
    }
    const bundle = buildClientOtlpBundle(shortCode, otelTraceId, normalizedSpans);
    triggerOtlpDownload(`${shortCode || "trace"}-otlp.json`, bundle);
  };

  if (!normalizedSpans.length) {
    return (
      <div className={`cp-otel-tree ${compact ? "is-compact" : ""}`} data-testid="genai-span-tree">
        <p className="cp-otel-empty">{L("当前追踪暂无 Span 明细。", "No spans recorded on this trace.")}</p>
      </div>
    );
  }

  const selAttrs = selected?.attributes || {};
  const selDet = selected?.detail || {};
  const selTone = selected ? spanVisualTone(selected) : "ok";
  const selPill = selected ? spanPillText(selected, selTone, isEn) : null;
  const selSystem = strAttr(selAttrs, selDet, "gen_ai.system", "provider") || "—";
  const selModel = strAttr(selAttrs, selDet, "gen_ai.request.model", "model") || "—";
  const selInputTok = numAttr(selAttrs, selDet, "gen_ai.usage.input_tokens", "prompt_tokens");
  const selCachedTok = numAttr(selAttrs, selDet, "gen_ai.usage.cached_tokens", "cached_tokens");
  const selOutputTok = numAttr(selAttrs, selDet, "gen_ai.usage.output_tokens", "completion_tokens");
  const selReasTok = numAttr(selAttrs, selDet, "gen_ai.usage.reasoning_tokens", "reasoning_tokens");
  const selTtftMs = numAttr(selAttrs, selDet, "interviewbuddy.ttft_ms", "ttft_ms");
  const selBreakZone = strAttr(selAttrs, selDet, "interviewbuddy.prefix_break_zone", "prefix_break_zone");
  const selArgsPreview = strAttr(selAttrs, selDet, "arguments_preview");
  const selResultPreview = strAttr(selAttrs, selDet, "result_preview");
  const selValidationFields = Array.isArray(selDet.validation_fields)
    ? (selDet.validation_fields as unknown[]).map(String).filter(Boolean)
    : [];
  const selSubagent = selDet.subagent && typeof selDet.subagent === "object" ? (selDet.subagent as Record<string, unknown>) : null;
  const selTransport = strAttr(selAttrs, selDet, "interviewbuddy.transport", "transport") || "—";
  const chunkIds = Array.isArray(selAttrs["retrieval.chunk_ids"])
    ? (selAttrs["retrieval.chunk_ids"] as unknown[]).map(String)
    : Array.isArray(selDet.chunk_ids)
      ? (selDet.chunk_ids as unknown[]).map(String)
      : [];
  const ioSummary =
    strAttr(selAttrs, selDet, "interviewbuddy.io_summary", "careerpilot.io_summary", "io_summary", "rationale", "summary") ||
    strAttr(selAttrs, selDet, "tool.name");

  return (
    <div
      className={`cp-otel-tree ${compact ? "is-compact" : ""}`}
      data-testid="genai-span-tree"
    >
      <div className="cp-otel-tree-head">
        <div className="cp-otel-tree-title">
          <GitBranch size={16} strokeWidth={1.6} aria-hidden="true" />
          <span>
            {L("OTel GenAI 调用树", "OTel GenAI Span Tree")}
            {shortCode ? ` · ${shortCode}` : ""}
          </span>
        </div>
        <div className="cp-otel-tree-badges">
          {totalDurationMs != null && (
            <span className="cp-otel-pill is-accent cp-tabular">
              {L(`总耗时 ${formatDurationMs(totalDurationMs)}`, `Total ${formatDurationMs(totalDurationMs)}`)}
            </span>
          )}
          {totalCostCny != null && totalCostCny > 0 && (
            <span className="cp-otel-pill cp-tabular">{formatCnyCost(totalCostCny)}</span>
          )}
          {cacheHitRate != null && (
            <span className="cp-otel-pill is-pass cp-tabular">
              {L(`缓存命中 ${Math.round(cacheHitRate * 100)}%`, `Cache ${Math.round(cacheHitRate * 100)}%`)}
            </span>
          )}
        </div>
      </div>

      <div className="cp-otel-span-list" role="listbox" aria-label={L("OTel Span 时间轴", "OTel Span timeline")}>
        {normalizedSpans.map((span) => {
          const tone = spanVisualTone(span);
          const pill = spanPillText(span, tone, isEn);
          const isSelected = selected?._key === span._key;
          const depth = Math.min(4, Math.max(0, span.depth || 0));
          const leftPct = Math.max(0, Math.min(92, ((span.offset_ms || 0) / timelineTotal) * 100));
          const widthPct = Math.max(4, Math.min(100 - leftPct, ((span.duration_ms || 0) / timelineTotal) * 100));

          return (
            <button
              key={span._key}
              type="button"
              role="option"
              aria-selected={isSelected}
              className={`cp-otel-span-row is-${tone} ${isSelected ? "is-selected" : ""}`}
              style={{ paddingLeft: `${12 + depth * 16}px` }}
              onClick={() => setSelectedKey(span._key)}
            >
              <span className={`cp-otel-dot is-${tone}`} aria-hidden="true" />
              {compact && (
                <span className="cp-otel-depth cp-tabular" aria-hidden="true">
                  {depth}
                </span>
              )}
              <span className="cp-otel-span-name" title={span.name}>
                {span.name}
              </span>
              {!compact && pill && (
                <span className={`cp-otel-pill is-sm is-${tone} cp-tabular`}>{pill}</span>
              )}
              {!compact && (
                <span className="cp-otel-wf-track" aria-hidden="true">
                  <span
                    className={`cp-otel-wf-fill is-${tone}`}
                    style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                  />
                </span>
              )}
              <span className="cp-otel-span-dur cp-tabular">{formatDurationMs(span.duration_ms)}</span>
              <span className="cp-otel-span-cost cp-tabular">
                {(() => {
                  const tok = numAttr(span.attributes || {}, span.detail || {}, "gen_ai.usage.total_tokens", "total_tokens");
                  return tok != null && tok > 0 ? `${formatTok(tok)} tok` : "—";
                })()}
              </span>
            </button>
          );
        })}
      </div>

      {selected && (
        <section
          className="cp-otel-inspector"
          data-testid="span-inspector-card"
          aria-label={L("Span 属性详情", "Span Inspector")}
        >
          <div className="cp-otel-inspector-head">
            <div className="cp-otel-inspector-id cp-tabular">
              <strong>{selected.name}</strong>
              {selected.otel_span_id && <span>{` · ${selected.otel_span_id.slice(0, 8)}`}</span>}
              {selected.parent_span_id && (
                <span>{` · parent: ${selected.parent_span_id.slice(0, 8)}`}</span>
              )}
            </div>
            <div className="cp-otel-inspector-actions">
              {selPill && <span className={`cp-otel-pill is-${selTone} cp-tabular`}>{selPill}</span>}
              <button
                type="button"
                className="cp-otel-export-btn"
                onClick={handleExport}
                disabled={exportingOtlp}
              >
                <Download size={13} strokeWidth={1.7} aria-hidden="true" />
                <span>{exportingOtlp ? L("导出中…", "Exporting…") : L("导出 OTLP JSON", "Export OTLP JSON")}</span>
              </button>
            </div>
          </div>

          {exportNotice && <p className="cp-otel-export-note">{exportNotice}</p>}

          <div className={`cp-otel-attr-grid ${compact ? "is-two-col" : ""}`}>
            <div className="cp-otel-attr-cell">
              <span className="cp-otel-attr-k">gen_ai.system</span>
              <strong className="cp-otel-attr-v cp-tabular">{selSystem}</strong>
            </div>
            <div className="cp-otel-attr-cell">
              <span className="cp-otel-attr-k">gen_ai.request.model</span>
              <strong className="cp-otel-attr-v cp-tabular">{selModel}</strong>
            </div>
            <div className="cp-otel-attr-cell">
              <span className="cp-otel-attr-k">input / cached</span>
              <strong className="cp-otel-attr-v cp-tabular">
                {selInputTok != null || selCachedTok != null
                  ? `${selInputTok?.toLocaleString() ?? "—"} / ${selCachedTok?.toLocaleString() ?? "0"} tok`
                  : "—"}
              </strong>
            </div>
            {selTransport !== "—" && (
              <div className="cp-otel-attr-cell">
                <span className="cp-otel-attr-k">transport</span>
                <strong className="cp-otel-attr-v cp-tabular">{selTransport}</strong>
              </div>
            )}
            {(selOutputTok != null || selReasTok != null) && (
              <div className="cp-otel-attr-cell">
                <span className="cp-otel-attr-k">output / reasoning</span>
                <strong className="cp-otel-attr-v cp-tabular">
                  {`${selOutputTok?.toLocaleString() ?? "—"} / ${selReasTok?.toLocaleString() ?? "0"} tok`}
                </strong>
              </div>
            )}
            {selTtftMs != null && (
              <div className="cp-otel-attr-cell">
                <span className="cp-otel-attr-k">TTFT</span>
                <strong className="cp-otel-attr-v cp-tabular">{formatDurationMs(selTtftMs)}</strong>
              </div>
            )}
            {selBreakZone && (
              <div className="cp-otel-attr-cell">
                <span className="cp-otel-attr-k">prefix_break_zone</span>
                <strong className="cp-otel-attr-v cp-tabular">{selBreakZone}</strong>
              </div>
            )}
            {selSubagent && (
              <div className="cp-otel-attr-cell">
                <span className="cp-otel-attr-k">subagent</span>
                <strong className="cp-otel-attr-v cp-tabular">
                  {`stop=${String(selSubagent.stop_reason ?? "ok")} · wait=${formatDurationMs(Number(selSubagent.queue_wait_ms ?? 0))}`}
                </strong>
              </div>
            )}
          </div>

          {(Boolean(ioSummary) || Boolean(selArgsPreview) || Boolean(selResultPreview) || selValidationFields.length > 0 || chunkIds.length > 0 || typeof selAttrs["error.type"] === "string") && (
            <div className="cp-otel-io-well">
              <div className="cp-otel-io-meta">
                <span>{L("输入/输出与证据上下文", "I/O & Retrieval Context")}</span>
                {chunkIds.length > 0 && (
                  <code className="cp-tabular">{`retrieval.chunk_ids: [${chunkIds.join(", ")}]`}</code>
                )}
              </div>
              {ioSummary && <p className="cp-otel-io-text">{ioSummary}</p>}
              {selArgsPreview && <p className="cp-otel-io-text">{`${L("参数", "Args")}: ${selArgsPreview}`}</p>}
              {selResultPreview && <p className="cp-otel-io-text">{`${L("返回", "Result")}: ${selResultPreview}`}</p>}
              {selValidationFields.length > 0 && (
                <p className="cp-otel-io-err">{`validation_fields: ${selValidationFields.join(", ")}`}</p>
              )}
              {typeof selAttrs["error.type"] === "string" && (
                <p className="cp-otel-io-err">{`error.type=${selAttrs["error.type"]}`}</p>
              )}
            </div>
          )}
        </section>
      )}
    </div>
  );
}

export default GenAISpanTree;
