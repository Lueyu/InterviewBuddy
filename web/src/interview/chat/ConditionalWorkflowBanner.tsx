import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import type {
  MockConditionalState,
  SessionActiveMode,
  WorkflowRun,
} from "./model";

interface ConditionalWorkflowBannerProps {
  activeMode?: SessionActiveMode;
  workflowRun?: WorkflowRun;
  liveConditional?: MockConditionalState | null;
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
  state: MockConditionalState | undefined,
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
  liveConditional,
  disabled = false,
  isDeveloper = false,
  onExitMode,
}: ConditionalWorkflowBannerProps) {
  const locale = useLocale();
  const en = locale === "en";
  const copy = (zh: string, enText: string) => (en ? enText : zh);

  if (activeMode !== "mock" && activeMode !== "interview") return null;

  let pillLabel: string;
  let title: string;
  let reason: string;
  let badgeText: string;
  let exitLabel: string;
  const variantClass = "cp-cond-banner--mock";
  let devState: MockConditionalState | undefined;

  if (activeMode === "mock") {
    const cs: MockConditionalState | undefined =
      (liveConditional &&
      liveConditional.mode === "mock_adaptive" &&
      (workflowRun === undefined || liveConditional.step === workflowRun.current)
        ? liveConditional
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
  } else {
    pillLabel = copy("面试练习", "Interview Practice");
    title = copy("多轮面试官追问练习", "Multi-Turn Interview Practice");
    reason = copy(
      "当前处于模拟面试模式，可随时退出回到自由对话。",
      "Currently in interview mode; exit anytime to return to free coaching.",
    );
    badgeText = "MODE=INTERVIEW";
    exitLabel = copy("退出面试", "Exit interview");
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
                background: "var(--cp-bg-code)",
                color: "var(--cp-text-code)",
                border: "1px solid var(--cp-border-default)",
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
                  <span style={{ color: "var(--cp-text-muted)" }}>{k}=</span>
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
