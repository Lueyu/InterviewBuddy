import type { DiagnosticDetailData, DiagnosticListItem } from "../../api/devTelemetry";
import type { EvalFeedbackSnapshot } from "../../api/evalTelemetry";
import { SkeletonArticle, SkeletonRows } from "../kit/MotionFeedback";
import { sourceLabel, statusLabel } from "./consoleLabels";
import {
  FEEDBACK_SOURCE_LABELS,
  REPRO_LAYER_OPTIONS,
  feedbackStatusClass,
  fmtMs,
  fmtShortTime,
  outcomeBadgeClass,
  userActionLabel,
  type ReproLayerTab,
} from "./devTelemetryHelpers";

interface DevReproTabProps {
  feedbackStatusFilter: string;
  onChangeFeedbackStatusFilter: (next: string) => void;
  feedbackState: string;
  onRefreshFeedback: () => void;
  feedbackItems: EvalFeedbackSnapshot[];
  busyFeedbackIds: Set<number>;
  onResolveFeedback: (id: number, targetStatus: "RESOLVED" | "DISMISSED") => Promise<void>;
  diagTotal: number;
  diagCategory: string;
  onChangeDiagCategory: (next: string) => void;
  diagOutcome: string;
  onChangeDiagOutcome: (next: string) => void;
  diagSearch: string;
  onChangeDiagSearch: (next: string) => void;
  diagList: DiagnosticListItem[];
  diagLoading?: boolean;
  selectedDiagId: number | null;
  onSelectDiagId: (id: number) => void;
  detailLoading: boolean;
  selectedDetail: DiagnosticDetailData | null;
  activeLayerTab: ReproLayerTab;
  onChangeLayerTab: (next: ReproLayerTab) => void;
  exportLayers: string[];
  onToggleLayer: (key: string) => void;
  includeSimilar: boolean;
  onChangeIncludeSimilar: (next: boolean) => void;
  includePrompt: boolean;
  onChangeIncludePrompt: (next: boolean) => void;
  exportBusy: boolean;
  onCopySingleExport: (format: "markdown" | "pytest") => Promise<void>;
  onDownloadSingleJson: () => Promise<void>;
  singlePreview: string | null;
}

export function DevReproTab({
  feedbackStatusFilter,
  onChangeFeedbackStatusFilter,
  feedbackState,
  onRefreshFeedback,
  feedbackItems,
  busyFeedbackIds,
  onResolveFeedback,
  diagTotal,
  diagCategory,
  onChangeDiagCategory,
  diagOutcome,
  onChangeDiagOutcome,
  diagSearch,
  onChangeDiagSearch,
  diagList,
  diagLoading = false,
  selectedDiagId,
  onSelectDiagId,
  detailLoading,
  selectedDetail,
  activeLayerTab,
  onChangeLayerTab,
  exportLayers,
  onToggleLayer,
  includeSimilar,
  onChangeIncludeSimilar,
  includePrompt,
  onChangeIncludePrompt,
  exportBusy,
  onCopySingleExport,
  onDownloadSingleJson,
  singlePreview,
}: DevReproTabProps) {
  return (
    <div className="cp-dev-main-col" data-testid="dev-view-repro">
      {/* Integrated User Feedback Triage Table */}
      <section className="cp-dev-card" data-testid="dev-feedback-triage">
        <div className="cp-dev-card-head">
          <div>
            <h3>反馈处理</h3>
            <span className="cp-dev-card-sub">
              核对全局反馈、题目歧义和伴学点踩记录。
            </span>
          </div>
          <div className="cp-dev-filter-bar">
            <select
              className="cp-dev-select"
              aria-label="筛选反馈状态"
              value={feedbackStatusFilter}
              onChange={(e) => onChangeFeedbackStatusFilter(e.target.value)}
            >
              <option value="all">全部状态</option>
              <option value="NEW">待处理</option>
              <option value="RESOLVED">已处理</option>
              <option value="DISMISSED">已忽略</option>
            </select>
            <button
              type="button"
              className="cp-dev-btn is-sm"
              disabled={feedbackState === "loading"}
              onClick={onRefreshFeedback}
            >
              刷新反馈
            </button>
          </div>
        </div>

        {feedbackState === "failed" ? (
          <div className="cp-dev-error-banner" role="alert">加载反馈失败，请刷新反馈后重试。</div>
        ) : feedbackState === "loading" && feedbackItems.length === 0 ? (
          <SkeletonRows rows={3} compact label="正在加载反馈…" />
        ) : feedbackItems.length === 0 ? (
          <p className="cp-dev-empty" role="status">
            当前筛选条件下暂无用户反馈快照。
          </p>
        ) : (
          <div className="cp-dev-table-wrap">
            <table className="cp-dev-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>来源</th>
                  <th>路由 / 视口</th>
                  <th>原因 / 备注</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {feedbackItems.map((fb) => {
                  const isBusy = busyFeedbackIds.has(fb.id);
                  const isOpen = fb.status !== "RESOLVED" && fb.status !== "DISMISSED";
                  return (
                    <tr key={fb.id} data-testid={`dev-feedback-row-${fb.id}`}>
                      <td className="cp-dev-tabular">{fmtShortTime(fb.created_at)}</td>
                      <td>
                        <span className="cp-dev-tag-chip">
                          {FEEDBACK_SOURCE_LABELS[fb.source_kind] || "其他反馈"}
                        </span>
                      </td>
                      <td className="cp-dev-mono">
                        {fb.route || "--"}
                        {fb.viewport ? ` · ${fb.viewport}` : ""}
                      </td>
                      <td>
                        {fb.reason_tag && (
                          <span className="cp-dev-tag-chip" style={{ marginRight: 6 }}>
                            {fb.reason_tag}
                          </span>
                        )}
                        <span>{fb.note || "--"}</span>
                      </td>
                      <td>
                        <span className={`cp-dev-status-pill ${feedbackStatusClass(fb.status)}`}>
                          {statusLabel(fb.status)}
                        </span>
                      </td>
                      <td>
                        {isOpen ? (
                          <div className="cp-dev-action-row">
                            <button
                              type="button"
                              className="cp-dev-btn is-sm is-primary"
                              disabled={isBusy}
                              data-testid={`dev-feedback-resolve-${fb.id}`}
                              onClick={() => void onResolveFeedback(fb.id, "RESOLVED")}
                            >
                              标记已处理
                            </button>
                            <button
                              type="button"
                              className="cp-dev-btn is-sm"
                              disabled={isBusy}
                              data-testid={`dev-feedback-dismiss-${fb.id}`}
                              onClick={() => void onResolveFeedback(fb.id, "DISMISSED")}
                            >
                              忽略
                            </button>
                          </div>
                        ) : (
                          <span className="cp-dev-card-sub">{fb.resolved_note || "已归档"}</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 4-Layer Repro Filters */}
      <div className="cp-dev-filter-bar">
        <select
          className="cp-dev-select"
          aria-label="按诊断类别筛选"
          value={diagCategory}
          onChange={(e) => onChangeDiagCategory(e.target.value)}
        >
          <option value="all">全部类别 ({diagTotal})</option>
          <option value="exam_generation">{sourceLabel("exam_generation")}</option>
          <option value="exam_scoring">{sourceLabel("exam_scoring")}</option>
          <option value="voice_mock">{sourceLabel("voice_mock")}</option>
          <option value="edge_daemon">{sourceLabel("edge_daemon")}</option>
          <option value="study_chat">{sourceLabel("study_chat")}</option>
          <option value="online_eval">{sourceLabel("online_eval")}</option>
          <option value="api_error">{sourceLabel("api_error")}</option>
          <option value="client_error">{sourceLabel("client_error")}</option>
        </select>
        <select
          className="cp-dev-select"
          aria-label="按结果状态筛选"
          value={diagOutcome}
          onChange={(e) => onChangeDiagOutcome(e.target.value)}
        >
          <option value="all">全部结果</option>
          <option value="failed">{statusLabel("failed")}</option>
          <option value="bank_fallback_pass">{statusLabel("bank_fallback_pass")}</option>
          <option value="ai_repaired_pass">{statusLabel("ai_repaired_pass")}</option>
          <option value="ai_first_pass">{statusLabel("ai_first_pass")}</option>
        </select>
        <input
          type="search"
          className="cp-dev-input"
          placeholder="搜索错误码、关联编号或模型…"
          value={diagSearch}
          onChange={(e) => onChangeDiagSearch(e.target.value)}
        />
      </div>

      {/* 3-Column 4-Layer Repro Workbench */}
      <div className="cp-dev-repro-grid">
        <div className="cp-dev-stream-list" data-testid="dev-diag-stream">
          {diagLoading && diagList.length === 0 ? (
            <SkeletonRows rows={4} compact label="正在加载诊断事件…" />
          ) : diagList.length === 0 ? (
            <p className="cp-dev-empty">当前筛选条件下无诊断事件。</p>
          ) : (
            diagList.map((item) => {
              const disposal = userActionLabel(item.user_action);
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`cp-dev-stream-item${selectedDiagId === item.id ? " is-selected" : ""}`}
                  data-testid={`dev-diag-row-${item.id}`}
                  onClick={() => onSelectDiagId(item.id)}
                >
                  <div className="cp-dev-stream-head">
                    <span className="cp-dev-stream-code">{sourceLabel(item.category)}</span>
                    <span className={`cp-dev-status-pill ${outcomeBadgeClass(item.outcome)}`}>
                      {statusLabel(item.outcome)}
                    </span>
                  </div>
                  <div className="cp-dev-stream-meta cp-dev-tabular">
                    <span>{item.model || "--"}</span>
                    <span>{fmtMs(item.duration_ms)}</span>
                    <span>{fmtShortTime(item.created_at)}</span>
                  </div>
                  {disposal && <span className="cp-dev-tag-chip">{disposal}</span>}
                </button>
              );
            })
          )}
        </div>

        <section className="cp-dev-card" data-testid="dev-repro-inspector">
          {detailLoading ? (
            <SkeletonArticle label="正在加载 4 层复现明细…" />
          ) : !selectedDetail ? (
            <p className="cp-dev-empty">选择诊断事件查看复现上下文。</p>
          ) : (
            <>
              <div className="cp-dev-card-head">
                <div>
                  <h3>诊断详情 · {sourceLabel(selectedDetail.category)}</h3>
                  <span className="cp-dev-card-sub cp-dev-tabular">
                    {fmtShortTime(selectedDetail.created_at)} · {selectedDetail.model || "--"} · TTFT{" "}
                    {fmtMs(selectedDetail.ttft_ms)} · 总耗时 {fmtMs(selectedDetail.duration_ms)} · 近 14
                    天相似 {selectedDetail.similar_count_14d} 次
                  </span>
                </div>
                <span className={`cp-dev-status-pill ${outcomeBadgeClass(selectedDetail.outcome)}`}>
                  {statusLabel(selectedDetail.outcome)}
                </span>
              </div>

              {selectedDetail.error_code && (
                <p className="cp-dev-card-sub">
                  诊断代码 <code>{selectedDetail.error_code}</code>
                </p>
              )}
              {selectedDetail.attribution && (
                <div className="cp-dev-validation-card">
                  <strong>{selectedDetail.attribution.headline}</strong>
                  <p style={{ margin: 0, color: "var(--dev-ink-secondary)" }}>
                    根因：{selectedDetail.attribution.cause}
                  </p>
                  <p style={{ margin: 0, color: "var(--dev-accent)" }}>
                    建议：{selectedDetail.attribution.suggestion}
                  </p>
                </div>
              )}

              <div className="cp-dev-layer-tabs" role="tablist">
                {(
                  [
                    ["validation", "L3 校验 Diff"],
                    ["input", "L1 入参"],
                    ["raw_output", "L2 原始输出"],
                    ["context", "L4 上下文"],
                    ["all", "全部 JSON"],
                  ] as const
                ).map(([k, lbl]) => (
                  <button
                    key={k}
                    type="button"
                    role="tab"
                    aria-selected={activeLayerTab === k}
                    className={`cp-dev-layer-tab${activeLayerTab === k ? " is-active" : ""}`}
                    onClick={() => onChangeLayerTab(k)}
                  >
                    {lbl}
                  </button>
                ))}
              </div>

              <pre className="cp-dev-pre">
                {JSON.stringify(
                  activeLayerTab === "all"
                    ? selectedDetail.repro_payload
                    : activeLayerTab === "validation"
                      ? selectedDetail.repro_payload?.validation ?? selectedDetail.summary
                      : activeLayerTab === "input"
                        ? selectedDetail.repro_payload?.input ?? {}
                        : activeLayerTab === "raw_output"
                          ? selectedDetail.repro_payload?.llm_rounds ?? {}
                          : {
                              correlation_id: selectedDetail.correlation_id,
                              prompt_bundle_version: selectedDetail.prompt_bundle_version,
                              summary: selectedDetail.summary,
                              bank_backfill: selectedDetail.repro_payload?.bank_backfill,
                            },
                  null,
                  2,
                )}
              </pre>
            </>
          )}
        </section>

        <aside className="cp-dev-export-rail" data-testid="dev-repro-bundle-builder">
          <section className="cp-dev-card">
            <div className="cp-dev-card-head">
              <div>
                <h3>单条复现包构建器</h3>
                <span className="cp-dev-card-sub">支持 Markdown / Pytest / JSON</span>
              </div>
            </div>
            <div className="cp-dev-check-list">
              {REPRO_LAYER_OPTIONS.map((opt) => (
                <label key={opt.key} className="cp-dev-check-item">
                  <input
                    type="checkbox"
                    checked={exportLayers.includes(opt.key)}
                    onChange={() => onToggleLayer(opt.key)}
                  />
                  <span>{opt.label}</span>
                </label>
              ))}
              <label className="cp-dev-check-item">
                <input
                  type="checkbox"
                  checked={includeSimilar}
                  onChange={(e) => onChangeIncludeSimilar(e.target.checked)}
                />
                <span>附带相似历史案例统计</span>
              </label>
              <label className="cp-dev-check-item">
                <input
                  type="checkbox"
                  checked={includePrompt}
                  onChange={(e) => onChangeIncludePrompt(e.target.checked)}
                />
                <span>附带 Prompt 版本指纹</span>
              </label>
            </div>

            <div className="cp-dev-action-row">
              <button
                type="button"
                className="cp-dev-btn is-primary"
                disabled={!selectedDiagId || exportBusy}
                data-testid="dev-copy-single-md"
                onClick={() => void onCopySingleExport("markdown")}
              >
                复制复现 Markdown
              </button>
              <button
                type="button"
                className="cp-dev-btn"
                disabled={!selectedDiagId || exportBusy}
                onClick={() => void onCopySingleExport("pytest")}
              >
                复制 Pytest
              </button>
              <button
                type="button"
                className="cp-dev-btn"
                disabled={!selectedDiagId || exportBusy}
                onClick={() => void onDownloadSingleJson()}
              >
                下载 JSON
              </button>
            </div>

            {singlePreview && <pre className="cp-dev-pre">{singlePreview.slice(0, 1200)}</pre>}
          </section>
        </aside>
      </div>
    </div>
  );
}
