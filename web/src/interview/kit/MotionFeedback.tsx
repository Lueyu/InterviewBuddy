import {
  Component,
  type ErrorInfo,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
} from "react";
import { Icon } from "./Icon";
import { TactileButton } from "./TactileControls";
import { triggerTactile } from "./tactileFeedback";

type LiveWaveformProps = {
  playing: boolean;
  bars?: number;
  ariaLabel?: string;
  /** Playback progress in [0, 1] when used as an interactive tape-deck waveform scrubber. */
  progress?: number;
  /** When provided, turns the waveform into a tactile drag/wheel/keyboard audio scrubber. */
  onSeek?: (ratio: number) => void;
  seekStep?: number;
};

function waveformHeightPct(index: number): number {
  const wave = Math.abs(Math.sin((index + 1) * 0.72) * 0.65 + Math.cos((index + 1) * 0.37) * 0.35);
  return Math.min(96, Math.max(24, Math.round(26 + 68 * wave)));
}

/** Deterministic multi-bar audio waveform that animates smoothly and optionally supports tactile scrubbing. */
export function LiveWaveform({
  playing,
  bars = 24,
  ariaLabel = "播客实时音频波形",
  progress,
  onSeek,
  seekStep = 0.02,
}: LiveWaveformProps) {
  const safeBars = Number.isFinite(bars) ? Math.min(48, Math.max(1, Math.round(bars))) : 24;
  const safeProgress =
    typeof progress === "number" && Number.isFinite(progress)
      ? Math.min(1, Math.max(0, progress))
      : undefined;
  const interactive = typeof onSeek === "function";
  const waveRef = useRef<HTMLDivElement | null>(null);
  const wheelAccumRef = useRef(0);
  const draggingRef = useRef<number | null>(null);
  const lastBarRef = useRef<number>(-1);

  const stateRef = useRef({ safeProgress: safeProgress ?? 0, seekStep, onSeek, safeBars });
  stateRef.current = { safeProgress: safeProgress ?? 0, seekStep, onSeek, safeBars };

  const emitSeek = (rawRatio: number) => {
    const s = stateRef.current;
    if (!s.onSeek || !Number.isFinite(rawRatio)) return;
    const clamped = Math.min(1, Math.max(0, Number(rawRatio.toFixed(4))));
    const barIndex = Math.round(clamped * (s.safeBars - 1));
    if (barIndex !== lastBarRef.current) {
      lastBarRef.current = barIndex;
      triggerTactile("scrub");
    }
    s.onSeek(clamped);
  };

  const emitSeekRef = useRef(emitSeek);
  emitSeekRef.current = emitSeek;

  useEffect(() => {
    if (!interactive) return;
    const el = waveRef.current;
    if (!el || typeof el.addEventListener !== "function") return;
    const WAVE_WHEEL_PX = 18;
    const onWheel = (event: WheelEvent) => {
      if (!Number.isFinite(event.deltaY) || event.deltaY === 0) return;
      event.preventDefault();
      if (
        (wheelAccumRef.current > 0 && event.deltaY < 0) ||
        (wheelAccumRef.current < 0 && event.deltaY > 0)
      ) {
        wheelAccumRef.current = 0;
      }
      if (Math.abs(event.deltaY) >= WAVE_WHEEL_PX) {
        wheelAccumRef.current = 0;
        const dir = event.deltaY < 0 ? 1 : -1;
        emitSeekRef.current(stateRef.current.safeProgress + dir * stateRef.current.seekStep);
        return;
      }
      wheelAccumRef.current += event.deltaY;
      if (Math.abs(wheelAccumRef.current) >= WAVE_WHEEL_PX) {
        const dir = wheelAccumRef.current < 0 ? 1 : -1;
        wheelAccumRef.current = 0;
        emitSeekRef.current(stateRef.current.safeProgress + dir * stateRef.current.seekStep);
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener?.("wheel", onWheel);
  }, [interactive]);

  const ratioFromPointer = (clientX: number, target: HTMLElement | null): number | null => {
    if (!target || typeof target.getBoundingClientRect !== "function") return null;
    const rect = target.getBoundingClientRect();
    if (!rect.width) return null;
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
  };

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (!interactive || event.isPrimary === false) return;
    if (typeof event.button === "number" && event.button !== 0) return;
    draggingRef.current = event.pointerId;
    try {
      event.currentTarget?.setPointerCapture?.(event.pointerId);
    } catch {
      // Ignore environments without pointer capture.
    }
    const ratio = ratioFromPointer(event.clientX, event.currentTarget);
    if (ratio !== null) emitSeek(ratio);
  };

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (!interactive || draggingRef.current !== event.pointerId) return;
    const ratio = ratioFromPointer(event.clientX, event.currentTarget);
    if (ratio !== null) emitSeek(ratio);
  };

  const handlePointerEnd = (event: PointerEvent<HTMLDivElement>) => {
    if (draggingRef.current !== event.pointerId) return;
    draggingRef.current = null;
    try {
      if (event.currentTarget?.hasPointerCapture?.(event.pointerId)) {
        event.currentTarget.releasePointerCapture?.(event.pointerId);
      }
    } catch {
      // Ignore release failure.
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!interactive) return;
    const base = safeProgress ?? 0;
    if (event.key === "ArrowRight" || event.key === "ArrowUp") {
      event.preventDefault?.();
      emitSeek(base + seekStep);
    } else if (event.key === "ArrowLeft" || event.key === "ArrowDown") {
      event.preventDefault?.();
      emitSeek(base - seekStep);
    } else if (event.key === "Home") {
      event.preventDefault?.();
      emitSeek(0);
    } else if (event.key === "End") {
      event.preventDefault?.();
      emitSeek(1);
    }
  };

  const interactiveProps = interactive
    ? {
        role: "slider" as const,
        tabIndex: 0,
        "aria-valuemin": 0,
        "aria-valuemax": 100,
        "aria-valuenow": Math.round((safeProgress ?? 0) * 100),
        onPointerDown: handlePointerDown,
        onPointerMove: handlePointerMove,
        onPointerUp: handlePointerEnd,
        onPointerCancel: handlePointerEnd,
        onLostPointerCapture: handlePointerEnd,
        onKeyDown: handleKeyDown,
      }
    : {
        role: "img" as const,
      };

  return (
    <div
      ref={waveRef}
      className={`cp-waveform${playing ? " is-playing" : ""}${interactive ? " is-interactive" : ""}${safeProgress !== undefined ? " has-progress" : ""}`}
      aria-label={ariaLabel}
      data-playing={playing ? "true" : "false"}
      {...interactiveProps}
    >
      {Array.from({ length: safeBars }, (_, index) => {
        const barRatio = safeBars > 1 ? index / (safeBars - 1) : 0;
        const isPlayed = safeProgress !== undefined && barRatio <= safeProgress + 0.001;
        return (
          <span
            key={index}
            data-wave-bar="true"
            data-played={isPlayed ? "true" : undefined}
            className={`cp-waveform-bar${isPlayed ? " is-played" : ""}`}
            style={{
              height: `${waveformHeightPct(index)}%`,
              animationDelay: `${(index % 8) * 90}ms`,
            }}
          />
        );
      })}
      {interactive && safeProgress !== undefined ? (
        <span
          aria-hidden="true"
          className="cp-waveform-playhead"
          style={{ left: `${(safeProgress * 100).toFixed(2)}%` }}
        />
      ) : null}
    </div>
  );
}

type SkeletonCardProps = {
  lines?: number;
};

/** Ceramic shimmer placeholder card for loading states. */
export function SkeletonCard({ lines = 3 }: SkeletonCardProps) {
  const safeLines = Number.isFinite(lines) ? Math.min(12, Math.max(1, Math.round(lines))) : 3;
  return (
    <div className="cp-skeleton-card" aria-busy="true">
      <div className="cp-skeleton-title" />
      {Array.from({ length: safeLines }, (_, index) => (
        <div
          key={index}
          data-skeleton-line="true"
          className="cp-skeleton-line"
          style={index === safeLines - 1 ? { width: "64%" } : undefined}
        />
      ))}
    </div>
  );
}

/** Full-shell skeleton mirroring sidebar rail + 52px topbar + main workspace stage. */
export function SkeletonShell({ label = "正在打开工作台…" }: { label?: string }) {
  return (
    <div className="cp-skeleton-shell" role="status" aria-busy="true" aria-label={label}>
      <div className="cp-skeleton-rail" aria-hidden="true">
        <div className="cp-skeleton-block cp-skeleton-brand" />
        <div className="cp-skeleton-block cp-skeleton-nav-item" />
        <div className="cp-skeleton-block cp-skeleton-nav-item" />
        <div className="cp-skeleton-block cp-skeleton-nav-item" />
        <div className="cp-skeleton-block cp-skeleton-nav-item" />
      </div>
      <div className="cp-skeleton-main" aria-hidden="true">
        <div className="cp-skeleton-topbar">
          <div className="cp-skeleton-block cp-skeleton-top-title" />
          <div className="cp-skeleton-block cp-skeleton-top-pill" />
        </div>
        <div className="cp-skeleton-stage">
          <div className="cp-skeleton-block cp-skeleton-hero-title" />
          <div className="cp-skeleton-card">
            <div className="cp-skeleton-title" />
            <div className="cp-skeleton-line" />
            <div className="cp-skeleton-line" style={{ width: "78%" }} />
          </div>
          <div className="cp-skeleton-card">
            <div className="cp-skeleton-title" style={{ width: "34%" }} />
            <div className="cp-skeleton-line" />
            <div className="cp-skeleton-line" style={{ width: "58%" }} />
          </div>
        </div>
      </div>
    </div>
  );
}

/** Layout-matched list skeleton mirroring uniform data/settings/episode/task rows. */
export function SkeletonRows({
  rows = 4,
  showMedia = false,
  compact = false,
  label = "正在加载内容…",
  className = "",
}: {
  rows?: number;
  showMedia?: boolean;
  compact?: boolean;
  label?: string;
  className?: string;
}) {
  const safeRows = Number.isFinite(rows) ? Math.min(12, Math.max(1, Math.round(rows))) : 4;
  return (
    <div
      className={`cp-skeleton-rows${compact ? " is-compact" : ""}${className ? ` ${className}` : ""}`}
      role="status"
      aria-busy="true"
      aria-label={label}
    >
      {Array.from({ length: safeRows }, (_, index) => (
        <div key={index} className="cp-skeleton-row" aria-hidden="true">
          {showMedia ? <div className="cp-skeleton-block cp-skeleton-thumb" /> : null}
          <div className="cp-skeleton-row-body">
            <div
              className="cp-skeleton-title"
              style={{ width: `${52 - (index % 3) * 8}%` }}
            />
            <div
              className="cp-skeleton-line"
              style={{ width: `${82 - (index % 2) * 14}%` }}
            />
          </div>
          <div className="cp-skeleton-block cp-skeleton-row-cta" />
        </div>
      ))}
    </div>
  );
}

/** Layout-matched card grid skeleton mirroring Bento / Hub / Twin / Exam cards. */
export function SkeletonGrid({
  cards = 4,
  columns = 2,
  label = "正在加载内容…",
  className = "",
}: {
  cards?: number;
  columns?: 2 | 3 | 4;
  label?: string;
  className?: string;
}) {
  const safeCards = Number.isFinite(cards) ? Math.min(8, Math.max(1, Math.round(cards))) : 4;
  return (
    <div
      className={`cp-skeleton-grid is-cols-${columns}${className ? ` ${className}` : ""}`}
      role="status"
      aria-busy="true"
      aria-label={label}
    >
      {Array.from({ length: safeCards }, (_, index) => (
        <div key={index} className="cp-skeleton-card" aria-hidden="true">
          <div className="cp-skeleton-title" style={{ width: `${46 + (index % 2) * 12}%` }} />
          <div className="cp-skeleton-line" />
          <div className="cp-skeleton-line" style={{ width: "68%" }} />
        </div>
      ))}
    </div>
  );
}

/** Layout-matched document/reader skeleton mirroring header + prose paragraphs + media/code block. */
export function SkeletonArticle({
  label = "正在加载详情…",
  className = "",
}: {
  label?: string;
  className?: string;
}) {
  return (
    <div
      className={`cp-skeleton-article${className ? ` ${className}` : ""}`}
      role="status"
      aria-busy="true"
      aria-label={label}
    >
      <div className="cp-skeleton-block cp-skeleton-hero-title" aria-hidden="true" />
      <div className="cp-skeleton-line" style={{ width: "44%" }} aria-hidden="true" />
      <div className="cp-skeleton-block cp-skeleton-media-box" aria-hidden="true" />
      <div className="cp-skeleton-line" aria-hidden="true" />
      <div className="cp-skeleton-line" style={{ width: "92%" }} aria-hidden="true" />
      <div className="cp-skeleton-line" style={{ width: "74%" }} aria-hidden="true" />
    </div>
  );
}

type ConfirmDialogProps = {
  open: boolean;
  title: string;
  description?: string;
  confirmLabel: string;
  busyLabel?: string;
  cancelLabel?: string;
  closeLabel?: string;
  danger?: boolean;
  busy?: boolean;
  error?: string | null;
  returnFocusTo?: { current: { focus?: () => void } | null };
  onConfirm: () => void;
  onCancel: () => void;
};

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Modal confirmation dialog with focus trap, safe backdrop dismissal, and Escape handling. */
export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  busyLabel,
  cancelLabel = "取消",
  closeLabel = "关闭",
  danger = false,
  busy = false,
  error = null,
  returnFocusTo,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const safeId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const titleId = `cp-dialog-title-${safeId}`;
  const descId = `cp-dialog-desc-${safeId}`;
  const panelRef = useRef<HTMLDivElement | null>(null);
  const backdropPointerDownRef = useRef(false);
  const onCancelRef = useRef(onCancel);
  onCancelRef.current = onCancel;
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const returnFocusToRef = useRef(returnFocusTo);
  returnFocusToRef.current = returnFocusTo;

  useEffect(() => {
    if (!open) return;

    const prevFocused =
      typeof document !== "undefined"
        ? (document.activeElement as { focus?: () => void } | null)
        : null;
    const panel = panelRef.current;
    const focusables =
      panel && typeof panel.querySelectorAll === "function"
        ? Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
        : [];
    if (focusables.length > 0) {
      focusables[0].focus?.();
    } else {
      panel?.focus?.();
    }

    const canListenWindow =
      typeof window !== "undefined" && typeof window.addEventListener === "function";

    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        if (event.defaultPrevented || event.isComposing || busyRef.current) return;
        event.preventDefault?.();
        onCancelRef.current();
        return;
      }

      if (event.key === "Tab" && panel && typeof panel.querySelectorAll === "function") {
        const items = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
        if (items.length === 0) {
          event.preventDefault?.();
          panel.focus?.();
          return;
        }
        const first = items[0];
        const last = items[items.length - 1];
        const active = typeof document !== "undefined" ? document.activeElement : null;
        const insidePanel =
          active !== null &&
          (active === panel ||
            (typeof panel.contains === "function"
              ? panel.contains(active as Node)
              : items.includes(active as HTMLElement)));
        if (!insidePanel) {
          event.preventDefault?.();
          (event.shiftKey ? last : first).focus?.();
          return;
        }
        if (event.shiftKey) {
          if (active === first || active === panel) {
            event.preventDefault?.();
            last.focus?.();
          }
        } else if (active === last) {
          event.preventDefault?.();
          first.focus?.();
        }
      }
    };

    if (canListenWindow) {
      window.addEventListener("keydown", handleKeyDown);
    }

    return () => {
      if (canListenWindow) {
        window.removeEventListener?.("keydown", handleKeyDown);
      }
      const prevEl = prevFocused as ({ focus?: () => void; isConnected?: boolean } | null);
      const isBody = typeof document !== "undefined" && prevEl === (document.body as unknown);
      if (prevEl && !isBody && prevEl.isConnected !== false) {
        prevEl.focus?.();
      } else {
        returnFocusToRef.current?.current?.focus?.();
      }
    };
  }, [open]);

  if (!open) {
    return null;
  }

  return (
    <div
      className="cp-dialog-backdrop"
      onMouseDown={(event) => {
        backdropPointerDownRef.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        const shouldClose = !busy && backdropPointerDownRef.current && event.target === event.currentTarget;
        backdropPointerDownRef.current = false;
        if (shouldClose) {
          onCancel();
        }
      }}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descId : undefined}
        tabIndex={-1}
        className="cp-dialog-panel"
        onClick={(event) => event.stopPropagation?.()}
      >
        <div className="cp-dialog-header">
          <h2 id={titleId} className="cp-dialog-title">
            {title}
          </h2>
          <button
            type="button"
            className="cp-dialog-close"
            aria-label={closeLabel}
            disabled={busy}
            onClick={onCancel}
          >
            <Icon name="close" size={16} />
          </button>
        </div>

        {description ? (
          <p id={descId} className="cp-dialog-desc">
            {description}
          </p>
        ) : null}

        {error ? (
          <p role="alert" className="cp-dialog-error" data-testid="confirm-dialog-error">
            {error}
          </p>
        ) : null}

        <div className="cp-dialog-actions">
          <TactileButton variant="ghost" disabled={busy} onClick={onCancel}>
            {cancelLabel}
          </TactileButton>
          <TactileButton
            variant={danger ? "danger" : "primary"}
            disabled={busy}
            aria-busy={busy || undefined}
            onClick={onConfirm}
          >
            {busy && busyLabel ? busyLabel : confirmLabel}
          </TactileButton>
        </div>
      </div>
    </div>
  );
}

type ErrorBoundaryProps = {
  children: ReactNode;
  title?: string;
  resetLabel?: string;
  fallbackMessage?: string;
  onReset?: () => void;
};

type ErrorBoundaryState = {
  hasError: boolean;
  errorMessage: string;
  usedFallback: boolean;
};

function normalizeError(error: unknown): { errorMessage: string; usedFallback: boolean } {
  if (error instanceof Error) {
    return { errorMessage: error.message.trim(), usedFallback: false };
  }
  if (typeof error === "string") {
    return { errorMessage: error.trim(), usedFallback: false };
  }
  return { errorMessage: "", usedFallback: true };
}

/** Resilient error boundary offering inline reset recovery without crashing the shell. */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false, errorMessage: "", usedFallback: false };

  static getDerivedStateFromError(error: unknown): ErrorBoundaryState {
    return { hasError: true, ...normalizeError(error) };
  }

  componentDidCatch(_error: unknown, _info: ErrorInfo) {
    // Error state is surfaced via the inline recovery alert UI.
  }

  reset = () => {
    this.setState({ hasError: false, errorMessage: "", usedFallback: false });
    this.props.onReset?.();
  };

  render() {
    if (this.state.hasError) {
      const title = this.props.title ?? "当前视图遇到意外错误";
      const resetLabel = this.props.resetLabel ?? "重试";
      const displayMessage = this.state.usedFallback
        ? (this.props.fallbackMessage ?? "未知错误")
        : this.state.errorMessage;
      return (
        <div role="alert" className="cp-error-boundary">
          <span className="cp-error-boundary-icon" aria-hidden="true">
            <Icon name="alert" size={22} />
          </span>
          <div className="cp-error-boundary-body">
            <h3 className="cp-error-boundary-title">{title}</h3>
            {displayMessage ? <p className="cp-error-boundary-message">{displayMessage}</p> : null}
          </div>
          <TactileButton variant="primary" size="sm" onClick={this.reset}>
            {resetLabel}
          </TactileButton>
        </div>
      );
    }

    return this.props.children;
  }
}
