import { triggerTactile } from "../kit/tactileFeedback";


export interface MobileStepperProps {
  title: string;
  subtitle?: string;
  valueLabel: string;
  canDecrement: boolean;
  canIncrement: boolean;
  onDecrement: () => void;
  onIncrement: () => void;
  decrementLabel: string;
  incrementLabel: string;
  presets?: Array<{ label: string; active: boolean; disabled?: boolean; onSelect: () => void }>;
  disabled?: boolean;
  testId?: string;
}

/**
 * Touch-friendly mobile stepper row (>=44px hit targets) replacing desktop RotaryKnob
 * in Exam Configuration and Podcast Playback controls on <=768px viewports.
 */
export function MobileStepper({
  title,
  subtitle,
  valueLabel,
  canDecrement,
  canIncrement,
  onDecrement,
  onIncrement,
  decrementLabel,
  incrementLabel,
  presets,
  disabled = false,
  testId,
}: MobileStepperProps) {
  return (
    <div className="cp-m-stepper-wrap" data-testid={testId}>
      <div className="cp-m-stepper-row">
        <div className="cp-m-stepper-meta">
          <strong className="cp-m-stepper-title">{title}</strong>
          {subtitle ? <small className="cp-m-stepper-sub">{subtitle}</small> : null}
        </div>
        <div className="cp-m-stepper-ctrl">
          <button
            type="button"
            className="cp-m-stepper-btn"
            aria-label={decrementLabel}
            disabled={disabled || !canDecrement}
            onClick={() => {
              triggerTactile("tick");
              onDecrement();
            }}
          >
            −
          </button>
          <span className="cp-m-stepper-val cp-tabular" aria-live="polite">
            {valueLabel}
          </span>
          <button
            type="button"
            className="cp-m-stepper-btn"
            aria-label={incrementLabel}
            disabled={disabled || !canIncrement}
            onClick={() => {
              triggerTactile("tick");
              onIncrement();
            }}
          >
            +
          </button>
        </div>
      </div>

      {presets && presets.length > 0 && (
        <div className="cp-m-stepper-presets" role="group" aria-label={title}>
          {presets.map((preset) => (
            <button
              key={preset.label}
              type="button"
              className={`cp-m-preset-pill cp-tabular${preset.active ? " is-active" : ""}`}
              aria-pressed={preset.active}
              disabled={disabled || Boolean(preset.disabled)}
              onClick={() => {
                triggerTactile("segment");
                preset.onSelect();
              }}
            >
              {preset.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
