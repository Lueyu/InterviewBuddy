import { useLayoutEffect, useState, type RefObject } from "react";

export interface PopoverPlacement {
  placement: "top" | "bottom" | "floating";
  maxHeight: number;
}

const DEFAULT_PLACEMENT: PopoverPlacement = {
  placement: "top",
  maxHeight: 430,
};

/**
 * Anchors desktop/tablet composer popovers ABOVE the composer by default
 * (matching Antigravity / Claude ergonomics) while dynamically clamping
 * max-height to real viewport clearance so short screens never clip under
 * the topbar. Flips downward or floats within viewport only on extreme short
 * windows where space above is critically small.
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

    const compute = () => {
      const el = anchorRef?.current;
      const vh = window.visualViewport?.height ?? window.innerHeight ?? 900;
      if (!el || typeof el.getBoundingClientRect !== "function") {
        setState({ placement: "top", maxHeight: Math.min(440, Math.max(220, Math.floor(vh * 0.56))) });
        return;
      }
      const rect = el.getBoundingClientRect();
      const mainRect = typeof el.closest === "function"
        ? el.closest(".ia-chat-main")?.getBoundingClientRect?.()
        : undefined;
      const topBoundary = Math.max((mainRect?.top ?? 52) + 4, 56);
      const availAbove = Math.floor(rect.top - topBoundary);
      const availBelow = Math.floor(vh - rect.bottom - 16);

      if (availAbove >= 200) {
        setState({
          placement: "top",
          maxHeight: Math.min(460, availAbove),
        });
      } else if (availBelow >= 200 && availBelow > availAbove + 30) {
        setState({
          placement: "bottom",
          maxHeight: Math.min(460, availBelow),
        });
      } else if (Math.max(availAbove, availBelow) < 165) {
        setState({
          placement: "floating",
          maxHeight: Math.min(420, Math.max(180, vh - topBoundary - 14)),
        });
      } else if (availBelow > availAbove + 30) {
        setState({
          placement: "bottom",
          maxHeight: Math.min(460, Math.max(165, availBelow)),
        });
      } else {
        setState({
          placement: "top",
          maxHeight: Math.min(460, Math.max(165, availAbove)),
        });
      }
    };

    compute();
    if (typeof window.addEventListener !== "function") return;
    window.addEventListener("resize", compute);
    window.visualViewport?.addEventListener?.("resize", compute);
    return () => {
      if (typeof window === "undefined") return;
      window.removeEventListener?.("resize", compute);
      window.visualViewport?.removeEventListener?.("resize", compute);
    };
  }, [open, anchorRef]);

  return state;
}
