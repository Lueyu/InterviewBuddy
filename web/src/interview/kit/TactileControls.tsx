import {
  type ButtonHTMLAttributes,
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  prefersReducedMotion,
  triggerTactile,
  useKeycapPress,
  useSpotlightHover,
} from "./tactileFeedback";

type KeycapProps = {
  children: ReactNode;
  className?: string;
  "aria-hidden"?: boolean | "true" | "false";
  /** When set, highlights & physically depresses the keycap when matching hardware keys are pressed. */
  livePress?: boolean;
  shortcutKey?: string;
};

/** Physical keycap badge for keyboard shortcut hints with optional live hardware press sync. */
export function Keycap({
  children,
  className = "",
  "aria-hidden": ariaHidden,
  livePress = false,
  shortcutKey,
}: KeycapProps) {
  const inferred = shortcutKey ?? (typeof children === "string" ? children : undefined);
  const pressed = useKeycapPress(inferred, livePress);
  const classes = ["cp-keycap", "cp-tabular", pressed ? "is-pressed" : "", className]
    .filter(Boolean)
    .join(" ");
  return (
    <kbd className={classes} aria-hidden={ariaHidden} data-pressed={pressed ? "true" : undefined}>
      {children}
    </kbd>
  );
}

type TactileButtonVariant = "primary" | "secondary" | "ghost" | "danger";

interface TactileButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: TactileButtonVariant;
  size?: "sm" | "md";
  shortcut?: string;
  leadingIcon?: ReactNode;
  tactile?: boolean;
}

/** Tactile hardware-inspired button with spotlight specular hover, press acoustics, and keycap shortcut. */
export function TactileButton({
  variant = "secondary",
  size = "md",
  shortcut,
  leadingIcon,
  tactile = true,
  className = "",
  type = "button",
  "aria-keyshortcuts": ariaKeyShortcuts,
  onClick,
  onPointerMove,
  onPointerLeave,
  disabled,
  children,
  ...rest
}: TactileButtonProps) {
  const spotlight = useSpotlightHover();
  const classes = ["cp-btn", `cp-btn--${variant}`, `cp-btn--${size}`, className]
    .filter(Boolean)
    .join(" ");

  const handleClick = (event: MouseEvent<HTMLButtonElement>) => {
    if (!disabled && tactile) {
      triggerTactile("press");
    }
    onClick?.(event);
  };

  const handlePointerMove = (event: PointerEvent<HTMLButtonElement>) => {
    spotlight.onPointerMove(event);
    onPointerMove?.(event);
  };

  const handlePointerLeave = (event: PointerEvent<HTMLButtonElement>) => {
    spotlight.onPointerLeave(event);
    onPointerLeave?.(event);
  };

  return (
    <button
      type={type}
      disabled={disabled}
      className={classes}
      aria-keyshortcuts={ariaKeyShortcuts ?? (shortcut || undefined)}
      onClick={handleClick}
      onPointerMove={handlePointerMove}
      onPointerLeave={handlePointerLeave}
      {...rest}
    >
      {leadingIcon ? (
        <span className="cp-btn-icon" aria-hidden="true">
          {leadingIcon}
        </span>
      ) : null}
      {children != null ? <span>{children}</span> : null}
      {shortcut ? (
        <Keycap className="cp-btn-keycap" aria-hidden="true">
          {shortcut}
        </Keycap>
      ) : null}
    </button>
  );
}

type HardwareToggleProps = {
  checked: boolean;
  label: string;
  id?: string;
  testId?: string;
  tactile?: boolean;
} & (
  | { disabled: true; onChange?: never }
  | { disabled?: boolean; onChange: (checked: boolean) => void }
);

/** Machined toggle switch with LED phosphor glow, spring thumb recoil, and mechanical click feedback. */
export function HardwareToggle({
  checked,
  onChange,
  label,
  disabled = false,
  id,
  testId,
  tactile = true,
}: HardwareToggleProps) {
  const [flipping, setFlipping] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      data-testid={testId}
      disabled={disabled}
      className={`cp-hw-toggle${checked ? " is-on" : ""}${flipping ? " is-flipping" : ""}`}
      onClick={() => {
        if (!disabled && onChange) {
          const next = !checked;
          if (tactile) {
            triggerTactile(next ? "toggle-on" : "toggle-off");
          }
          if (!prefersReducedMotion()) {
            setFlipping(true);
            if (timerRef.current) clearTimeout(timerRef.current);
            timerRef.current = setTimeout(() => setFlipping(false), 180);
          }
          onChange(next);
        }
      }}
    >
      <span className="cp-hw-toggle-track" aria-hidden="true">
        <span className="cp-hw-toggle-led" />
        <span className="cp-hw-toggle-thumb" />
      </span>
    </button>
  );
}

interface SegmentedOption<T extends string> {
  value: T;
  label: string;
  badge?: string;
}

type LiquidSegmentedProps<T extends string> = {
  value: T;
  options: readonly SegmentedOption<T>[];
  onChange: (value: T) => void;
  ariaLabel: string;
  size?: "sm" | "md";
};

/** Liquid-pill segmented radio group with spring sliding thumb, tactile click, and roving keyboard navigation. */
export function LiquidSegmented<T extends string>({
  value,
  options,
  onChange,
  ariaLabel,
  size = "md",
}: LiquidSegmentedProps<T>) {
  const buttonRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const [sliding, setSliding] = useState(false);
  const slideTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const count = options.length;
  buttonRefs.current.length = count;

  const foundIndex = options.findIndex((opt) => opt.value === value);
  const activeIndex = foundIndex >= 0 ? foundIndex : 0;

  useEffect(() => {
    return () => {
      if (slideTimerRef.current) clearTimeout(slideTimerRef.current);
    };
  }, []);

  const commitValue = (nextValue: T) => {
    if (nextValue === value) return;
    triggerTactile("segment");
    setSliding(true);
    if (slideTimerRef.current) clearTimeout(slideTimerRef.current);
    slideTimerRef.current = setTimeout(() => setSliding(false), 200);
    onChange(nextValue);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (count === 0) return;
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      nextIndex = (index + 1) % count;
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      nextIndex = (index - 1 + count) % count;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = count - 1;
    }
    if (nextIndex === null) return;
    event.preventDefault?.();
    if (nextIndex !== index) {
      buttonRefs.current[nextIndex]?.focus?.();
    }
    commitValue(options[nextIndex].value);
  };

  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      className={`cp-segmented cp-segmented--${size}${sliding ? " is-sliding" : ""}`}
      style={count > 0 ? { gridTemplateColumns: `repeat(${count}, minmax(0, 1fr))` } : undefined}
    >
      {foundIndex >= 0 ? (
        <span
          aria-hidden="true"
          className="cp-segmented-thumb"
          style={{
            width: `calc((100% - var(--cp-segmented-pad, 4px) * 2) / ${count})`,
            transform: `translateX(${activeIndex * 100}%)`,
          }}
        />
      ) : null}
      {options.map((opt, index) => {
        const selected = opt.value === value;
        return (
          <button
            key={opt.value}
            ref={(el) => {
              buttonRefs.current[index] = el;
            }}
            type="button"
            role="radio"
            aria-checked={selected}
            tabIndex={index === activeIndex ? 0 : -1}
            className={`cp-segmented-option${selected ? " is-selected" : ""}`}
            onClick={() => commitValue(opt.value)}
            onKeyDown={(e) => handleKeyDown(e, index)}
          >
            <span>{opt.label}</span>
            {opt.badge ? <span className="cp-segmented-badge cp-tabular">{opt.badge}</span> : null}
          </button>
        );
      })}
    </div>
  );
}
