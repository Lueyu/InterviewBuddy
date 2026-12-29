import { useLayoutEffect, useState, type RefObject } from "react";

export interface PopoverPlacement {
  placement: "top" | "bottom" | "floating";
  maxHeight: number;
}

const POPOVER_GAP_PX = 10; // matches bottom/top: calc(100% + 10px) in composerPopovers.css
const TOP_CLEARANCE_PX = 12; // breathing room below topbar / .ia-chat-main top edge
const BOTTOM_CLEARANCE_PX = 16;
const MAX_POPOVER_HEIGHT = 460;

const DEFAULT_PLACEMENT: PopoverPlacement = {
  placement: "top",
  maxHeight: 430,
};

/**
 * Anchors desktop/tablet composer popovers ABOVE the composer by default
 * (matching Antigravity / Claude ergonomics) while dynamically clamping
 * max-height to real viewport clearance (including the CSS anchor gap) so
 * centered empty-chat composers and short screens never clip under the topbar.
 * Flips downward or floats within viewport only when space above is critically small.
 */
export function usePopoverPlacement(
  open: boolean,
  anchorRef?: RefObject<HTMLElement | null>,
): PopoverPlacement {
  const [state, setState] = useState<PopoverPlacement>(DEFAULT_PLACEMENT);

  useLayoutEffect(() => {
    if (!open || typeof window === "undefined") {
      return;
    }

    const el = anchorRef?.current ?? null;
    const mainEl =
      el && typeof el.closest === "function" ? el.closest(".ia-chat-main") : null;

    const apply = (next: PopoverPlacement) => {
      setState((prev) =>
        prev.placement === next.placement && prev.maxHeight === next.maxHeight ? prev : next,
      );
    };

    const compute = () => {
      const vh = window.visualViewport?.height ?? window.innerHeight ?? 900;
      if (!el || typeof el.getBoundingClientRect !== "function") {
        apply({ placement: "top", maxHeight: Math.min(440, Math.max(220, Math.floor(vh * 0.56))) });
        return;
      }
      const rect = el.getBoundingClientRect();
      const mainRect = mainEl?.getBoundingClientRect?.();
      const topBoundary = Math.max(mainRect?.top ?? 52, 52) + TOP_CLEARANCE_PX;
      const bottomBoundary = Math.min(vh, mainRect?.bottom ?? vh);
      const availAbove = Math.floor(rect.top - POPOVER_GAP_PX - topBoundary);
      const availBelow = Math.floor(
        bottomBoundary - rect.bottom - POPOVER_GAP_PX - BOTTOM_CLEARANCE_PX,
      );

      if (availAbove >= 200) {
        apply({
          placement: "top",
          maxHeight: Math.min(MAX_POPOVER_HEIGHT, availAbove),
        });
      } else if (availBelow >= 200 && availBelow > availAbove + 30) {
        apply({
          placement: "bottom",
          maxHeight: Math.min(MAX_POPOVER_HEIGHT, availBelow),
        });
      } else if (Math.max(availAbove, availBelow) < 165) {
        apply({
          placement: "floating",
          maxHeight: Math.min(420, Math.max(180, vh - topBoundary - 14)),
        });
      } else if (availBelow > availAbove + 30) {
        apply({
          placement: "bottom",
          maxHeight: Math.min(MAX_POPOVER_HEIGHT, Math.max(165, availBelow)),
        });
      } else {
        apply({
          placement: "top",
          maxHeight: Math.min(MAX_POPOVER_HEIGHT, Math.max(165, availAbove)),
        });
      }
    };

    compute();
    const resizeObserver =
      el && typeof ResizeObserver !== "undefined" ? new ResizeObserver(compute) : null;
    if (resizeObserver && el) {
      resizeObserver.observe(el);
      if (mainEl) resizeObserver.observe(mainEl);
    }
    mainEl?.addEventListener?.("scroll", compute, { passive: true });
    if (typeof window.addEventListener === "function") {
      window.addEventListener("resize", compute);
    }
    window.visualViewport?.addEventListener?.("resize", compute);
    return () => {
      resizeObserver?.disconnect();
      mainEl?.removeEventListener?.("scroll", compute);
      if (typeof window === "undefined") return;
      window.removeEventListener?.("resize", compute);
      window.visualViewport?.removeEventListener?.("resize", compute);
    };
  }, [open, anchorRef]);

  return state;
}
