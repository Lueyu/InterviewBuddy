import { useEffect, useRef, useState } from "react";
import type { StudyCodeRef } from "../../api/curriculum";

export interface SelectionAskEvent {
  quotedText: string;
  sectionId?: string | null;
  messageId?: number | null;
  messageRole?: "user" | "assistant" | null;
  codeRef?: StudyCodeRef | null;
  action: "ask_excerpt" | "explain_with_live_source";
}

interface SelectionAskPopoverProps {
  containerRef: React.RefObject<HTMLElement | null>;
  repoScanAllowed: boolean;
  liveDeviceOnline: boolean;
  cloudSourceAllowed: boolean;
  onAsk: (payload: SelectionAskEvent) => void;
  english?: boolean;
  primaryLabel?: string;
  excludeSelector?: string;
  requireMessageAnchor?: boolean;
}

interface FloatingSelection {
  text: string;
  x: number;
  y: number;
  sectionId: string | null;
  messageId: number | null;
  messageRole: "user" | "assistant" | null;
  codeRef: StudyCodeRef | null;
}

function findEnclosingAttr(node: Node | null, attr: string): string | null {
  let cur: HTMLElement | null =
    node instanceof HTMLElement ? node : node?.parentElement ?? null;
  while (cur) {
    const val = cur.getAttribute(attr);
    if (val) return val;
    cur = cur.parentElement;
  }
  return null;
}

export function SelectionAskPopover({
  containerRef,
  repoScanAllowed,
  liveDeviceOnline,
  cloudSourceAllowed,
  onAsk,
  english = false,
  primaryLabel,
  excludeSelector,
  requireMessageAnchor = false,
}: SelectionAskPopoverProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const [selection, setSelection] = useState<FloatingSelection | null>(null);
  const popoverPressingRef = useRef(false);
  const clearTimerRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    if (
      typeof document === "undefined" ||
      typeof window === "undefined" ||
      typeof document.addEventListener !== "function" ||
      typeof document.removeEventListener !== "function"
    ) {
      return;
    }
    const updateSelection = () => {
      if (popoverPressingRef.current) return;
      const box = containerRef.current;
      const sel = window.getSelection();
      if (!box || !sel || sel.isCollapsed || sel.rangeCount === 0) {
        setSelection(null);
        return;
      }
      const text = sel.toString().trim();
      if (text.length < 2) {
        setSelection(null);
        return;
      }
      const range = sel.getRangeAt(0);
      if (!box.contains(range.commonAncestorContainer)) {
        setSelection(null);
        return;
      }
      if (excludeSelector) {
        const startEl =
          range.startContainer instanceof HTMLElement
            ? range.startContainer
            : range.startContainer.parentElement;
        const endEl =
          range.endContainer instanceof HTMLElement
            ? range.endContainer
            : range.endContainer.parentElement;
        if (startEl?.closest?.(excludeSelector) || endEl?.closest?.(excludeSelector)) {
          setSelection(null);
          return;
        }
      }
      const rawMessageId = findEnclosingAttr(range.commonAncestorContainer, "data-message-id")
        ?? findEnclosingAttr(range.startContainer, "data-message-id");
      const parsedMessageId = rawMessageId ? Number(rawMessageId) : NaN;
      const messageId = Number.isInteger(parsedMessageId) && parsedMessageId > 0 ? parsedMessageId : null;
      const rawMessageRole = findEnclosingAttr(range.commonAncestorContainer, "data-message-role")
        ?? findEnclosingAttr(range.startContainer, "data-message-role");
      const messageRole = rawMessageRole === "user" || rawMessageRole === "assistant" ? rawMessageRole : null;
      if (requireMessageAnchor && messageId === null) {
        setSelection(null);
        return;
      }
      const rect = range.getBoundingClientRect();
      const boxRect = box.getBoundingClientRect();
      if (rect.width === 0 && rect.height === 0) {
        setSelection(null);
        return;
      }
      const rawCodeRef = findEnclosingAttr(range.commonAncestorContainer, "data-code-ref");
      let codeRef: StudyCodeRef | null = null;
      if (rawCodeRef) {
        try {
          const parsed = JSON.parse(rawCodeRef) as StudyCodeRef;
          if (parsed && typeof parsed.path === "string") codeRef = parsed;
        } catch {
          codeRef = null;
        }
      }
      const sectionId = findEnclosingAttr(range.commonAncestorContainer, "data-section");
      const isTouchPointer =
        typeof window !== "undefined" &&
        typeof window.matchMedia === "function" &&
        window.matchMedia("(pointer: coarse)").matches;
      const halfMargin = Math.min(110, Math.max(72, boxRect.width * 0.32));
      const relX = Math.max(
        halfMargin,
        Math.min(boxRect.width - halfMargin, rect.left - boxRect.left + rect.width / 2),
      );
      const relY = isTouchPointer
        ? Math.max(10, rect.bottom - boxRect.top + box.scrollTop + 10)
        : Math.max(10, rect.top - boxRect.top + box.scrollTop - 44);
      setSelection({
        text: text.slice(0, 900),
        x: relX,
        y: relY,
        sectionId,
        messageId,
        messageRole,
        codeRef,
      });
    };

    let selTimer: number | null = null;
    let releaseTimer: number | null = null;
    const clearPending = () => {
      if (selTimer !== null) {
        window.clearTimeout(selTimer);
        selTimer = null;
      }
    };
    const clearRelease = () => {
      if (releaseTimer !== null) {
        window.clearTimeout(releaseTimer);
        releaseTimer = null;
      }
    };
    const resetPopoverPress = () => {
      clearRelease();
      popoverPressingRef.current = false;
    };
    clearTimerRef.current = clearPending;
    const scheduleUpdate = (delay: number) => {
      clearPending();
      selTimer = window.setTimeout(() => {
        selTimer = null;
        updateSelection();
      }, delay);
    };
    const isRelevantTarget = (target: EventTarget | null) => {
      const el = target as Node | null;
      const box = containerRef.current;
      if (!el || !box) return false;
      return box.contains(el);
    };
    const handleMouseUp = (ev: MouseEvent) => {
      if (isRelevantTarget(ev.target)) scheduleUpdate(10);
    };
    const handleTouchEnd = (ev: TouchEvent) => {
      if (popoverPressingRef.current) return;
      if (isRelevantTarget(ev.target)) scheduleUpdate(120);
    };
    const handleSelectionChange = () => {
      if (popoverPressingRef.current) return;
      scheduleUpdate(140);
    };
    const handleKeyUp = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        clearPending();
        resetPopoverPress();
        setSelection(null);
        return;
      }
      if (ev.shiftKey) updateSelection();
    };
    const handlePointerDown = (ev: PointerEvent) => {
      const target = ev.target as HTMLElement | null;
      if (target?.closest?.("[data-testid='selection-ask-popover']")) {
        clearPending();
        clearRelease();
        return;
      }
      clearPending();
      resetPopoverPress();
      setSelection(null);
    };
    const handlePointerUp = () => {
      if (!popoverPressingRef.current) return;
      clearRelease();
      releaseTimer = window.setTimeout(() => {
        releaseTimer = null;
        popoverPressingRef.current = false;
      }, 180);
    };
    const handlePointerCancel = () => {
      resetPopoverPress();
    };

    document.addEventListener("mouseup", handleMouseUp);
    document.addEventListener("touchend", handleTouchEnd, { passive: true });
    document.addEventListener("selectionchange", handleSelectionChange);
    document.addEventListener("keyup", handleKeyUp);
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("pointerup", handlePointerUp);
    document.addEventListener("pointercancel", handlePointerCancel);
    document.addEventListener("touchcancel", handlePointerCancel);
    return () => {
      clearPending();
      resetPopoverPress();
      clearTimerRef.current = null;
      document.removeEventListener("mouseup", handleMouseUp);
      document.removeEventListener("touchend", handleTouchEnd);
      document.removeEventListener("selectionchange", handleSelectionChange);
      document.removeEventListener("keyup", handleKeyUp);
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("pointerup", handlePointerUp);
      document.removeEventListener("pointercancel", handlePointerCancel);
      document.removeEventListener("touchcancel", handlePointerCancel);
    };
  }, [containerRef, excludeSelector, requireMessageAnchor]);

  if (!selection) return null;

  const canReadLive = Boolean(selection.codeRef && repoScanAllowed && liveDeviceOnline && cloudSourceAllowed);
  const liveDisabledTip = !liveDeviceOnline
    ? copy("本地电脑未连接，将先基于讲义片段讲解", "Local computer offline; using lesson excerpt")
    : !cloudSourceAllowed
      ? copy("请在「设置 → 设备与隐私」开启本机源码联动", "Enable cloud source transfer in Settings → Devices")
      : "";

  const fire = (action: "ask_excerpt" | "explain_with_live_source") => {
    popoverPressingRef.current = false;
    clearTimerRef.current?.();
    onAsk({
      quotedText: selection.text,
      sectionId: selection.sectionId,
      messageId: selection.messageId,
      messageRole: selection.messageRole,
      codeRef: selection.codeRef,
      action,
    });
    window.getSelection()?.removeAllRanges();
    setSelection(null);
  };

  return (
    <div
      className="cp-sel-popover"
      data-testid="selection-ask-popover"
      role="toolbar"
      aria-label={copy("划词提问操作", "Ask about selection")}
      style={{ left: `${selection.x}px`, top: `${selection.y}px` }}
      onTouchStart={() => {
        popoverPressingRef.current = true;
        clearTimerRef.current?.();
      }}
      onPointerDown={(ev) => {
        popoverPressingRef.current = true;
        clearTimerRef.current?.();
        ev.preventDefault();
      }}
    >
      <button
        type="button"
        className="cp-sel-btn is-primary"
        data-testid="selection-ask-excerpt-btn"
        onClick={() => fire("ask_excerpt")}
      >
        {primaryLabel || copy("问这段", "Ask this")}
      </button>
      {selection.codeRef && repoScanAllowed ? (
        <button
          type="button"
          className="cp-sel-btn"
          data-testid="selection-ask-live-btn"
          disabled={!canReadLive}
          title={liveDisabledTip || copy("读取本机最新源码对照讲解", "Verify against live local source")}
          onClick={() => fire("explain_with_live_source")}
        >
          {copy("读本机源码讲透", "Read live source")}
        </button>
      ) : null}
    </div>
  );
}
