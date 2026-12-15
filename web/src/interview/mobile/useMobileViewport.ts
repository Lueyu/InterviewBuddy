import { useEffect, useState } from "react";

export const MOBILE_VIEWPORT_QUERY =
  "(max-width: 768px), (pointer: coarse) and (max-width: 1120px) and (max-height: 500px)";

function matchesMobileViewport(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return Boolean(window.matchMedia(MOBILE_VIEWPORT_QUERY).matches);
}

/**
 * Match narrow screens and short landscape touch screens, including rotation.
 * Safely defaults to false in SSR and desktop unit-test harnesses.
 */
export function useIsMobile(): boolean {
  const [mobile, setMobile] = useState<boolean>(matchesMobileViewport);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const mq = window.matchMedia(MOBILE_VIEWPORT_QUERY);
    setMobile(Boolean(mq.matches));
    const onChange = (event?: MediaQueryListEvent) => {
      setMobile(Boolean(event ? event.matches : mq.matches));
    };
    mq.addEventListener?.("change", onChange);
    return () => mq.removeEventListener?.("change", onChange);
  }, []);

  return mobile;
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!target || typeof target !== "object") return false;
  const el = target as { tagName?: string; type?: string; isContentEditable?: boolean };
  if (el.isContentEditable) return true;
  const tag = (el.tagName || "").toUpperCase();
  if (tag === "TEXTAREA") return true;
  if (tag === "INPUT") {
    const kind = (el.type || "text").toLowerCase();
    return !["checkbox", "radio", "range", "button", "submit", "reset", "file", "hidden", "color"].includes(kind);
  }
  return false;
}

/** The visual viewport can shrink independently of the layout viewport on a phone. */
export function useMobileKeyboardOpen(
  enabled: boolean,
  { revealField = false, stickyHeader }: { revealField?: boolean; stickyHeader?: string } = {},
): boolean {
  const [keyboardOpen, setKeyboardOpen] = useState(false);

  useEffect(() => {
    if (typeof document === "undefined" || !document.documentElement || !enabled) {
      setKeyboardOpen(false);
      return;
    }
    const root = document.documentElement;
    const visual = window.visualViewport;
    let width = window.innerWidth;
    let restingHeight = window.innerHeight;
    let wasOpen = false;
    let disposed = false;

    const reset = () => {
      delete root.dataset.cpMobileKeyboard;
      root.style?.removeProperty?.("--cp-visual-height");
      root.style?.removeProperty?.("--cp-visual-top");
    };
    const measure = (event?: Event) => {
      if (disposed) return;
      const focused = isEditableTarget(document.activeElement);
      // Rebase on rotation. A portrait maximum would leave the navigation hidden in landscape.
      if (width !== window.innerWidth || (!focused && !wasOpen)) {
        width = window.innerWidth;
        restingHeight = window.innerHeight;
      }
      restingHeight = Math.max(restingHeight, window.innerHeight);
      const height = visual?.height ?? window.innerHeight;
      // Blur can precede pointerup. Restoring a sticky footer at that point
      // can intercept the click intended for the button next to the field.
      const open = visual
        ? (focused || wasOpen) && visual.scale === 1 && restingHeight - height > 100
        : focused;
      wasOpen = open;
      setKeyboardOpen(open);
      if (!open) {
        reset();
        return;
      }
      root.dataset.cpMobileKeyboard = "open";
      root.style?.setProperty?.("--cp-visual-height", String(height) + "px");
      const top = visual?.offsetTop ?? 0;
      root.style?.setProperty?.("--cp-visual-top", String(top) + "px");
      // Only assist focus/keyboard changes. A scroll back to the prompt must stay put.
      if (!focused || !revealField || (event?.type !== "resize" && event?.type !== "focusin")) return;
      const box = document.activeElement?.getBoundingClientRect?.();
      if (!box || box.height === 0) return;
      const header = stickyHeader && document.querySelector(stickyHeader);
      const start = Math.max(top, header ? header.getBoundingClientRect().bottom : 0) + 12;
      const end = top + height - 12;
      const delta = Math.min(box.top - start, Math.max(0, box.bottom - end));
      if (delta) window.scrollBy({ top: delta, behavior: "instant" });
    };
    const afterBlur = () => queueMicrotask(measure);

    measure();
    document.addEventListener?.("focusin", measure);
    document.addEventListener?.("focusout", afterBlur);
    window.addEventListener?.("resize", measure);
    visual?.addEventListener?.("resize", measure);
    visual?.addEventListener?.("scroll", measure);
    return () => {
      disposed = true;
      document.removeEventListener?.("focusin", measure);
      document.removeEventListener?.("focusout", afterBlur);
      window.removeEventListener?.("resize", measure);
      visual?.removeEventListener?.("resize", measure);
      visual?.removeEventListener?.("scroll", measure);
      reset();
    };
  }, [enabled, revealField, stickyHeader]);

  return keyboardOpen;
}
