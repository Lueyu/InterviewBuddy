import type { CognitiveHealthData } from "../../api/devTelemetry";
import { SkeletonGrid, SkeletonRows } from "../kit/MotionFeedback";
import { knowledgeDomainLabel, memoryPipelineLabel, ragMissReasonLabel, rerankModeLabel } from "./consoleLabels";
import { fmtMs, fmtNum, fmtPct } from "./devTelemetryHelpers";

interface CognitiveMemoryRagTabProps {
  data: CognitiveHealthData | null;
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

export function CognitiveMemoryRagTab({
  data,
  loading,
  error,
  onRetry,
  onOpenTrace,
}: CognitiveMemoryRagTabProps) {
  if (loading && !data) {
    return (
      <div className="cp-dev-page-stack" data-testid="dev-view-cognitive">
        <SkeletonGrid cards={4} />
        <SkeletonRows rows={6} />
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="cp-dev-card" data-testid="dev-view-cognitive">
        <div className="cp-dev-alert-box is-err">
          <div className="cp-dev-alert-title">加载记忆与检索健康数据失败</div>
          <p className="cp-dev-alert-copy">{error}</p>
          <button type="button" className="cp-dev-btn" onClick={onRetry}>
            重新加载
          </button>
        </div>
      </div>
    );
  }

  const mem = data?.memory;
  const rag = data?.rag;
  const tiers = mem?.tiers ?? {};
  const core = tiers.core ?? {};
  const ltm = tiers.long_term ?? {};
  const stm = tiers.short_term ?? {};
  const emb = mem?.embedding_alignment;
  const nli = mem?.nli_summary;
  const nliDegraded = (nli?.degraded_no_supersede ?? 0) + (nli?.lexical_fallback ?? 0);
  const l1 = rag?.caches?.l1 ?? {};
  const l2 = rag?.caches?.l2 ?? {};
  const l1Total = (l1.hits ?? 0) + (l1.misses ?? 0);
  const l2Total = (l2.hits ?? 0) + (l2.misses ?? 0);
  const winLabel = data?.window_days === 1 ? "24h" : `${data?.window_days ?? 14}d`;
  const rrDegradedBm25 = rag?.rerank?.counts?.degraded_bm25 ?? 0;
  const rrDegradedRrf = rag?.rerank?.counts?.degraded_rrf ?? 0;

  return (
    <div className="cp-dev-page-stack" data-testid="dev-view-cognitive">
      {error && data && (
        <div className="cp-dev-alert-box is-err" role="alert" data-testid="cognitive-refresh-error">
          <div className="cp-dev-alert-title">刷新记忆与检索数据失败（当前显示上次快照）</div>
          <p className="cp-dev-alert-copy">{error}</p>
          <button type="button" className="cp-dev-btn is-sm" onClick={onRetry}>重试</button>
        </div>
      )}
      {/* 4 De-Boxed Swiss Hairline Cognitive KPIs */}
      <section className="cp-dev-kpi-strip" data-testid="cognitive-kpi-strip">
        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">3-Tier 记忆规模 / {winLabel} 活跃召回</span>
          <strong className="cp-dev-kpi-value cp-dev-tabular">
            {fmtNum(mem?.total_items)} 条 · {fmtPct(mem?.active_recall_pct)}
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            核心 {core.total ?? 0} · 长期 {ltm.total ?? 0} · 短期 {stm.total ?? 0} · 向量错配 {emb?.mismatch_count ?? 0}
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">NLI 冲突消解（{winLabel}） / 降级（本次启动）</span>
          <strong className={`cp-dev-kpi-value cp-dev-tabular ${nliDegraded > 0 ? "is-err" : ""}`}>
            {fmtNum(nli?.total_resolutions)} 次 · {nliDegraded} 降级
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            未覆写降级 {nli?.degraded_no_supersede ?? 0} · 词法兜底 {nli?.lexical_fallback ?? 0} · Epoch 回退{" "}
            {nli?.epoch_fail_open ?? 0}
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">RAG 缓存（本次启动） &amp; 检索 P95（{winLabel}）</span>
          <strong className="cp-dev-kpi-value is-accent cp-dev-tabular">
            {fmtPct(rag?.caches?.combined_hit_rate_pct)} · {fmtMs(rag?.retrieval?.p95_ms)}
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            L1 {l1.hits ?? 0}/{l1Total} · L2 {l2.hits ?? 0}/{l2Total} · {fmtNum(rag?.index_coverage?.total_chunks)} 块
          </span>
        </article>

        <article className="cp-dev-kpi-cell">
          <span className="cp-dev-kpi-label">重排降级（本次启动） / 空召回（{winLabel}）</span>
          <strong
            className={`cp-dev-kpi-value cp-dev-tabular ${(rag?.miss_count ?? 0) > 0 || (rag?.rerank?.degraded_rate_pct ?? 0) > 0 ? "is-warn" : ""}`}
          >
            {fmtPct(rag?.rerank?.degraded_rate_pct)} · {fmtNum(rag?.miss_count)} 例
          </strong>
          <span className="cp-dev-kpi-sub cp-dev-tabular">
            精排 {rag?.rerank?.counts?.cross_encoder ?? 0} · BM25 {rrDegradedBm25}
            {rrDegradedRrf > 0 ? ` · RRF ${rrDegradedRrf}` : ""} · 拒答 {fmtPct(rag?.rerank?.refused_rate_pct)}
          </span>
        </article>
      </section>

      {/* Upper 2-Col Row: 3-Tier Memory Lifecycle + Memory Pipelines */}
      <div className="cp-dev-two-col">
        <section className="cp-dev-card cp-dev-equal-card" data-testid="cognitive-memory-tiers">
          <h2 className="cp-dev-card-title">3-Tier 记忆库状态与向量一致性</h2>
          <div className="cp-dev-kv-rows">
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">核心档案（常驻前缀）</div>
                <div className="cp-dev-cell-sub">活跃 {core.ACTIVE ?? 0} · 零裁剪 · 前缀稳定</div>
              </div>
              <strong className="cp-dev-tabular">{core.total ?? 0} 条</strong>
            </div>
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">长期语义记忆</div>
                <div className="cp-dev-cell-sub">
                  活跃 {ltm.ACTIVE ?? 0} · 候选 {ltm.CANDIDATE ?? 0} · 已替代 {ltm.SUPERSEDED ?? 0}
                </div>
              </div>
              <strong className="cp-dev-tabular">{ltm.total ?? 0} 条</strong>
            </div>
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">短期工作记忆（带 TTL）</div>
                <div className="cp-dev-cell-sub">
                  活跃 {stm.ACTIVE ?? 0} · 已过期 {stm.EXPIRED ?? 0} · 已忽略 {stm.DISMISSED ?? 0}
                </div>
              </div>
              <strong className="cp-dev-tabular">{stm.total ?? 0} 条</strong>
            </div>
            <div className="cp-dev-list-row">
              <div>
                <div className="cp-dev-row-title">Embedding 模型对齐校验</div>
                <div className="cp-dev-cell-sub cp-dev-tabular">
                  {emb?.active_model || "未配置向量模型"} · 已向量化 {emb?.embedded_active_items ?? 0} 条
                </div>
              </div>
              <strong className={`cp-dev-tabular ${(emb?.mismatch_count ?? 0) > 0 ? "is-err-text" : ""}`}>
                {(emb?.mismatch_count ?? 0) > 0 ? `${emb?.mismatch_count} 条错配` : "0 条错配"}
              </strong>
            </div>
          </div>
          <p className="cp-dev-card-foot">召回门控：主阈值 0.16 · 次阈值 0.10 · 同会话软上限 2 条</p>
        </section>

        <section className="cp-dev-card cp-dev-equal-card" data-testid="cognitive-memory-pipelines">
          <div className="cp-dev-card-head">
            <h2 className="cp-dev-card-title">记忆抽取、NLI 消解与 Epoch 压缩管线</h2>
            <span className="cp-dev-card-meta">近 {data?.window_days ?? 14}d · 按异常优先</span>
          </div>
          <div className="cp-dev-kv-rows">
            {(mem?.pipelines ?? []).map((p) => {
              const hasIssue = p.errors > 0 || p.degraded_fallbacks > 0;
              return (
                <div
                  key={p.name}
                  className={`cp-dev-list-row ${p.sample_trace_ref ? "is-clickable" : ""}`}
                  tabIndex={p.sample_trace_ref ? 0 : undefined}
                  role={p.sample_trace_ref ? "button" : undefined}
                  onClick={() => p.sample_trace_ref && onOpenTrace(p.sample_trace_ref)}
                  onKeyDown={(e) => p.sample_trace_ref && rowActivate(e, () => onOpenTrace(p.sample_trace_ref!))}
                >
                  <div>
                    <div className="cp-dev-row-title">{memoryPipelineLabel(p.name)}</div>
                    <div className="cp-dev-cell-sub cp-dev-tabular">
                      {p.calls} 次调用 · 报错 {p.errors} · 降级回退 {p.degraded_fallbacks}
                    </div>
                  </div>
                  <div className="cp-dev-row-right cp-dev-tabular">
                    <span className="cp-dev-cell-muted">{fmtMs(p.p95_ms)}</span>
                    <span className={p.errors > 0 ? "is-err-text" : p.degraded_fallbacks > 0 ? "is-warn-text" : "cp-dev-cell-muted"}>
                      {hasIssue
                        ? [
                            p.errors > 0 ? `${p.errors} 报错` : null,
                            p.degraded_fallbacks > 0 ? `${p.degraded_fallbacks} 降级` : null,
                          ]
                            .filter(Boolean)
                            .join(" / ")
                        : "正常"}
                    </span>
                    {p.sample_trace_ref ? (
                      <span className="cp-dev-trace-pill">{p.sample_trace_ref} →</span>
                    ) : (
                      <span className="cp-dev-cell-muted">—</span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      </div>

      {/* Lower Card: RAG Hybrid Retrieval, Rerank Gate & Empty-Recall Samples */}
      <section className="cp-dev-card" data-testid="cognitive-rag-card">
        <div className="cp-dev-card-head">
          <h2 className="cp-dev-card-title">RAG 混合检索、重排门控与空召回样本</h2>
          <span className="cp-dev-card-meta cp-dev-tabular">
            向量覆盖 {fmtPct(rag?.index_coverage?.vector_coverage_pct)}（{fmtNum(rag?.index_coverage?.embedded_chunks)}{" "}
            / {fmtNum(rag?.index_coverage?.total_chunks)} 块）· 索引待建 {rag?.index_coverage?.pending_index_docs ?? 0}
            {(rag?.index_coverage?.failed_index_docs ?? 0) > 0
              ? ` · 失败 ${rag?.index_coverage?.failed_index_docs}`
              : ""}
          </span>
        </div>

        {(rag?.miss_samples?.length ?? 0) === 0 ? (
          <p className="cp-dev-empty-line">当前时间窗内无知识库空召回或重排拒答诊断样本。</p>
        ) : (
          <div className="cp-dev-table-wrap">
            <table className="cp-dev-table">
              <thead>
                <tr>
                  <th>检索查询与知识域</th>
                  <th>重排模式</th>
                  <th>命中 / 覆盖度</th>
                  <th>耗时</th>
                  <th>降级或空召回原因</th>
                  <th className="is-right">样本现场</th>
                </tr>
              </thead>
              <tbody>
                {(rag?.miss_samples ?? []).map((s) => (
                  <tr
                    key={s.id}
                    className={s.trace_ref ? "is-clickable" : ""}
                    tabIndex={s.trace_ref ? 0 : undefined}
                    role={s.trace_ref ? "button" : undefined}
                    onClick={() => s.trace_ref && onOpenTrace(s.trace_ref)}
                    onKeyDown={(e) => s.trace_ref && rowActivate(e, () => onOpenTrace(s.trace_ref!))}
                  >
                    <td>
                      <div className="cp-dev-row-title">{s.query_preview}</div>
                      <div className="cp-dev-cell-sub">{knowledgeDomainLabel(s.domain)}</div>
                    </td>
                    <td>
                      <span className={`cp-dev-pill ${s.rerank_mode === "refused" ? "is-err" : "is-warn"}`}>
                        {rerankModeLabel(s.rerank_mode)}
                      </span>
                    </td>
                    <td className="cp-dev-tabular">
                      {s.chunks_returned} 块
                      {s.coverage_or_score != null ? ` · ${Number(s.coverage_or_score).toFixed(2)}` : ""}
                    </td>
                    <td className="cp-dev-tabular">{fmtMs(s.duration_ms)}</td>
                    <td className="cp-dev-cell-muted">{ragMissReasonLabel(s.reason)}</td>
                    <td className="is-right">
                      {s.trace_ref ? (
                        <span className="cp-dev-trace-pill cp-dev-tabular">{s.trace_ref} →</span>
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
    </div>
  );
}
