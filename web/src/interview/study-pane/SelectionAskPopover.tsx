import { useEffect, useState } from "react";
import type { StudyCodeRef } from "../../api/curriculum";

export interface SelectionAskEvent {
  quotedText: string;
  sectionId?: string | null;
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
}

interface FloatingSelection {
  text: string;
  x: number;
  y: number;
  sectionId: string | null;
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
}: SelectionAskPopoverProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const [selection, setSelection] = useState<FloatingSelection | null>(null);

  useEffect(() => {
    const updateSelection = () => {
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
      const relX = Math.max(96, Math.min(boxRect.width - 96, rect.left - boxRect.left + rect.width / 2));
      const relY = Math.max(10, rect.top - boxRect.top + box.scrollTop - 44);
      setSelection({
        text: text.slice(0, 900),
        x: relX,
        y: relY,
        sectionId,
        codeRef,
      });
    };

    const handleMouseUp = () => {
      window.setTimeout(updateSelection, 10);
    };
    const handleKeyUp = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setSelection(null);
        return;
      }
      if (ev.shiftKey) updateSelection();
    };
    const handlePointerDown = (ev: PointerEvent) => {
      const target = ev.target as HTMLElement | null;
      if (target?.closest?.("[data-testid='selection-ask-popover']")) return;
      setSelection(null);
    };

    document.addEventListener("mouseup", handleMouseUp);
    document.addEventListener("keyup", handleKeyUp);
    document.addEventListener("pointerdown", handlePointerDown);
    return () => {
      document.removeEventListener("mouseup", handleMouseUp);
      document.removeEventListener("keyup", handleKeyUp);
      document.removeEventListener("pointerdown", handlePointerDown);
    };
  }, [containerRef]);

  if (!selection) return null;

  const canReadLive = Boolean(selection.codeRef && repoScanAllowed && liveDeviceOnline && cloudSourceAllowed);
  const liveDisabledTip = !liveDeviceOnline
    ? copy("本机守护进程离线，将基于讲义切片讲解", "Local daemon offline; using lesson excerpt")
    : !cloudSourceAllowed
      ? copy("请在「设置 → 设备与隐私」开启本机源码联动", "Enable cloud source transfer in Settings → Devices")
      : "";

  const fire = (action: "ask_excerpt" | "explain_with_live_source") => {
    onAsk({
      quotedText: selection.text,
      sectionId: selection.sectionId,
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
      onMouseDown={(ev) => ev.preventDefault()}
    >
      <button
        type="button"
        className="cp-sel-btn is-primary"
        data-testid="selection-ask-excerpt-btn"
        onClick={() => fire("ask_excerpt")}
      >
        {copy("问这段", "Ask this")}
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
