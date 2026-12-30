import { useId, useMemo, useState } from "react";
import { getWorkspace } from "../../../api/client";
import { Icon } from "../../kit/Icon";
import { VernierSlider } from "../../kit/PrecisionControls";
import { HardwareToggle, LiquidSegmented, TactileButton } from "../../kit/TactileControls";
import { triggerTactile } from "../../kit/tactileFeedback";
import { InlineCodeText } from "../InlineCodeText";
import type { DemoBlock, InteractiveLabBlock, StepStepperBlock } from "../teachingTypes";
import type { CopyFn } from "./DiagramAndCardRenderers";

/* -------------------------------------------------------------------------- */
/* 4. Interactive Step-by-Step Walkthrough                                    */
/* -------------------------------------------------------------------------- */

export function StepStepperView({ block, copy }: { block: StepStepperBlock; copy: CopyFn }) {
  const steps = Array.isArray(block.steps) ? block.steps : [];
  const [stepIdx, setStepIdx] = useState(0);
  const clamped = Math.min(Math.max(0, stepIdx), Math.max(0, steps.length - 1));
  const step = steps[clamped];

  if (steps.length === 0) return null;

  const move = (next: number) => {
    const target = Math.min(steps.length - 1, Math.max(0, next));
    if (target !== clamped) {
      triggerTactile("detent");
      setStepIdx(target);
    }
  };

  const nextStepLabel = clamped < steps.length - 1 ? String(steps[clamped + 1]?.label ?? "") : "";
  const compactNextLabel =
    nextStepLabel.length > 12 ? `${nextStepLabel.slice(0, 11)}…` : nextStepLabel;

  return (
    <div
      className="cp-tb-stepper"
      tabIndex={0}
      onKeyDown={(ev) => {
        if (ev.key === "ArrowLeft") {
          ev.preventDefault();
          move(clamped - 1);
        } else if (ev.key === "ArrowRight") {
          ev.preventDefault();
          move(clamped + 1);
        }
      }}
    >
      <div className="cp-tb-step-pills" role="tablist" aria-label={block.title}>
        {steps.map((item, idx) => (
          <button
            key={`${item.label}-${idx}`}
            type="button"
            role="tab"
            aria-selected={idx === clamped}
            className={`cp-tb-step-pill${idx === clamped ? " is-active" : ""}${idx < clamped ? " is-done" : ""}`}
            onClick={() => move(idx)}
          >
            <span className="cp-tabular">{idx + 1}.</span> {item.label}
          </button>
        ))}
      </div>

      {step ? (
        <div className="cp-tb-step-panel" role="tabpanel" aria-live="polite">
          <div className="cp-tb-step-head">
            <strong>{step.label}</strong>
            {step.state_badge ? (
              <span className="cp-tb-badge cp-tb-badge-accent cp-tabular">{step.state_badge}</span>
            ) : null}
          </div>
          {step.payload ? <pre className="cp-tb-step-payload">{step.payload}</pre> : null}
          {step.metrics && step.metrics.length > 0 ? (
            <div className="cp-tb-metric-pills">
              {step.metrics.map((m, mIdx) => (
                <div key={`${m.label}-${mIdx}`} className="cp-tb-metric-pill">
                  <span>{m.label}</span>
                  <strong className={`cp-tabular cp-tb-val-${m.tone ?? "neutral"}`}>
                    {m.value}
                  </strong>
                </div>
              ))}
            </div>
          ) : null}
          <p className="cp-tb-step-note">
            <InlineCodeText text={step.note} />
          </p>
        </div>
      ) : null}

      <div className="cp-tb-step-footer">
        <TactileButton
          size="sm"
          variant="secondary"
          disabled={clamped <= 0}
          leadingIcon={<Icon name="arrow-left" size={14} />}
          onClick={() => move(clamped - 1)}
        >
          {copy("上一步", "Previous")}
        </TactileButton>
        <span className="cp-tb-step-count cp-tabular">
          {copy(
            `Step ${clamped + 1} / ${steps.length} · 键盘 ←/→`,
            `Step ${clamped + 1} / ${steps.length} · Keys ←/→`,
          )}
        </span>
        <TactileButton
          size="sm"
          variant="primary"
          disabled={clamped >= steps.length - 1}
          title={nextStepLabel ? copy(`下一步：${nextStepLabel}`, `Next: ${nextStepLabel}`) : undefined}
          onClick={() => move(clamped + 1)}
        >
          <span className="cp-tb-step-next-label">
            {clamped < steps.length - 1
              ? copy(`下一步：${compactNextLabel}`, `Next: ${compactNextLabel}`)
              : copy("推演完毕", "Complete")}
          </span>
          <Icon name="arrow-right" size={14} />
        </TactileButton>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 5. Interactive Lab (Legacy 4 Presets + Generic Declarative Tactile Lab)    */
/* -------------------------------------------------------------------------- */

export function LegacyPresetLab({ block, copy }: { block: DemoBlock; copy: CopyFn }) {
  const storageKey = block.version_message_id
    ? JSON.stringify([
        "coach-demo",
        getWorkspace(),
        block.version_message_id,
        block.id,
        block.preset,
      ])
    : "";
  const maxN = block.preset === "checkpoint" ? 3 : 6;
  const [controls, setControls] = useState<{ n: number; flag: boolean }>(() => {
    if (storageKey && typeof localStorage !== "undefined") {
      try {
        const parsed = JSON.parse(localStorage.getItem(storageKey) || "null");
        if (
          parsed &&
          Number.isInteger(parsed.n) &&
          parsed.n >= 1 &&
          parsed.n <= maxN &&
          typeof parsed.flag === "boolean"
        ) {
          return parsed;
        }
      } catch {
        /* Optional storage. */
      }
    }
    return { n: Math.min(2, maxN), flag: true };
  });

  const update = (next: { n: number; flag: boolean }) => {
    setControls(next);
    if (storageKey && typeof localStorage !== "undefined") {
      try {
        localStorage.setItem(storageKey, JSON.stringify(next));
      } catch {
        /* Optional storage. */
      }
    }
  };

  const sample = copy(
    "系统在调用外部工具前必须写入幂等意图记录，并在超时后隔离不确定状态避免重复扣款。",
    "Write an idempotent intent before invoking external side effects, and quarantine timeouts as UNCERTAIN.",
  );
  const { n, flag } = controls;
  const chunkLen = n * 6;
  const chunkCount = Math.ceil(sample.length / chunkLen);
  const batches = Math.ceil(12 / n);
  const delays = Array.from({ length: n }, (_, i) => (flag ? 2 ** i : 1));
  const totalDelay = delays.reduce((a, b) => a + b, 0);

  const sliderLabel =
    block.preset === "chunk"
      ? copy("单块字符数", "Chunk size")
      : block.preset === "retry"
        ? copy("失败重试次数", "Failure retries")
        : block.preset === "queue"
          ? copy("并发 Worker 数", "Concurrent workers")
          : copy("故障发生阶段", "Failure point");

  const checkpointToggleId = useId();
  const retryToggleId = useId();
  const checkpointLabels = [
    copy("投递前崩溃", "Before side effect"),
    copy("投递后 · ACK 前超时", "After effect · before ACK"),
    copy("落盘完成后崩溃", "After checkpoint"),
  ];

  return (
    <div className="cp-tb-lab">
      <div className="cp-tb-lab-controls">
        {block.preset === "checkpoint" ? (
          <div className="cp-tb-lab-row">
            <span className="cp-tb-lab-label">{sliderLabel}</span>
            <LiquidSegmented<string>
              value={String(n)}
              options={checkpointLabels.map((lbl, idx) => ({ value: String(idx + 1), label: lbl }))}
              onChange={(val) => update({ n: Number(val), flag })}
              ariaLabel={sliderLabel}
              size="sm"
            />
          </div>
        ) : (
          <VernierSlider
            label={sliderLabel}
            value={n}
            min={1}
            max={maxN}
            step={1}
            unit={block.preset === "chunk" ? copy("×6 字", "×6 ch") : ""}
            onChange={(val) => update({ n: Math.round(val), flag })}
          />
        )}
        {block.preset === "checkpoint" ? (
          <div className="cp-tb-toggle-row">
            <label htmlFor={checkpointToggleId} className="cp-tb-lab-label">
              {copy("开启 UNCERTAIN 幂等隔离开关", "Enable UNCERTAIN idempotency isolation")}
            </label>
            <HardwareToggle
              id={checkpointToggleId}
              checked={flag}
              onChange={(checked) => update({ n, flag: checked })}
              label={copy("开启 UNCERTAIN 幂等隔离开关", "Enable UNCERTAIN idempotency isolation")}
            />
          </div>
        ) : null}
        {block.preset === "retry" ? (
          <div className="cp-tb-toggle-row">
            <label htmlFor={retryToggleId} className="cp-tb-lab-label">
              {copy("指数退避 (Exponential Backoff)", "Exponential Backoff")}
            </label>
            <HardwareToggle
              id={retryToggleId}
              checked={flag}
              onChange={(checked) => update({ n, flag: checked })}
              label={copy("指数退避 (Exponential Backoff)", "Exponential Backoff")}
            />
          </div>
        ) : null}
      </div>

      <div className="cp-tb-lab-readout" aria-live="polite">
        {block.preset === "chunk" ? (
          <>
            <div className="cp-tb-lab-kpis">
              <div className="cp-tb-kpi-box">
                <span>{copy("切片数", "Chunks")}</span>
                <strong className="cp-tabular">{chunkCount}</strong>
              </div>
              <div className="cp-tb-kpi-box">
                <span>{copy("单块长度", "Chars/chunk")}</span>
                <strong className="cp-tabular">{chunkLen}</strong>
              </div>
            </div>
            <div className="cp-tb-chunk-list">
              {Array.from({ length: chunkCount }, (_, i) => (
                <span key={i} className="cp-tb-chunk-pill">
                  #{i + 1} {sample.slice(i * chunkLen, (i + 1) * chunkLen)}
                </span>
              ))}
            </div>
          </>
        ) : block.preset === "queue" ? (
          <div className="cp-tb-lab-kpis">
            <div className="cp-tb-kpi-box">
              <span>{copy("12 任务批次数", "Batches (12 jobs)")}</span>
              <strong className="cp-tabular">{batches}</strong>
            </div>
            <div className="cp-tb-kpi-box">
              <span>{copy("预计完成时间", "Est. finish")}</span>
              <strong className="cp-tabular">{batches}s</strong>
            </div>
          </div>
        ) : block.preset === "retry" ? (
          <>
            <div className="cp-tb-lab-kpis">
              <div className="cp-tb-kpi-box">
                <span>{copy("总等待耗时", "Total wait")}</span>
                <strong className="cp-tabular">{totalDelay}s</strong>
              </div>
              <div className="cp-tb-kpi-box">
                <span>{copy("第 N 次成功", "Success attempt")}</span>
                <strong className="cp-tabular">#{n + 1}</strong>
              </div>
            </div>
            <p className="cp-tb-lab-outcome cp-tabular">
              {copy("退避序列：", "Backoff: ")} {delays.map((d) => `${d}s`).join(" → ")}
            </p>
          </>
        ) : (
          <>
            <div className="cp-tb-lab-kpis">
              <div className="cp-tb-kpi-box">
                <span>{copy("重复副作用", "Duplicate effects")}</span>
                <strong
                  className={`cp-tabular ${n === 2 && !flag ? "cp-tb-val-gap" : "cp-tb-val-pass"}`}
                >
                  {n === 2 && !flag ? copy("1 次风险", "1 risk") : copy("0 次", "0")}
                </strong>
              </div>
              <div className="cp-tb-kpi-box">
                <span>{copy("人工对账队列", "Reconcile queue")}</span>
                <strong className="cp-tabular">
                  {n === 2 && flag ? copy("+1 条", "+1 item") : copy("0 条", "0")}
                </strong>
              </div>
            </div>
            <p className="cp-tb-lab-outcome">
              {n === 1
                ? copy(
                    "副作用尚未发出，可直接安全重试。",
                    "Crashed before side effect: safe to retry.",
                  )
                : n === 2
                  ? flag
                    ? copy(
                        "已落盘 UNCERTAIN，阻断自动重发并转人工对账，零重复扣款。",
                        "Marked UNCERTAIN: auto-retry blocked, queued for reconciliation.",
                      )
                    : copy(
                        "未启用隔离：自动重发将触发二次外部副作用！",
                        "No isolation: blind retry triggers duplicate external side effect!",
                      )
                  : copy(
                      "检查点已落盘，幂等键直接命中跳过重执行。",
                      "Checkpoint committed: idempotency key skips re-execution.",
                    )}
            </p>
          </>
        )}
      </div>
    </div>
  );
}

export function DeclarativeLabView({ block, copy }: { block: InteractiveLabBlock; copy: CopyFn }) {
  const labId = useId();
  const [state, setState] = useState<Record<string, string | number | boolean>>(() => {
    const init: Record<string, string | number | boolean> = {};
    for (const c of block.controls) {
      init[c.id] = c.default;
    }
    return init;
  });

  const matched = useMemo(() => {
    let best = block.scenarios[0];
    let bestScore = -1;
    for (const sc of block.scenarios) {
      const entries = Object.entries(sc.when);
      const exact = entries.every(([k, expected]) => {
        const actual = state[k];
        if (typeof expected === "number" && typeof actual === "number") {
          return Math.abs(actual - expected) < 1e-6;
        }
        return actual === expected;
      });
      if (exact && entries.length > bestScore) {
        best = sc;
        bestScore = entries.length;
      }
    }
    if (bestScore >= 0) return best;
    return {
      outcome: block.default_outcome || best?.outcome || block.summary,
      metrics: block.default_metrics?.length ? block.default_metrics : (best?.metrics ?? []),
    };
  }, [block.default_metrics, block.default_outcome, block.scenarios, block.summary, state]);

  return (
    <div className="cp-tb-lab">
      <div className="cp-tb-lab-controls">
        {block.controls.map((ctrl) => {
          const val = state[ctrl.id];
          if (ctrl.kind === "segmented" && ctrl.options && ctrl.options.length >= 2) {
            return (
              <div key={ctrl.id} className="cp-tb-lab-row">
                <span className="cp-tb-lab-label">{ctrl.label}</span>
                <LiquidSegmented<string>
                  value={String(val)}
                  options={ctrl.options.map((opt) => ({ value: opt, label: opt }))}
                  onChange={(next) => setState((prev) => ({ ...prev, [ctrl.id]: next }))}
                  ariaLabel={ctrl.label}
                  size="sm"
                />
              </div>
            );
          }
          if (ctrl.kind === "toggle") {
            const toggleId = `${labId}-${ctrl.id}`;
            return (
              <div key={ctrl.id} className="cp-tb-toggle-row">
                <label htmlFor={toggleId} className="cp-tb-lab-label">
                  {ctrl.label}
                </label>
                <HardwareToggle
                  id={toggleId}
                  checked={Boolean(val)}
                  onChange={(checked) => setState((prev) => ({ ...prev, [ctrl.id]: checked }))}
                  label={ctrl.label}
                />
              </div>
            );
          }
          return (
            <VernierSlider
              key={ctrl.id}
              label={ctrl.label}
              value={Number(val)}
              min={ctrl.min ?? 0}
              max={ctrl.max ?? 10}
              step={ctrl.step ?? 1}
              unit={ctrl.unit ?? ""}
              onChange={(next) => setState((prev) => ({ ...prev, [ctrl.id]: next }))}
            />
          );
        })}
      </div>

      <div className="cp-tb-lab-readout" aria-live="polite">
        <div className="cp-tb-lab-kpis">
          {matched.metrics.map((m, idx) => (
            <div key={`${m.label}-${idx}`} className="cp-tb-kpi-box">
              <span>{m.label}</span>
              <strong className={`cp-tabular cp-tb-val-${m.tone ?? "neutral"}`}>{m.value}</strong>
            </div>
          ))}
        </div>
        <p className="cp-tb-lab-outcome">
          <span className="cp-tb-kicker">{copy("实时结果", "Outcome")}</span>
          {matched.outcome}
        </p>
      </div>
    </div>
  );
}

