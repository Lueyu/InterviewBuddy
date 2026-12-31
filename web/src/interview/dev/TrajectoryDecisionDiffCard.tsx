import type {
  TrajectoryDiff,
  TrajectoryDiffStepStatus,
  TrajectoryStep,
  TrajectorySummary,
} from "../../api/trajectories";
import { statusLabel, stopReasonLabel } from "./consoleLabels";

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
      return "沿用父步";
    case "identical":
      return "完全一致";
    case "diverged":
      return "发生分叉";
    case "added":
      return "新增步骤";
    case "removed":
      return "已移除";
    default:
      return "状态变更";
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

function observationTone(status: string | null | undefined): string {
  const norm = String(status ?? "ok").trim().toLowerCase();
  if (norm === "error" || norm === "failed") return "is-err";
  if (norm === "skipped" || norm === "duplicate_skipped" || norm === "cancelled") return "is-warn";
  return "is-ok";
}

export function TrajectoryDecisionDiffCard({
  activeDiff,
  latestChildSummary,
}: {
  activeDiff: TrajectoryDiff;
  latestChildSummary: TrajectorySummary | null;
}) {
  return (
    <section className="cp-dev-traj-diff-card" data-testid="trajectory-decision-diff">
      <div className="cp-dev-card-head">
        <div>
          <h3>
            Decision Diff 决策差异对比
            {latestChildSummary ? ` · ${latestChildSummary.short_code}` : ""}
          </h3>
          <span className="cp-dev-card-sub cp-dev-tabular">
            分叉起始步 Step {activeDiff.fork_from_step} · 首个分歧步{" "}
            {activeDiff.first_diverged_step != null ? `Step ${activeDiff.first_diverged_step}` : "无分歧"} · 终止原因{" "}
            {stopReasonLabel(activeDiff.stop_reason_parent)} → {stopReasonLabel(activeDiff.stop_reason_child)}
          </span>
        </div>
        <div className="cp-dev-pill-row">
          <span className="cp-dev-tag-chip cp-dev-tabular">
            工具序列匹配率 {fmtPctRatio(activeDiff.tool_sequence_match_rate)}
          </span>
          <span className="cp-dev-tag-chip cp-dev-tabular">
            Token Δ {activeDiff.token_delta >= 0 ? `+${activeDiff.token_delta}` : activeDiff.token_delta}
          </span>
          <span className={`cp-dev-status-pill ${activeDiff.final_answer_changed ? "is-warn" : "is-ok"}`}>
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
                {sd.tool_name_changed && <span className="cp-dev-tag-chip">工具名变更</span>}
                {sd.tool_args_changed && <span className="cp-dev-tag-chip">参数变更</span>}
                {sd.content_changed && <span className="cp-dev-tag-chip">回复内容变更</span>}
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
                {sd.parent_content_preview && <p className="cp-dev-traj-diff-preview">{sd.parent_content_preview}</p>}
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
                {sd.child_content_preview && <p className="cp-dev-traj-diff-preview">{sd.child_content_preview}</p>}
              </div>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

export function TrajectoryStepInspector({
  activeStep,
  fallbackModel,
}: {
  activeStep: TrajectoryStep;
  fallbackModel: string | null | undefined;
}) {
  return (
    <div className="cp-dev-main-col" data-testid="trajectory-step-detail">
      <div className="cp-dev-health-strip">
        <div className="cp-dev-health-pills">
          <span className="cp-dev-tag-chip cp-dev-tabular">
            Step {activeStep.step_index} · Round {activeStep.round_no}
          </span>
          <span className="cp-dev-tag-chip">model: {activeStep.model || fallbackModel || "-"}</span>
          <span className="cp-dev-tag-chip">
            prompt: {activeStep.prompt_version || "-"} / {activeStep.prompt_sha256?.slice(0, 10) || "-"}
          </span>
          <span className="cp-dev-tag-chip cp-dev-tabular">
            结束：{activeStep.finish_reason ? statusLabel(activeStep.finish_reason) : "-"}
          </span>
        </div>
        <span className="cp-dev-card-sub cp-dev-tabular">
          tokens: in {fmtNum(activeStep.usage?.prompt_tokens)} / out {fmtNum(activeStep.usage?.completion_tokens)} /
          total {fmtNum(activeStep.usage?.total_tokens)}
        </span>
      </div>

      <details className="cp-dev-validation-card" key={activeStep.step_index}>
        <summary className="cp-dev-stream-head">
          <strong>查看输入消息原文（{activeStep.messages.length} 条）</strong>
          <span className="cp-dev-tag-chip">脱敏入参快照</span>
        </summary>
        <div className="cp-dev-traj-msg-list">
          {activeStep.messages.map((msg, idx) => (
            <div key={idx} className="cp-dev-traj-msg-item">
              <span className="cp-dev-tag-chip cp-dev-tabular">{String(msg.role || "unknown")}</span>
              <pre className="cp-dev-pre" style={{ margin: 0 }}>
                {formatMessageContent(msg.content ?? msg)}
              </pre>
            </div>
          ))}
        </div>
      </details>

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
            <strong>Frozen Tool Observations ({activeStep.tool_observations.length})</strong>
            <span className="cp-dev-tag-chip">确定性回放冻结层</span>
          </div>
          {activeStep.tool_observations.length === 0 ? (
            <p className="cp-dev-empty">本步无工具观察记录。</p>
          ) : (
            activeStep.tool_observations.map((obs, i) => (
              <div key={obs.tool_call_id || i} className="cp-dev-traj-tool-box">
                <div className="cp-dev-stream-head">
                  <code>{obs.tool_name || "-"}</code>
                  <span className={`cp-dev-status-pill ${observationTone(obs.status)}`}>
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

      <div className="cp-dev-validation-card">
        <div className="cp-dev-stream-head">
          <strong>Assistant Content</strong>
          <span className="cp-dev-tag-chip">本步输出</span>
        </div>
        <pre className="cp-dev-pre">{activeStep.assistant_content || "(本步仅发出 tool_calls，无正文输出)"}</pre>
      </div>
    </div>
  );
}
