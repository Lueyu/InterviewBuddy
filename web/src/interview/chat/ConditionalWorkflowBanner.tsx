import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import type {
  MockConditionalState,
  ProjectSubagentState,
  SessionActiveMode,
  WorkflowRun,
} from "./model";

interface ConditionalWorkflowBannerProps {
  activeMode?: SessionActiveMode;
  workflowRun?: WorkflowRun;
  projectState?: ProjectSubagentState;
  projectReplyFailed?: boolean;
  liveConditional?: (MockConditionalState | ProjectSubagentState) | null;
  disabled?: boolean;
  isDeveloper?: boolean;
  onExitMode?: () => void;
}

const LEGACY_INTERNAL_RE =
  /\s*[(（]\s*(?:条件分支|Branch|条件状态机就绪|Conditional Graph Active)[^)）]*[)）]|条件分支\s*[:：]\s*|Branch\s*[:：]\s*|确定性信号(?:识别到|检测到|校验通过)?/gi;

function cleanCoachCopy(raw: string | undefined, fallback: string): string {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return fallback;
  const scrubbed = trimmed.replace(LEGACY_INTERNAL_RE, "").replace(/^[\s·—:-]+|[\s·—:-]+$/g, "");
  return scrubbed || fallback;
}

function summarizeDevSignals(
  state: MockConditionalState | ProjectSubagentState | undefined,
): { source: string; transition: string; items: [string, string][] } | null {
  if (!state) return null;
  const dbg = state._debug;
  const sigs = (dbg?.signals ?? state.signals) as Record<string, unknown> | undefined;
  const source = String(
    dbg?.signal_source ?? state.signal_source ?? sigs?.signal_source ?? "deterministic",
  );
  const transition = String(dbg?.transition ?? state.transition ?? "");
  const items: [string, string][] = [];
  if (sigs && typeof sigs === "object") {
    const preferredKeys = [
      "core_mechanism_depth",
      "tradeoff_awareness",
      "is_clarifying_question",
      "is_stuck_or_asking_hint",
      "ready_for_early_advance",
      "confidence",
      "missing_angle_hint",
      "code_span_count",
      "scope_gap_count",
      "call_chain_requested",
    ];
    for (const k of preferredKeys) {
      if (k in sigs && sigs[k] !== "" && sigs[k] !== undefined && sigs[k] !== null) {
        items.push([k, String(sigs[k])]);
      }
    }
  }
  if (!transition && items.length === 0) return null;
  return { source, transition, items };
}

export function ConditionalWorkflowBanner({
  activeMode = "free",
  workflowRun,
  projectState,
  projectReplyFailed = false,
  liveConditional,
  disabled = false,
  isDeveloper = false,
  onExitMode,
}: ConditionalWorkflowBannerProps) {
  const locale = useLocale();
  const en = locale === "en";
  const copy = (zh: string, enText: string) => (en ? enText : zh);

  if (activeMode === "free") return null;

  let pillLabel: string;
  let title: string;
  let reason: string;
  let badgeText: string;
  let exitLabel: string;
  let variantClass = "cp-cond-banner--mock";
  let devState: MockConditionalState | ProjectSubagentState | undefined;

  if (activeMode === "mock") {
    const cs: MockConditionalState | undefined =
      (liveConditional &&
      liveConditional.mode === "mock_adaptive" &&
      (workflowRun === undefined ||
        (liveConditional as MockConditionalState).step === workflowRun.current)
        ? (liveConditional as MockConditionalState)
        : undefined) ??
      (workflowRun?.conditional_state?.step === workflowRun?.current
        ? workflowRun?.conditional_state
        : undefined);
    devState = cs;
    const rev = workflowRun?.revision ?? 1;
    const stageIdx = Math.min((workflowRun?.current ?? 0) + 1, workflowRun?.steps?.length ?? 6);
    const stageTotal = workflowRun?.steps?.length ?? 6;
    const stageName = workflowRun?.steps?.[workflowRun.current] ?? copy("模拟面试", "Mock Stage");

    const defaultTitle = copy(
      `第 ${stageIdx}/${stageTotal} 阶段 · ${stageName}`,
      `Stage ${stageIdx}/${stageTotal} · ${stageName}`,
    );
    const defaultReason = copy(
      "请直接作答；遇到不确定的前提可先提问澄清，面试官会根据你的回答继续追问或推进。",
      "Answer directly; ask clarifying questions anytime and your interviewer will adapt follow-ups or advance.",
    );

    pillLabel = copy("模拟面试", "Mock Interview");
    title = cs
      ? cleanCoachCopy(en ? cs.coach_title_en ?? cs.title_en : cs.coach_title_zh ?? cs.title_zh, defaultTitle)
      : defaultTitle;
    reason = cs
      ? cleanCoachCopy(en ? cs.coach_reason_en ?? cs.reason_en : cs.coach_reason_zh ?? cs.reason_zh, defaultReason)
      : defaultReason;
    badgeText = `${cs?._debug?.badge_code ?? cs?.badge_code ?? `STAGE_${stageIdx} -> INIT`} (rev=${rev})`;
    exitLabel = copy("退出面试", "Exit interview");
  } else if (activeMode === "interview") {
    pillLabel = copy("面试练习", "Interview Practice");
    title = copy("多轮面试官追问练习", "Multi-Turn Interview Practice");
    reason = copy(
      "本轮对话将持续保持在面试场景中，随时可点击右侧按钮回到自由对话。",
      "Stay immersed in the interview flow; click exit anytime to return to free coaching.",
    );
    badgeText = "MODE=INTERVIEW";
    exitLabel = copy("退出面试", "Exit interview");
  } else {
    variantClass = "cp-cond-banner--project";
    const ps =
      (liveConditional && liveConditional.mode === "project_subagent"
        ? (liveConditional as ProjectSubagentState)
        : undefined) ?? projectState;
    devState = ps;
    const rev = ps?.revision ?? 1;
    const spans = ps?.signals?.code_span_count ?? ps?._debug?.signals?.code_span_count;
    const hasCode = typeof spans === "number" && Number.isSafeInteger(spans) && spans > 0;
    pillLabel = copy("项目深挖", "Project Deep-Dive");
    // A stored workflow step describes intent. It cannot certify an active tool call or verified code.
    if (projectReplyFailed) {
      title = copy("本轮回复未完成", "Reply incomplete");
      reason = copy("请查看下方提示后重试。", "Check the message below before retrying.");
    } else if (hasCode) {
      title = copy(`记录中含 ${spans} 条代码引用`, `Recorded code references: ${spans}`);
      reason = copy("可以对照引用讨论实现，个人贡献还需单独说明。", "Use the references to discuss the implementation and describe your own contribution separately.");
    } else if (ps?.transition === "LOCATE_ENTRY_SYMBOLS" || ps?.signals?.project_bound === true) {
      title = copy("源码证据待补充", "Code evidence needed");
      reason = copy("当前没有可引用的源码片段，无法核实实现。", "No source excerpts are available to check the implementation.");
    } else {
      title = copy("梳理项目经历", "Discuss your project");
      reason = copy("可以从你的职责、关键取舍和验证结果说起。", "Start with your role, key trade-offs and how you verified the outcome.");
    }
    badgeText = `${ps?._debug?.badge_code ?? ps?.badge_code ?? "INIT -> LOCATE"} (rev=${rev})`;
    exitLabel = copy("退出项目深挖", "Exit project");
  }

  const devSummary = isDeveloper ? summarizeDevSignals(devState) : null;

  return (
    <section
      className={`cp-cond-banner ${variantClass}`}
      aria-label={copy("当前练习状态", "Active practice mode")}
      data-testid="conditional-workflow-banner"
      data-active-mode={activeMode}
      data-audience={isDeveloper ? "developer" : "standard"}
    >
      <span className="cp-cond-banner__pill">
        <Icon name="target" size={13} />
        <span>{pillLabel}</span>
      </span>

      <div className="cp-cond-banner__main">
        <strong className="cp-cond-banner__title">{title}</strong>
        <span className="cp-cond-banner__reason">{reason}</span>
        {isDeveloper && (
          <details
            data-testid="dev-lens-signals"
            style={{
              marginTop: "6px",
              fontSize: "11.5px",
              color: "var(--cp-text-secondary)",
            }}
          >
            <summary
              style={{
                cursor: "pointer",
                userSelect: "none",
                fontFamily: "var(--cp-font-mono, monospace)",
              }}
            >
              {copy("查看开发者诊断", "Developer diagnostics")}
            </summary>
            <div
              style={{
                marginTop: "6px",
                padding: "8px 10px",
                borderRadius: "6px",
                background: "#0f172a",
                color: "#e2e8f0",
                border: "1px solid #334155",
                fontFamily: "var(--cp-font-mono, monospace)",
                display: "flex",
                flexWrap: "wrap",
                gap: "6px 12px",
              }}
            >
              <code className="cp-cond-banner__code cp-tabular" data-testid="dev-lens-badge">
                {badgeText}
              </code>
              {devSummary && <span>{devSummary.source} {devSummary.transition}</span>}
              {devSummary?.items.map(([k, v]) => (
                <span key={k}>
                  <span style={{ color: "#94a3b8" }}>{k}=</span>
                  <span>{v}</span>
                </span>
              ))}
            </div>
          </details>
        )}
      </div>

      <div className="cp-cond-banner__meta">
        {onExitMode && (
          <button
            type="button"
            className="cp-cond-banner__exit"
            disabled={disabled}
            onClick={onExitMode}
          >
            {exitLabel}
          </button>
        )}
      </div>
    </section>
  );
}
