import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  trajectoriesApi,
  type ToolReplayPolicy,
  type TrajectoryDetailResponse,
  type TrajectoryDiff,
  type TrajectoryReplayMode,
  type TrajectoryStep,
  type TrajectorySummary,
} from "../../api/trajectories";
import { SkeletonArticle, SkeletonRows } from "../kit/MotionFeedback";
import { errorCodeLabel, sourceLabel, stopReasonLabel } from "./consoleLabels";
import { readLocalByokVault } from "../settings/localByokVault";
import { TrajectoryDecisionDiffCard, TrajectoryStepInspector } from "./TrajectoryDecisionDiffCard";

interface TrajectoryReplayTabProps {
  availableModels: string[];
  onToast: (msg: string) => void;
  initialTrajectoryId?: number | null;
  traceId?: number | null;
  traceShortCode?: string | null;
}

const PAGE_SIZE = 50;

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

function formatActionError(err: unknown, fallback: string): string {
  const raw = err instanceof Error ? err.message : "";
  if (!raw) return fallback;
  const code = raw.trim().toUpperCase();
  if (/^[A-Z0-9_]{4,64}$/.test(code)) {
    const mapped = errorCodeLabel(code);
    if (mapped !== "其他异常") return `${mapped} (${raw})`;
  }
  return raw;
}

export function TrajectoryReplayTab({
  availableModels,
  onToast,
  initialTrajectoryId,
  traceId = null,
  traceShortCode = null,
}: TrajectoryReplayTabProps) {
  const [scopeMode, setScopeMode] = useState<"trace" | "all">(() => (traceId != null ? "trace" : "all"));
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [modelFilter, setModelFilter] = useState<string>("all");
  const [searchQ, setSearchQ] = useState<string>("");
  const [includeEval, setIncludeEval] = useState<boolean>(false);

  const [items, setItems] = useState<TrajectorySummary[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [offset, setOffset] = useState<number>(0);
  const [listLoading, setListLoading] = useState<boolean>(false);
  const [listError, setListError] = useState<string | null>(null);

  const [selectedId, setSelectedId] = useState<number | null>(initialTrajectoryId ?? null);
  const [detail, setDetail] = useState<TrajectoryDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState<boolean>(false);
  const [detailError, setDetailError] = useState<string | null>(null);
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

  useEffect(() => {
    setScopeMode(traceId != null ? "trace" : "all");
    setOffset(0);
    if (traceId != null) {
      setSelectedId(initialTrajectoryId ?? null);
    } else if (initialTrajectoryId != null) {
      setSelectedId(initialTrajectoryId);
    }
  }, [traceId, initialTrajectoryId]);

  const effectiveTraceId = scopeMode === "trace" && traceId != null ? traceId : undefined;

  const loadList = useCallback(
    async (preferredId?: number, nextOffset = 0, append = false) => {
      const seq = ++listReqSeqRef.current;
      setListLoading(true);
      setListError(null);
      try {
        const res = await trajectoriesApi.list({
          kind: kindFilter,
          model: modelFilter,
          trace_id: effectiveTraceId,
          q: effectiveTraceId ? undefined : searchQ.trim() || undefined,
          include_eval: includeEval,
          limit: PAGE_SIZE,
          offset: nextOffset,
        });
        if (seq !== listReqSeqRef.current) return;
        const fetched = res.items ?? [];
        setTotal(res.total ?? fetched.length);
        setOffset(nextOffset);
        setItems((prev) => {
          const merged = append ? [...prev, ...fetched.filter((f) => !prev.some((p) => p.id === f.id))] : fetched;
          setSelectedId((cur) => {
            if (preferredId != null) return preferredId;
            if (cur != null && merged.some((it) => it.id === cur)) return cur;
            // Preserve explicit initialTrajectoryId even when older than page 1 in global scope
            if (cur != null && initialTrajectoryId != null && cur === initialTrajectoryId && !effectiveTraceId) {
              return cur;
            }
            return merged[0]?.id ?? null;
          });
          return merged;
        });
      } catch (err) {
        if (seq !== listReqSeqRef.current) return;
        setListError(err instanceof Error ? err.message : "加载轨迹列表失败");
      } finally {
        if (seq === listReqSeqRef.current) setListLoading(false);
      }
    },
    [kindFilter, modelFilter, effectiveTraceId, searchQ, includeEval, initialTrajectoryId],
  );

  useEffect(() => {
    const timer = setTimeout(() => {
      void loadList(initialTrajectoryId ?? undefined, 0, false);
    }, searchQ.trim() ? 220 : 0);
    return () => clearTimeout(timer);
  }, [loadList, initialTrajectoryId, searchQ]);

  useEffect(() => {
    // Clear previous overrides when switching trajectories so paid overrides never leak silently
    setModelOverride("");
    setSystemPromptOverride("");
    setActionError(null);
    if (!selectedId) {
      setDetail(null);
      setDetailError(null);
      return;
    }
    let active = true;
    setDetailLoading(true);
    setDetailError(null);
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
        setDetailError(formatActionError(err, "加载轨迹详情失败"));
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
    if (detail?.trajectory.model) set.add(detail.trajectory.model);
    return Array.from(set).sort();
  }, [availableModels, items, detail]);

  const overrideModelOptions = useMemo(() => {
    const set = new Set<string>(modelOptions);
    try {
      const vault = readLocalByokVault();
      for (const m of [vault.llm, vault.fast_llm, ...(vault.extra_models ?? [])]) {
        if (m && m.verified !== false && m.model_id) set.add(m.model_id);
      }
    } catch {
      /* ignore vault read in non-browser tests */
    }
    return Array.from(set).sort();
  }, [modelOptions]);
  const steps: TrajectoryStep[] = detail?.steps ?? [];
  const activeStep = steps.find((step) => step.step_index === activeStepIndex) ?? steps[0] ?? null;
  const activeDiff: TrajectoryDiff | null =
    latestDiff ?? detail?.decision_diff ?? detail?.trajectory.decision_diff ?? null;

  const hasOverrides = Boolean(modelOverride.trim() || systemPromptOverride.trim());
  const effectiveReplayMode: TrajectoryReplayMode = hasOverrides ? "frozen_tools" : replayMode;

  function handleLoadStepKSystemPrompt() {
    const anchor = steps.find((s) => s.step_index === forkFromStep) ?? steps[0];
    if (!anchor) return;
    const sysMsg = anchor.messages.find((m) => String(m.role || "").toLowerCase() === "system");
    if (!sysMsg) {
      onToast(`Step ${anchor.step_index} 中未找到 system 提示词`);
      return;
    }
    const text = typeof sysMsg.content === "string" ? sysMsg.content : JSON.stringify(sysMsg.content ?? "", null, 2);
    setSystemPromptOverride(text);
    onToast(`已载入 Step ${anchor.step_index} 原系统提示词`);
  }

  async function handleOfflineReplay() {
    if (!selectedId || actionBusy) return;
    setActionBusy("replay");
    setActionError(null);
    try {
      const trimmedModel = modelOverride.trim() || undefined;
      const trimmedPrompt = systemPromptOverride.trim() || undefined;
      const res = await trajectoriesApi.replay(selectedId, {
        replay_mode: effectiveReplayMode,
        freeze_tools: true,
        tool_replay_policy: toolReplayPolicy,
        model_override: trimmedModel,
        system_prompt_override: trimmedPrompt,
      });
      setLatestDiff(res.diff);
      setLatestChildSummary(res.trajectory);
      onToast(`离线回放完成：${res.trajectory.short_code}`);
      await loadList(res.trajectory.id, 0, false);
      setSelectedId(res.trajectory.id);
    } catch (err) {
      setActionError(formatActionError(err, "离线回放执行失败"));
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
      await loadList(res.fork.id, 0, false);
      setSelectedId(res.fork.id);
    } catch (err) {
      setActionError(formatActionError(err, "Step-K 分叉执行失败"));
    } finally {
      setActionBusy(null);
    }
  }

  const scopedEmpty = effectiveTraceId != null && !listLoading && !listError && items.length === 0;
  const canLoadMore = items.length < total;

  return (
    <div className="cp-dev-main-col" data-testid="dev-view-trajectory">
      <div className="cp-dev-filter-bar">
        {traceId != null && (
          <div className="cp-dev-seg-group" role="group" aria-label="轨迹作用域">
            <button
              type="button"
              className={`cp-dev-seg-btn ${scopeMode === "trace" ? "is-active" : ""}`}
              data-testid="trajectory-scope-trace"
              onClick={() => setScopeMode("trace")}
            >
              当前 Trace{traceShortCode ? ` (${traceShortCode})` : ""}
            </button>
            <button
              type="button"
              className={`cp-dev-seg-btn ${scopeMode === "all" ? "is-active" : ""}`}
              data-testid="trajectory-scope-all"
              onClick={() => setScopeMode("all")}
            >
              全部轨迹
            </button>
          </div>
        )}

        {scopeMode === "all" && (
          <input
            type="search"
            className="cp-dev-input"
            style={{ maxWidth: 190 }}
            aria-label="搜索轨迹编号或 Trace 编号"
            data-testid="trajectory-search-input"
            placeholder="搜 TRJ- / TR- / 模型…"
            value={searchQ}
            onChange={(e) => setSearchQ(e.target.value)}
          />
        )}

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
          <input type="checkbox" checked={includeEval} onChange={(e) => setIncludeEval(e.target.checked)} />
          <span>包含评测轨迹</span>
        </label>

        <button
          type="button"
          className="cp-dev-btn is-sm"
          disabled={listLoading}
          onClick={() => void loadList(selectedId ?? undefined, 0, false)}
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

      {scopedEmpty ? (
        <div className="cp-dev-card" data-testid="trajectory-unlinked-empty">
          <p className="cp-dev-empty">
            当前 Trace {traceShortCode || `#${traceId}`} 没有关联的多步 ReAct 录制轨迹（例如非伴学对话、单轮无工具调用，或含临时源码授权的隐私回合）。
          </p>
          <button
            type="button"
            className="cp-dev-btn is-sm"
            data-testid="trajectory-switch-all-btn"
            onClick={() => setScopeMode("all")}
          >
            浏览全部录制轨迹
          </button>
        </div>
      ) : (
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
              <>
                {items.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={`cp-dev-stream-item${selectedId === item.id ? " is-selected" : ""}`}
                    data-testid={`trajectory-row-${item.id}`}
                    onClick={() => setSelectedId(item.id)}
                  >
                    <div className="cp-dev-stream-head">
                      <span className="cp-dev-stream-code">{item.short_code}</span>
                      <span className="cp-dev-tag-chip">{sourceLabel(item.kind)}</span>
                    </div>
                    <div className="cp-dev-stream-meta">
                      <span>{item.model || "模型未知"}</span>
                      <span className="cp-dev-tabular">
                        {item.total_steps} steps · {fmtNum(item.total_tokens)} tok
                      </span>
                    </div>
                    <div className="cp-dev-traj-lineage-row">
                      <div className="cp-dev-pill-row">
                        {item.parent_trajectory_id != null ? (
                          <span className="cp-dev-tag-chip cp-dev-tabular">
                            {item.fork_from_step != null ? `从步骤 ${item.fork_from_step} 分叉` : "回放记录"}
                          </span>
                        ) : (
                          <span className="cp-dev-tag-chip">原始记录</span>
                        )}
                        {item.trace_short_code && (
                          <span className="cp-dev-tag-chip cp-dev-tabular">{item.trace_short_code}</span>
                        )}
                      </div>
                      <span className="cp-dev-card-sub cp-dev-tabular">{fmtShortTime(item.created_at)}</span>
                    </div>
                  </button>
                ))}
                {canLoadMore && (
                  <button
                    type="button"
                    className="cp-dev-btn is-sm"
                    disabled={listLoading}
                    data-testid="trajectory-load-more"
                    onClick={() => void loadList(selectedId ?? undefined, offset + PAGE_SIZE, true)}
                  >
                    {listLoading ? "加载中…" : `加载更多（已显示 ${items.length} / ${total}）`}
                  </button>
                )}
              </>
            )}
          </div>

          {/* Center + Right: Step 0..N ReAct Inspector & Replay/Fork Workbench */}
          <section className="cp-dev-card" data-testid="trajectory-inspector-panel">
            {detailLoading ? (
              <SkeletonArticle label="正在加载完整 ReAct 轨迹与步骤快照…" />
            ) : detailError ? (
              <div className="cp-dev-alert-box is-err" role="alert" data-testid="trajectory-detail-error">
                <div className="cp-dev-alert-title">加载轨迹详情失败</div>
                <p className="cp-dev-alert-copy">{detailError}</p>
              </div>
            ) : !detail ? (
              <p className="cp-dev-empty">选择一条轨迹查看步骤或发起回放。</p>
            ) : (
              <div className="cp-dev-main-col">
                <div className="cp-dev-card-head">
                  <div>
                    <h3>
                      {detail.trajectory.short_code} ·{" "}
                      <span className="cp-dev-tag-chip">{sourceLabel(detail.trajectory.kind)}</span>
                      {detail.trajectory.trace_short_code && (
                        <>
                          {" "}
                          <span className="cp-dev-tag-chip cp-dev-tabular">{detail.trajectory.trace_short_code}</span>
                        </>
                      )}
                    </h3>
                    <span className="cp-dev-card-sub cp-dev-tabular">
                      {detail.trajectory.provider || "-"} / {detail.trajectory.model || "-"} · Prompt{" "}
                      {detail.trajectory.prompt_bundle_version || "-"} · sha256{" "}
                      {detail.trajectory.prompt_sha256?.slice(0, 12) || "-"} · {detail.trajectory.total_steps} steps ·{" "}
                      {fmtNum(detail.trajectory.total_tokens)} tokens · 结束原因{" "}
                      {stopReasonLabel(detail.trajectory.stop_reason)}
                    </span>
                  </div>
                  {detail.parent && (
                    <button type="button" className="cp-dev-btn is-sm" onClick={() => setSelectedId(detail.parent!.id)}>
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
                          : effectiveReplayMode === "frozen_tools"
                            ? "从 Step 0 实时重跑 (Freeze Tools)"
                            : "离线确定性回放 (Freeze Tools)"}
                      </button>
                      <select
                        className="cp-dev-select"
                        aria-label="回放模式"
                        value={effectiveReplayMode}
                        disabled={hasOverrides}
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
                    {hasOverrides && (
                      <span className="cp-dev-tag-chip" data-testid="trajectory-live-override-badge">
                        已填写覆盖参数：执行将触发实时模型调用
                      </span>
                    )}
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
                        <span>覆盖模型（可选）</span>
                        <input
                          type="text"
                          list="cp-dev-replay-model-list"
                          className="cp-dev-input"
                          data-testid="trajectory-model-override"
                          placeholder="留空则使用当前默认模型（仅离线回放不调模型）"
                          value={modelOverride}
                          onChange={(e) => setModelOverride(e.target.value)}
                        />
                        <datalist id="cp-dev-replay-model-list">
                          {overrideModelOptions.map((m) => (
                            <option key={m} value={m} />
                          ))}
                        </datalist>
                      </label>

                      <button
                        type="button"
                        className="cp-dev-btn"
                        data-testid="trajectory-fork-submit-btn"
                        disabled={actionBusy !== null || steps.length === 0}
                        onClick={() => void handleStepKFork()}
                      >
                        {actionBusy === "fork" ? "分叉运行中…" : `Step-${forkFromStep} 分叉对比 (Fork)`}
                      </button>
                    </div>

                    <div className="cp-dev-traj-field">
                      <div className="cp-dev-stream-head">
                        <span>覆盖系统提示词（可选）</span>
                        <button
                          type="button"
                          className="cp-dev-link-btn"
                          data-testid="trajectory-load-step-prompt-btn"
                          disabled={steps.length === 0}
                          onClick={handleLoadStepKSystemPrompt}
                        >
                          载入 Step {forkFromStep} 原系统提示词
                        </button>
                      </div>
                      <textarea
                        rows={2}
                        className="cp-dev-traj-textarea"
                        data-testid="trajectory-prompt-override"
                        placeholder="留空则沿用父轨迹 Step K 的 system prompt…"
                        value={systemPromptOverride}
                        onChange={(e) => setSystemPromptOverride(e.target.value)}
                      />
                    </div>
                  </div>

                  {actionError && (
                    <div className="cp-dev-status-pill is-err" role="alert">
                      <span className="cp-dev-dot" />
                      <span>{actionError}</span>
                    </div>
                  )}
                </div>

                {activeDiff && (
                  <TrajectoryDecisionDiffCard activeDiff={activeDiff} latestChildSummary={latestChildSummary} />
                )}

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
                  <TrajectoryStepInspector activeStep={activeStep} fallbackModel={detail.trajectory.model} />
                ) : (
                  <p className="cp-dev-empty">该轨迹暂无步骤数据。</p>
                )}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
