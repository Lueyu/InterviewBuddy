import { sourceLabel, statusLabel, stopReasonLabel } from "./consoleLabels";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  trajectoriesApi,
  type ToolReplayPolicy,
  type TrajectoryDetailResponse,
  type TrajectoryDiff,
  type TrajectoryDiffStepStatus,
  type TrajectoryReplayMode,
  type TrajectoryStep,
  type TrajectorySummary,
} from "../../api/trajectories";
import { SkeletonArticle, SkeletonRows } from "../kit/MotionFeedback";

interface TrajectoryReplayTabProps {
  availableModels: string[];
  onToast: (msg: string) => void;
  initialTrajectoryId?: number | null;
}

function fmtShortTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 19);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}`;
}

function fmtNum(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "0";
  return val.toLocaleString("en-US");
}

function fmtPctRatio(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return `${(val * 100).toFixed(1)}%`;
}

function diffStatusBadgeClass(status: TrajectoryDiffStepStatus): string {
  if (status === "inherited") return "is-inherited";
  if (status === "identical") return "is-ok";
  if (status === "diverged") return "is-err";
  if (status === "added") return "is-cyan";
  return "is-warn";
}

function diffStatusLabel(status: TrajectoryDiffStepStatus): string {
  switch (status) {
    case "inherited":
      return "inherited (继承)";
    case "identical":
      return "identical (一致)";
    case "diverged":
      return "diverged (分叉)";
    case "added":
      return "added (新增)";
    case "removed":
      return "removed (移除)";
    default:
      return status;
  }
}

function formatMessageContent(content: unknown): string {
  if (content === null || content === undefined) return "";
  if (typeof content === "string") return content;
  try {
    return JSON.stringify(content, null, 2);
  } catch {
    return String(content);
  }
}

export function TrajectoryReplayTab({
  availableModels,
  onToast,
  initialTrajectoryId,
}: TrajectoryReplayTabProps) {
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [modelFilter, setModelFilter] = useState<string>("all");
  const [includeEval, setIncludeEval] = useState<boolean>(false);

  const [items, setItems] = useState<TrajectorySummary[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [listLoading, setListLoading] = useState<boolean>(false);
  const [listError, setListError] = useState<string | null>(null);

  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<TrajectoryDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState<boolean>(false);
  const [activeStepIndex, setActiveStepIndex] = useState<number>(0);

  // Replay & Step-K Fork Controls
  const [replayMode, setReplayMode] = useState<TrajectoryReplayMode>("frozen_recorded");
  const [forkFromStep, setForkFromStep] = useState<number>(0);
  const [modelOverride, setModelOverride] = useState<string>("");
  const [systemPromptOverride, setSystemPromptOverride] = useState<string>("");
  const [toolReplayPolicy, setToolReplayPolicy] = useState<ToolReplayPolicy>("frozen_only");
  const [actionBusy, setActionBusy] = useState<"replay" | "fork" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [latestDiff, setLatestDiff] = useState<TrajectoryDiff | null>(null);
  const [latestChildSummary, setLatestChildSummary] = useState<TrajectorySummary | null>(null);
  const listReqSeqRef = useRef<number>(0);

  const loadList = useCallback(async (preferredId?: number) => {
    const seq = ++listReqSeqRef.current;
    setListLoading(true);
    setListError(null);
    try {
      const res = await trajectoriesApi.list({
        kind: kindFilter,
        model: modelFilter,
        include_eval: includeEval,
        limit: 50,
        offset: 0,
      });
      if (seq !== listReqSeqRef.current) return;
      const nextItems = res.items ?? [];
      setItems(nextItems);
      setTotal(res.total ?? nextItems.length);
      setSelectedId((cur) => {
        if (preferredId && nextItems.some((it) => it.id === preferredId)) return preferredId;
        if (cur && nextItems.some((it) => it.id === cur)) return cur;
        return nextItems[0]?.id ?? null;
      });
    } catch (err) {
      if (seq !== listReqSeqRef.current) return;
      setListError(err instanceof Error ? err.message : "加载轨迹列表失败");
    } finally {
      if (seq === listReqSeqRef.current) setListLoading(false);
    }
  }, [kindFilter, modelFilter, includeEval]);

  useEffect(() => {
    void loadList(initialTrajectoryId ?? undefined);
  }, [loadList, initialTrajectoryId]);

  useEffect(() => {
    if (initialTrajectoryId) {
      setSelectedId(initialTrajectoryId);
    }
  }, [initialTrajectoryId]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    let active = true;
    setDetailLoading(true);
    setActionError(null);
    void trajectoriesApi
      .getDetail(selectedId)
      .then((res) => {
        if (!active) return;
        setDetail(res);
        setActiveStepIndex(0);
        setForkFromStep(0);
        setLatestDiff(res.decision_diff ?? res.trajectory.decision_diff ?? null);
        setLatestChildSummary(res.decision_diff ? res.trajectory : null);
      })
      .catch((err) => {
        if (!active) return;
        setDetail(null);
        setActionError(err instanceof Error ? err.message : "加载轨迹详情失败");
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedId]);

  const modelOptions = useMemo(() => {
    const set = new Set<string>(availableModels);
    for (const item of items) {
      if (item.model) set.add(item.model);
    }
    return Array.from(set).sort();
  }, [availableModels, items]);

  const steps: TrajectoryStep[] = detail?.steps ?? [];
  const activeStep = steps.find((step) => step.step_index === activeStepIndex) ?? steps[0] ?? null;

  const activeDiff: TrajectoryDiff | null =
    latestDiff ?? detail?.decision_diff ?? detail?.trajectory.decision_diff ?? null;

  async function handleOfflineReplay() {
    if (!selectedId || actionBusy) return;
    setActionBusy("replay");
    setActionError(null);
    try {
      const trimmedModel = modelOverride.trim() || undefined;
      const trimmedPrompt = systemPromptOverride.trim() || undefined;
      const effectiveMode: TrajectoryReplayMode =
        trimmedModel || trimmedPrompt ? "frozen_tools" : replayMode;
      const res = await trajectoriesApi.replay(selectedId, {
        replay_mode: effectiveMode,
        freeze_tools: true,
        tool_replay_policy: toolReplayPolicy,
        model_override: trimmedModel,
        system_prompt_override: trimmedPrompt,
      });
      setLatestDiff(res.diff);
      setLatestChildSummary(res.trajectory);
      onToast(`离线回放完成：${res.trajectory.short_code}`);
      await loadList(res.trajectory.id);
      setSelectedId(res.trajectory.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "离线回放执行失败");
    } finally {
      setActionBusy(null);
    }
  }

  async function handleStepKFork() {
    if (!selectedId || actionBusy) return;
    setActionBusy("fork");
    setActionError(null);
    try {
      const trimmedModel = modelOverride.trim() || undefined;
      const trimmedPrompt = systemPromptOverride.trim() || undefined;
      const res = await trajectoriesApi.fork(selectedId, {
        fork_from_step: forkFromStep,
        freeze_tools: true,
        tool_replay_policy: toolReplayPolicy,
        model_override: trimmedModel,
        system_prompt_override: trimmedPrompt,
      });
      setLatestDiff(res.diff);
      setLatestChildSummary(res.fork);
      onToast(`Step-${forkFromStep} 分叉完成：${res.fork.short_code}`);
      await loadList(res.fork.id);
      setSelectedId(res.fork.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Step-K 分叉执行失败");
    } finally {
      setActionBusy(null);
    }
  }

  return (
    <div className="cp-dev-main-col" data-testid="dev-view-trajectory">
      <div className="cp-dev-filter-bar">
        <select
          className="cp-dev-select"
          aria-label="轨迹类型筛选"
          value={kindFilter}
          onChange={(e) => setKindFilter(e.target.value)}
        >
          <option value="all">全部轨迹类型</option>
          <option value="study_chat_react">伴学工具轨迹</option>
          <option value="replay">离线回放</option>
          <option value="fork">从指定步骤分叉</option>
        </select>

        <select
          className="cp-dev-select"
          aria-label="轨迹模型筛选"
          value={modelFilter}
          onChange={(e) => setModelFilter(e.target.value)}
        >
          <option value="all">全部模型</option>
          {modelOptions.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>

        <label className="cp-dev-check-item" style={{ padding: "4px 10px" }}>
          <input
            type="checkbox"
            checked={includeEval}
            onChange={(e) => setIncludeEval(e.target.checked)}
          />
          <span>包含评测轨迹</span>
        </label>

        <button
          type="button"
          className="cp-dev-btn is-sm"
          disabled={listLoading}
          onClick={() => void loadList()}
        >
          {listLoading ? "加载中…" : "刷新轨迹流"}
        </button>

        <span className="cp-dev-card-sub cp-dev-tabular" style={{ marginLeft: "auto" }}>
          共 {total} 条录制轨迹
        </span>
      </div>

      {listError && (
        <div className="cp-dev-status-pill is-err" role="alert">
          <span className="cp-dev-dot" />
          <span>{listError}</span>
        </div>
      )}

      <div className="cp-dev-traj-grid">
        {/* Left Column: Trajectory Stream */}
        <div className="cp-dev-stream-list" data-testid="trajectory-stream-list">
          {listLoading && items.length === 0 ? (
            <SkeletonRows rows={4} compact label="正在加载多步 ReAct 轨迹…" />
          ) : items.length === 0 ? (
            <div className="cp-dev-card">
              <p className="cp-dev-empty">当前筛选条件下暂无多步 ReAct 轨迹。</p>
            </div>
          ) : (
            items.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`cp-dev-stream-item${selectedId === item.id ? " is-selected" : ""}`}
                data-testid={`trajectory-row-${item.id}`}
                onClick={() => setSelectedId(item.id)}
              >
                <div className="cp-dev-stream-head">
                  <span className="cp-dev-stream-code">
                    {item.short_code}
                  </span>
                  <span className="cp-dev-tag-chip">
                    {sourceLabel(item.kind)}
                  </span>
                </div>
                <div className="cp-dev-stream-meta">
                  <span>{item.model || "模型未知"}</span>
                  <span className="cp-dev-tabular">
                    {item.total_steps} steps · {fmtNum(item.total_tokens)} tok
                  </span>
                </div>
                <div className="cp-dev-traj-lineage-row">
                  {item.parent_trajectory_id != null ? (
                    <span className="cp-dev-tag-chip cp-dev-tabular">
                      {item.fork_from_step != null
                        ? `从步骤 ${item.fork_from_step} 分叉`
                        : "回放记录"}
                    </span>
                  ) : (
                    <span className="cp-dev-tag-chip">原始记录</span>
                  )}
                  <span className="cp-dev-card-sub cp-dev-tabular">
                    {fmtShortTime(item.created_at)}
                  </span>
                </div>
              </button>
            ))
          )}
        </div>

        {/* Center + Right: Step 0..N ReAct Inspector & Replay/Fork Workbench */}
        <section className="cp-dev-card" data-testid="trajectory-inspector-panel">
          {detailLoading ? (
            <SkeletonArticle label="正在加载完整 ReAct 轨迹与步骤快照…" />
          ) : !detail ? (
            <p className="cp-dev-empty">选择一条轨迹查看步骤或发起回放。</p>
          ) : (
            <div className="cp-dev-main-col">
              {/* Trajectory Summary Header */}
              <div className="cp-dev-card-head">
                <div>
                  <h3>
                    {detail.trajectory.short_code} ·{" "}
                    <span className="cp-dev-tag-chip">
                      {sourceLabel(detail.trajectory.kind)}
                    </span>
                  </h3>
                  <span className="cp-dev-card-sub cp-dev-tabular">
                    {detail.trajectory.provider || "-"} / {detail.trajectory.model || "-"} · Prompt{" "}
                    {detail.trajectory.prompt_bundle_version || "-"} · sha256{" "}
                    {detail.trajectory.prompt_sha256?.slice(0, 12) || "-"} ·{" "}
                    {detail.trajectory.total_steps} steps · {fmtNum(detail.trajectory.total_tokens)} tokens · 结束原因{" "}
                    {stopReasonLabel(detail.trajectory.stop_reason)}
                  </span>
                </div>
                {detail.parent && (
                  <button
                    type="button"
                    className="cp-dev-btn is-sm"
                    onClick={() => setSelectedId(detail.parent!.id)}
                  >
                    跳转父轨迹 {detail.parent.short_code}
                  </button>
                )}
              </div>

              {/* Action Bar: Offline Deterministic Replay & Step-K Fork */}
              <div className="cp-dev-traj-workbench" data-testid="trajectory-replay-fork-panel">
                <div className="cp-dev-traj-action-head">
                  <div className="cp-dev-pill-row">
                    <button
                      type="button"
                      className="cp-dev-btn is-primary"
                      data-testid="trajectory-offline-replay-btn"
                      disabled={actionBusy !== null}
                      onClick={() => void handleOfflineReplay()}
                    >
                      {actionBusy === "replay"
                        ? "回放执行中…"
                        : "离线确定性回放 (Freeze Tools)"}
                    </button>
                    <select
                      className="cp-dev-select"
                      aria-label="回放模式"
                      value={replayMode}
                      onChange={(e) => setReplayMode(e.target.value as TrajectoryReplayMode)}
                    >
                      <option value="frozen_recorded">仅回看已有记录，不调用模型和工具</option>
                      <option value="frozen_tools">重新推理，复用已记录的工具结果</option>
                    </select>
                    <select
                      className="cp-dev-select"
                      aria-label="工具回放策略"
                      value={toolReplayPolicy}
                      onChange={(e) => setToolReplayPolicy(e.target.value as ToolReplayPolicy)}
                    >
                      <option value="frozen_only">仅使用已有结果</option>
                      <option value="frozen_or_readonly">缺少结果时允许只读工具</option>
                    </select>
                  </div>
                </div>

                <div className="cp-dev-traj-fork-form">
                  <div className="cp-dev-traj-fork-row">
                    <label className="cp-dev-traj-field">
                      <span>Step-K 分叉起始步</span>
                      <select
                        className="cp-dev-select"
                        aria-label="Step-K 分叉步"
                        data-testid="trajectory-fork-step-select"
                        value={forkFromStep}
                        onChange={(e) => setForkFromStep(Number(e.target.value))}
                      >
                        {(steps.length > 0 ? steps : [{ step_index: 0 }]).map((s) => (
                          <option key={s.step_index} value={s.step_index}>
                            Step {s.step_index}
                          </option>
                        ))}
                      </select>
                    </label>

                    <label className="cp-dev-traj-field" style={{ flex: "1 1 200px" }}>
                      <span>model_override（可选覆盖模型）</span>
                      <input
                        type="text"
                        className="cp-dev-input"
                        data-testid="trajectory-model-override"
                        placeholder="留空则沿用原模型 / Replay"
                        value={modelOverride}
                        onChange={(e) => setModelOverride(e.target.value)}
                      />
                    </label>

                    <button
                      type="button"
                      className="cp-dev-btn"
                      data-testid="trajectory-fork-submit-btn"
                      disabled={actionBusy !== null || steps.length === 0}
                      onClick={() => void handleStepKFork()}
                    >
                      {actionBusy === "fork"
                        ? "分叉运行中…"
                        : `Step-${forkFromStep} 分叉对比 (Fork)`}
                    </button>
                  </div>

                  <label className="cp-dev-traj-field">
                    <span>system_prompt_override（可选覆盖系统提示词）</span>
                    <textarea
                      rows={2}
                      className="cp-dev-traj-textarea"
                      data-testid="trajectory-prompt-override"
                      placeholder="留空则沿用父轨迹 Step K 的 system prompt…"
                      value={systemPromptOverride}
                      onChange={(e) => setSystemPromptOverride(e.target.value)}
                    />
                  </label>
                </div>

                {actionError && (
                  <div className="cp-dev-status-pill is-err" role="alert">
                    <span className="cp-dev-dot" />
                    <span>{actionError}</span>
                  </div>
                )}
              </div>

              {/* Decision Diff Aligned Comparison View */}
              {activeDiff && (
                <section
                  className="cp-dev-traj-diff-card"
                  data-testid="trajectory-decision-diff"
                >
                  <div className="cp-dev-card-head">
                    <div>
                      <h3>
                        Decision Diff 决策差异对比
                        {latestChildSummary ? ` · ${latestChildSummary.short_code}` : ""}
                      </h3>
                      <span className="cp-dev-card-sub cp-dev-tabular">
                        fork_from_step={activeDiff.fork_from_step} · first_diverged_step=
                        {activeDiff.first_diverged_step ?? "无分歧"} · stop:{" "}
                        {activeDiff.stop_reason_parent || "-"} →{" "}
                        {activeDiff.stop_reason_child || "-"}
                      </span>
                    </div>
                    <div className="cp-dev-pill-row">
                      <span className="cp-dev-tag-chip cp-dev-tabular">
                        工具序列匹配率 {fmtPctRatio(activeDiff.tool_sequence_match_rate)}
                      </span>
                      <span className="cp-dev-tag-chip cp-dev-tabular">
                        Token Δ {activeDiff.token_delta >= 0 ? `+${activeDiff.token_delta}` : activeDiff.token_delta}
                      </span>
                      <span
                        className={`cp-dev-status-pill ${activeDiff.final_answer_changed ? "is-warn" : "is-ok"}`}
                      >
                        {activeDiff.final_answer_changed ? "终答已变化" : "终答一致"}
                      </span>
                    </div>
                  </div>

                  <div className="cp-dev-traj-diff-rows">
                    {activeDiff.steps.map((sd) => (
                      <div
                        key={sd.step_index}
                        className={`cp-dev-traj-diff-row is-${sd.status}`}
                        data-testid={`diff-step-${sd.step_index}`}
                      >
                        <div className="cp-dev-stream-head">
                          <strong className="cp-dev-tabular">Step {sd.step_index}</strong>
                          <div className="cp-dev-pill-row">
                            {sd.tool_name_changed && (
                              <span className="cp-dev-tag-chip">tool_name_changed</span>
                            )}
                            {sd.tool_args_changed && (
                              <span className="cp-dev-tag-chip">tool_args_changed</span>
                            )}
                            {sd.content_changed && (
                              <span className="cp-dev-tag-chip">content_changed</span>
                            )}
                            <span className={`cp-dev-status-pill ${diffStatusBadgeClass(sd.status)}`}>
                              {diffStatusLabel(sd.status)}
                            </span>
                          </div>
                        </div>

                        <div className="cp-dev-traj-diff-cols">
                          <div className="cp-dev-traj-diff-pane">
                            <span className="cp-dev-card-sub">Parent (原轨迹)</span>
                            <div className="cp-dev-pill-row">
                              {sd.parent_tool_calls.length === 0 ? (
                                <span className="cp-dev-card-sub">无工具调用</span>
                              ) : (
                                sd.parent_tool_calls.map((tc, i) => (
                                  <code key={i} className="cp-dev-tag-chip">
                                    {tc.name}({tc.arguments.slice(0, 60)})
                                  </code>
                                ))
                              )}
                            </div>
                            {sd.parent_content_preview && (
                              <p className="cp-dev-traj-diff-preview">{sd.parent_content_preview}</p>
                            )}
                          </div>

                          <div className="cp-dev-traj-diff-pane">
                            <span className="cp-dev-card-sub">Child (回放 / 分叉)</span>
                            <div className="cp-dev-pill-row">
                              {sd.child_tool_calls.length === 0 ? (
                                <span className="cp-dev-card-sub">无工具调用</span>
                              ) : (
                                sd.child_tool_calls.map((tc, i) => (
                                  <code key={i} className="cp-dev-tag-chip">
                                    {tc.name}({tc.arguments.slice(0, 60)})
                                  </code>
                                ))
                              )}
                            </div>
                            {sd.child_content_preview && (
                              <p className="cp-dev-traj-diff-preview">{sd.child_content_preview}</p>
                            )}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* Step 0..N ReAct Step Selector & Inspector */}
              <div className="cp-dev-layer-tabs" role="tablist" aria-label="ReAct 步骤选择">
                {steps.map((step) => (
                  <button
                    key={step.step_index}
                    type="button"
                    role="tab"
                    aria-selected={activeStep?.step_index === step.step_index}
                    data-testid={`trajectory-step-tab-${step.step_index}`}
                    className={`cp-dev-layer-tab cp-dev-tabular${
                      activeStep?.step_index === step.step_index ? " is-active" : ""
                    }`}
                    onClick={() => setActiveStepIndex(step.step_index)}
                  >
                    Step {step.step_index} ({step.tool_calls.length} tools)
                  </button>
                ))}
              </div>

              {activeStep ? (
                <div className="cp-dev-main-col" data-testid="trajectory-step-detail">
                  <div className="cp-dev-health-strip">
                    <div className="cp-dev-health-pills">
                      <span className="cp-dev-tag-chip cp-dev-tabular">
                        Step {activeStep.step_index} · Round {activeStep.round_no}
                      </span>
                      <span className="cp-dev-tag-chip">
                        model: {activeStep.model || detail.trajectory.model || "-"}
                      </span>
                      <span className="cp-dev-tag-chip">
                        prompt: {activeStep.prompt_version || "-"} /{" "}
                        {activeStep.prompt_sha256?.slice(0, 10) || "-"}
                      </span>
                      <span className="cp-dev-tag-chip cp-dev-tabular">
                        finish: {activeStep.finish_reason || "-"}
                      </span>
                    </div>
                    <span className="cp-dev-card-sub cp-dev-tabular">
                      tokens: in {fmtNum(activeStep.usage?.prompt_tokens)} / out{" "}
                      {fmtNum(activeStep.usage?.completion_tokens)} / total{" "}
                      {fmtNum(activeStep.usage?.total_tokens)}
                    </span>
                  </div>

                  {/* Input Messages */}
                  <details className="cp-dev-validation-card" key={activeStep.step_index}>
                    <summary className="cp-dev-stream-head">
                      <strong>查看输入消息原文（{activeStep.messages.length} 条）</strong>
                      <span className="cp-dev-tag-chip">脱敏入参快照</span>
                    </summary>
                    <div className="cp-dev-traj-msg-list">
                      {activeStep.messages.map((msg, idx) => (
                        <div key={idx} className="cp-dev-traj-msg-item">
                          <span className="cp-dev-tag-chip cp-dev-tabular">
                            {String(msg.role || "unknown")}
                          </span>
                          <pre className="cp-dev-pre" style={{ margin: 0 }}>
                            {formatMessageContent(msg.content ?? msg)}
                          </pre>
                        </div>
                      ))}
                    </div>
                  </details>

                  {/* Tool Calls & Frozen Tool Observations */}
                  <div className="cp-dev-two-col">
                    <div className="cp-dev-validation-card">
                      <div className="cp-dev-stream-head">
                        <strong>Tool Calls ({activeStep.tool_calls.length})</strong>
                        <span className="cp-dev-tag-chip">模型决策</span>
                      </div>
                      {activeStep.tool_calls.length === 0 ? (
                        <p className="cp-dev-empty">本步未发起工具调用（终答合成步）。</p>
                      ) : (
                        activeStep.tool_calls.map((tc, i) => (
                          <div key={tc.id || i} className="cp-dev-traj-tool-box">
                            <div className="cp-dev-stream-head">
                              <code>{tc.name}</code>
                              <span className="cp-dev-card-sub cp-dev-tabular">{tc.id}</span>
                            </div>
                            <pre className="cp-dev-pre">{tc.arguments}</pre>
                          </div>
                        ))
                      )}
                    </div>

                    <div className="cp-dev-validation-card">
                      <div className="cp-dev-stream-head">
                        <strong>
                          Frozen Tool Observations ({activeStep.tool_observations.length})
                        </strong>
                        <span className="cp-dev-tag-chip">确定性回放冻结层</span>
                      </div>
                      {activeStep.tool_observations.length === 0 ? (
                        <p className="cp-dev-empty">本步无工具观察记录。</p>
                      ) : (
                        activeStep.tool_observations.map((obs, i) => (
                          <div key={obs.tool_call_id || i} className="cp-dev-traj-tool-box">
                            <div className="cp-dev-stream-head">
                              <code>{obs.tool_name || "-"}</code>
                              <span
                                className={`cp-dev-status-pill ${
                                  obs.status === "error" ? "is-err" : "is-ok"
                                }`}
                              >
                                {statusLabel(obs.status || "ok")}
                                {obs.elapsed_ms != null ? ` · ${Math.round(obs.elapsed_ms)}ms` : ""}
                              </span>
                            </div>
                            <pre className="cp-dev-pre">{obs.content || ""}</pre>
                          </div>
                        ))
                      )}
                    </div>
                  </div>

                  {/* Assistant Content */}
                  <div className="cp-dev-validation-card">
                    <div className="cp-dev-stream-head">
                      <strong>Assistant Content</strong>
                      <span className="cp-dev-tag-chip">本步输出</span>
                    </div>
                    <pre className="cp-dev-pre">
                      {activeStep.assistant_content || "(本步仅发出 tool_calls，无正文输出)"}
                    </pre>
                  </div>
                </div>
              ) : (
                <p className="cp-dev-empty">该轨迹暂无步骤数据。</p>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
