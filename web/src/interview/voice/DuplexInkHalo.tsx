import "./duplexHalo.css";

export type DuplexHaloState =
  | "ready"
  | "listening"
  | "speaking"
  | "thinking"
  | "bargein"
  | "degraded"
  | "skeleton";

interface DuplexInkHaloProps {
  state: DuplexHaloState;
  dataStateOverride?: string;
  bars?: number[];
  energy?: number;
  compact?: boolean;
  label?: string;
  testId?: string;
}

const DEFAULT_BARS: Record<DuplexHaloState, number[]> = {
  ready: [0.24, 0.28, 0.32, 0.28, 0.32, 0.28, 0.24],
  listening: [0.28, 0.54, 0.78, 0.94, 0.72, 0.5, 0.32],
  speaking: [0.34, 0.62, 0.48, 0.84, 0.66, 0.44, 0.3],
  thinking: [0.26, 0.36, 0.46, 0.36, 0.46, 0.36, 0.26],
  bargein: [0.42, 0.82, 0.68, 1.0, 0.86, 0.6, 0.38],
  degraded: [0.2, 0.2, 0.2, 0.2, 0.2, 0.2, 0.2],
  skeleton: [0.2, 0.2, 0.2, 0.2, 0.2, 0.2, 0.2],
};

/**
 * Shared Xuan-Paper & Pine-Soot organic ink acoustic ring (Figma VD-01..VD-10).
 * Bars stay still in ready/degraded/skeleton states; amplitude-reactive in live voice states.
 */
export function DuplexInkHalo({
  state,
  dataStateOverride,
  bars,
  energy = 0,
  compact = false,
  label,
  testId,
}: DuplexInkHaloProps) {
  const isLive = state === "listening" || state === "speaking" || state === "thinking" || state === "bargein";
  const resolvedBars = bars && bars.length === 7 ? bars : DEFAULT_BARS[state];
  const outerScale = state === "listening" || state === "bargein" ? 1 + Math.min(0.08, energy * 0.09) : 1;

  return (
    <div
      className={`ib-duplex-halo is-${state}${compact ? " is-compact" : ""}`}
      data-testid={testId}
      data-state={dataStateOverride ?? state}
      data-live={isLive ? "true" : "false"}
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <svg
        viewBox="0 0 168 168"
        width={compact ? 116 : 168}
        height={compact ? 116 : 168}
        className="ib-duplex-halo__svg"
      >
        <circle
          cx="84"
          cy="84"
          r="78"
          className="ib-duplex-halo__ring-outer"
          style={{ transform: `scale(${outerScale.toFixed(3)})` }}
        />
        <circle cx="84" cy="84" r="61" className="ib-duplex-halo__ring-mid" />
        <path
          d="M84 12 A72 72 0 0 1 156 84"
          className="ib-duplex-halo__orbit"
          strokeLinecap="round"
        />
        <circle cx="84" cy="23" r="3" className="ib-duplex-halo__dot" />
      </svg>

      <div className="ib-duplex-halo__bars" aria-hidden="true">
        {resolvedBars.map((ratio, idx) => (
          <span
            key={idx}
            className="ib-duplex-halo__bar"
            style={{
              height: `${Math.round(Math.max(0.16, Math.min(1, ratio)) * (compact ? 38 : 54))}px`,
              animationDelay: `${idx * 70}ms`,
            }}
          />
        ))}
      </div>
    </div>
  );
}
