import { useCallback, useEffect, useRef, useState } from "react";

const STORAGE_KEY = "ib:study_split_chat_ratio_v1";
const DEFAULT_RATIO = 0.42;
const MIN_CHAT_PX = 360;
const MIN_STUDY_PX = 420;

export function loadSavedChatSplitRatio(): number {
  if (typeof window === "undefined") return DEFAULT_RATIO;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_RATIO;
    const num = Number(raw);
    if (Number.isFinite(num) && num >= 0.28 && num <= 0.65) return num;
  } catch {
    /* ignore storage errors */
  }
  return DEFAULT_RATIO;
}

export function saveChatSplitRatio(ratio: number): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, ratio.toFixed(4));
  } catch {
    /* ignore storage errors */
  }
}

interface SplitResizeHandleProps {
  containerRef: React.RefObject<HTMLElement | null>;
  ratio: number;
  onRatioChange: (nextRatio: number) => void;
  onDraggingChange?: (dragging: boolean) => void;
  english?: boolean;
}

export function SplitResizeHandle({
  containerRef,
  ratio,
  onRatioChange,
  onDraggingChange,
  english = false,
}: SplitResizeHandleProps) {
  const [dragging, setDragging] = useState(false);
  const ratioRef = useRef(ratio);
  ratioRef.current = ratio;

  const clampRatio = useCallback(
    (clientX: number): number => {
      const container = containerRef.current;
      if (!container) return ratioRef.current;
      const rect = container.getBoundingClientRect();
      if (rect.width <= 0) return ratioRef.current;
      const minRatio = Math.min(0.45, MIN_CHAT_PX / rect.width);
      const maxRatio = Math.max(minRatio, 1 - MIN_STUDY_PX / rect.width);
      const raw = (clientX - rect.left) / rect.width;
      return Math.max(minRatio, Math.min(maxRatio, raw));
    },
    [containerRef],
  );

  useEffect(() => {
    if (!dragging) return;
    const handleMove = (ev: PointerEvent) => {
      const next = clampRatio(ev.clientX);
      onRatioChange(next);
    };
    const handleUp = () => {
      setDragging(false);
      onDraggingChange?.(false);
      saveChatSplitRatio(ratioRef.current);
      document.body.style.userSelect = "";
      document.body.style.cursor = "";
    };
    document.body.style.userSelect = "none";
    document.body.style.cursor = "col-resize";
    window.addEventListener("pointermove", handleMove);
    window.addEventListener("pointerup", handleUp);
    window.addEventListener("pointercancel", handleUp);
    return () => {
      window.removeEventListener("pointermove", handleMove);
      window.removeEventListener("pointerup", handleUp);
      window.removeEventListener("pointercancel", handleUp);
      document.body.style.userSelect = "";
      document.body.style.cursor = "";
    };
  }, [clampRatio, dragging, onDraggingChange, onRatioChange]);

  const handleReset = () => {
    onRatioChange(DEFAULT_RATIO);
    saveChatSplitRatio(DEFAULT_RATIO);
  };

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={english ? "Resize chat and study pane" : "拖动调节对话与精读分屏宽度（双击恢复默认比例）"}
      aria-valuemin={28}
      aria-valuemax={65}
      aria-valuenow={Math.round(ratio * 100)}
      tabIndex={0}
      data-testid="study-split-resize-handle"
      className={`cp-study-splitter${dragging ? " is-dragging" : ""}`}
      title={english ? "Drag to resize · Double-click to reset" : "左右拖动调节宽度 · 双击恢复 42/58"}
      onPointerDown={(ev) => {
        if (ev.button !== 0) return;
        ev.preventDefault();
        setDragging(true);
        onDraggingChange?.(true);
      }}
      onDoubleClick={handleReset}
      onKeyDown={(ev) => {
        if (ev.key === "ArrowLeft") {
          ev.preventDefault();
          const next = Math.max(0.28, Number((ratio - 0.03).toFixed(3)));
          onRatioChange(next);
          saveChatSplitRatio(next);
        } else if (ev.key === "ArrowRight") {
          ev.preventDefault();
          const next = Math.min(0.62, Number((ratio + 0.03).toFixed(3)));
          onRatioChange(next);
          saveChatSplitRatio(next);
        } else if (ev.key === "Home" || ev.key === "Enter") {
          ev.preventDefault();
          handleReset();
        }
      }}
    >
      <span className="cp-study-splitter-grip" aria-hidden="true" />
    </div>
  );
}
