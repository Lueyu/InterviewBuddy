import { SlidersHorizontal } from "lucide-react";
import { useLocale } from "../../i18n";
import { HardwareToggle, LiquidSegmented } from "../kit/TactileControls";
import type { InterviewerPressure } from "./model";

export interface InlinePressureCardProps {
  pressure: InterviewerPressure;
  onPressureChange: (next: InterviewerPressure) => void;
  interruptEnabled: boolean;
  onInterruptEnabledChange: (next: boolean) => void;
  requestedMode?: InterviewerPressure | null;
  messageId?: number;
}

export function InlinePressureCard({
  pressure,
  onPressureChange,
  interruptEnabled,
  onInterruptEnabledChange,
  requestedMode,
  messageId,
}: InlinePressureCardProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);

  const options: ReadonlyArray<{ value: InterviewerPressure; label: string }> = [
    { value: "gentle", label: label("温和引导", "Gentle") },
    { value: "realistic", label: label("真实面试", "Realistic") },
    { value: "stress", label: label("高压追问", "High-Stress") },
  ];

  const descriptions: Record<InterviewerPressure, string> = {
    gentle: label(
      "温和引导：注重拆解思路与循序提示，适合初次演练或补齐基础表达。",
      "Gentle: structured hints and collaborative framing for early practice.",
    ),
    realistic: label(
      "真实面试：贴近一线技术面试官节奏，围绕架构权衡、故障排查与个人贡献追问。",
      "Realistic: standard senior interviewer pacing on tradeoffs, debugging, and ownership.",
    ),
    stress: label(
      "高压追问：高频质疑边界条件、容量瓶颈与指标真实性，极限检验抗压表达。",
      "High-Stress: relentless probing of edge cases, scale bottlenecks, and metric rigor.",
    ),
  };

  const toggleId = `cp-inline-pressure-interrupt-${messageId ?? "live"}`;

  return (
    <section
      className="cp-inline-pressure-card"
      data-testid="inline-pressure-card"
      data-pressure={pressure}
      aria-label={label("面试官压力挡位调节", "Interviewer pressure controls")}
    >
      <header className="cp-inline-pressure-head">
        <span className="cp-inline-pressure-title">
          <SlidersHorizontal size={14} aria-hidden="true" />
          <strong>{label("面试官压力挡位", "Interviewer Pressure")}</strong>
        </span>
        {requestedMode && (
          <span className="cp-inline-pressure-hint">
            {label("已按指令唤起调节卡片", "Opened from your request")}
          </span>
        )}
      </header>

      <div className="cp-inline-pressure-segmented">
        <LiquidSegmented<InterviewerPressure>
          value={pressure}
          options={options}
          onChange={onPressureChange}
          ariaLabel={label("选择面试官压力挡位", "Select interviewer pressure level")}
          size="sm"
        />
      </div>

      <p className="cp-inline-pressure-desc">{descriptions[pressure]}</p>

      <div className="cp-inline-pressure-switch-row">
        <div className="cp-inline-pressure-switch-copy">
          <label htmlFor={toggleId}>{label("允许追问打断", "Allow follow-up interruptions")}</label>
          <small>
            {label(
              "开启后，遇到模糊指标或“我们”表述时会立刻深挖追问。",
              "Proactively interrupts vague metrics or hand-wavy ownership claims.",
            )}
          </small>
        </div>
        <HardwareToggle
          id={toggleId}
          checked={interruptEnabled}
          onChange={onInterruptEnabledChange}
          label={label("允许追问打断", "Allow follow-up interruptions")}
        />
      </div>
    </section>
  );
}

