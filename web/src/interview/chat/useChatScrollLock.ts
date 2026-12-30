import { useCallback, useEffect, useRef, type MutableRefObject, type TouchEvent, type UIEvent, type WheelEvent } from "react";
import { createSmoothAutoScroller, type SmoothAutoScroller } from "./smoothAutoScroll";

export interface UseChatScrollLockParams {
  scrollRef: MutableRefObject<HTMLDivElement | null>;
  stickToEndRef: MutableRefObject<boolean>;
  isMinimalEmpty: boolean;
  messagesLength: number;
  generatingId?: number;
  visiblePanelIntent?: string;
  visiblePanelFocus?: number;
  runRevision?: number;
  questionId?: number;
  report?: number;
}

export function useChatScrollLock({
  scrollRef,
  stickToEndRef,
  isMinimalEmpty,
  messagesLength,
  generatingId,
  visiblePanelIntent,
  visiblePanelFocus,
  runRevision,
  questionId,
  report,
}: UseChatScrollLockParams) {
  const contentRef = useRef<HTMLDivElement>(null);
  const autoScrollerRef = useRef<SmoothAutoScroller | null>(null);
  const lastScrollTopRef = useRef(0);
  const lastScrollHeightRef = useRef(0);
  const lastUpIntentMsRef = useRef(0);
  const touchStartYRef = useRef<number | null>(null);

  if (!autoScrollerRef.current) {
    autoScrollerRef.current = createSmoothAutoScroller({
      getElement: () => scrollRef.current,
      isPinned: () => stickToEndRef.current,
      onSync: (el) => {
        lastScrollTopRef.current = el.scrollTop;
        lastScrollHeightRef.current = el.scrollHeight;
      },
    });
  }

  const canNestedContainerScrollUp = useCallback(
    (target: EventTarget | null, boundary: HTMLElement): boolean => {
      let node: Element | null = target instanceof Element ? target : null;
      while (node && node !== boundary) {
        if (node.scrollHeight > node.clientHeight + 2 && node.scrollTop > 0) {
          const ov = typeof window !== "undefined" ? window.getComputedStyle(node).overflowY : "";
          if (ov === "auto" || ov === "scroll" || ov === "overlay") {
            return true;
          }
        }
        node = node.parentElement;
      }
      return false;
    },
    [],
  );

  useEffect(() => {
    const contentEl = contentRef.current;
    if (!contentEl || typeof ResizeObserver !== "function") return;
    const observer = new ResizeObserver(() => {
      if (stickToEndRef.current) {
        autoScrollerRef.current?.follow();
      }
    });
    observer.observe(contentEl);
    return () => {
      observer.disconnect();
      autoScrollerRef.current?.cancel();
    };
  }, [stickToEndRef]);

  useEffect(() => {
    const element = scrollRef.current;
    if (!element) return;
    if (isMinimalEmpty) {
      autoScrollerRef.current?.cancel();
      element.scrollTop = 0;
      lastScrollTopRef.current = 0;
      stickToEndRef.current = true;
    } else if (stickToEndRef.current) {
      autoScrollerRef.current?.snap();
    }
  }, [
    isMinimalEmpty,
    messagesLength,
    generatingId,
    visiblePanelIntent,
    visiblePanelFocus,
    runRevision,
    questionId,
    report,
    scrollRef,
    stickToEndRef,
  ]);

  const onWheel = useCallback(
    (event: WheelEvent<HTMLDivElement>) => {
      const el = event.currentTarget;
      if (
        event.deltaY < 0 &&
        el.scrollHeight > el.clientHeight + 2 &&
        !canNestedContainerScrollUp(event.target, el)
      ) {
        stickToEndRef.current = false;
        autoScrollerRef.current?.cancel();
        lastUpIntentMsRef.current =
          typeof performance !== "undefined" ? performance.now() : Date.now();
      }
    },
    [canNestedContainerScrollUp, stickToEndRef],
  );

  const onTouchStart = useCallback((event: TouchEvent<HTMLDivElement>) => {
    touchStartYRef.current = event.touches[0]?.clientY ?? null;
  }, []);

  const onTouchMove = useCallback(
    (event: TouchEvent<HTMLDivElement>) => {
      const el = event.currentTarget;
      const startY = touchStartYRef.current;
      const curY = event.touches[0]?.clientY;
      if (
        startY !== null &&
        curY !== undefined &&
        curY - startY > 6 &&
        el.scrollHeight > el.clientHeight + 2 &&
        !canNestedContainerScrollUp(event.target, el)
      ) {
        stickToEndRef.current = false;
        autoScrollerRef.current?.cancel();
        lastUpIntentMsRef.current =
          typeof performance !== "undefined" ? performance.now() : Date.now();
      }
    },
    [canNestedContainerScrollUp, stickToEndRef],
  );

  const onScroll = useCallback(
    (event: UIEvent<HTMLDivElement>) => {
      const element = event.currentTarget;
      const prevTop = lastScrollTopRef.current;
      const prevHeight = lastScrollHeightRef.current;
      const curTop = element.scrollTop;
      const curHeight = element.scrollHeight;
      lastScrollTopRef.current = curTop;
      lastScrollHeightRef.current = curHeight;
      const distFromBottom = curHeight - element.clientHeight - curTop;
      const heightShrank = prevHeight > 0 && curHeight < prevHeight - 2;
      const nowMs = typeof performance !== "undefined" ? performance.now() : Date.now();
      if (!heightShrank && curTop < prevTop - 2 && distFromBottom > 24) {
        stickToEndRef.current = false;
        autoScrollerRef.current?.cancel();
        lastUpIntentMsRef.current = nowMs;
      } else if (distFromBottom < 48 && nowMs - lastUpIntentMsRef.current > 160) {
        stickToEndRef.current = true;
      }
    },
    [stickToEndRef],
  );

  return {
    contentRef,
    scrollHandlers: {
      onWheel,
      onTouchStart,
      onTouchMove,
      onScroll,
    },
  };
}
