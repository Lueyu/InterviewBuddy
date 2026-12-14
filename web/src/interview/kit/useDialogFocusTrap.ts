import { useEffect, useLayoutEffect, useRef, type MutableRefObject, type RefObject } from "react";

export const DIALOG_FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

type Focusable = {
  focus: () => void;
  isConnected?: boolean;
};

function isFocusable(value: unknown): value is Focusable {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as Focusable).focus === "function"
  );
}

export interface UseDialogFocusTrapOptions {
  open: boolean;
  containerRef: RefObject<HTMLElement | null>;
  initialFocusRef?: RefObject<HTMLElement | null>;
  onClose: () => void;
  skipRestoreRef?: MutableRefObject<boolean>;
  fallbackRestoreRef?: RefObject<HTMLElement | null>;
  disabled?: boolean;
}

/**
 * Reusable accessible dialog/drawer focus trap with Tab/Shift+Tab cycling,
 * Escape dismissal, and safe previous-focus restoration on close (IB-33).
 */
export function useDialogFocusTrap({
  open,
  containerRef,
  initialFocusRef,
  onClose,
  skipRestoreRef,
  fallbackRestoreRef,
  disabled = false,
}: UseDialogFocusTrapOptions): void {
  const previousFocusRef = useRef<Focusable | null>(null);
  const wasOpenRef = useRef(false);

  useLayoutEffect(() => {
    if (open) {
      wasOpenRef.current = true;
      const focused = typeof document !== "undefined" ? document.activeElement : null;
      previousFocusRef.current = isFocusable(focused) ? focused : null;

      if (initialFocusRef?.current && typeof initialFocusRef.current.focus === "function") {
        initialFocusRef.current.focus();
        return;
      }
      const panel = containerRef.current;
      const focusables =
        panel && typeof panel.querySelectorAll === "function"
          ? Array.from(panel.querySelectorAll<HTMLElement>(DIALOG_FOCUSABLE_SELECTOR))
          : [];
      if (focusables.length > 0 && typeof focusables[0].focus === "function") {
        focusables[0].focus();
      } else if (panel && typeof panel.focus === "function") {
        panel.focus();
      }
      return;
    }

    if (wasOpenRef.current) {
      wasOpenRef.current = false;
      const previous = previousFocusRef.current;
      previousFocusRef.current = null;
      const skip = Boolean(skipRestoreRef?.current);
      if (skipRestoreRef) {
        skipRestoreRef.current = false;
      }
      if (skip) return;

      const otherModal =
        typeof document !== "undefined" && typeof document.querySelector === "function"
          ? document.querySelector('[role="dialog"][aria-modal="true"], dialog[open], .modal-mask')
          : null;
      const canRestore =
        !otherModal ||
        (previous != null &&
          typeof (otherModal as { contains?: (node: unknown) => boolean }).contains === "function" &&
          (otherModal as { contains: (node: unknown) => boolean }).contains(previous));

      if (!canRestore) return;
      if (previous && previous.isConnected !== false) {
        previous.focus();
      } else if (
        fallbackRestoreRef?.current &&
        typeof fallbackRestoreRef.current.focus === "function"
      ) {
        fallbackRestoreRef.current.focus();
      }
    }
  }, [open, containerRef, initialFocusRef, skipRestoreRef, fallbackRestoreRef]);

  useEffect(() => {
    if (
      !open ||
      disabled ||
      typeof window === "undefined" ||
      typeof window.addEventListener !== "function"
    ) {
      return;
    }

    function onWindowKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key === "Tab") {
        const panel = containerRef.current;
        if (!panel) return;
        const items =
          typeof panel.querySelectorAll === "function"
            ? Array.from(panel.querySelectorAll<HTMLElement>(DIALOG_FOCUSABLE_SELECTOR))
            : [];
        if (items.length === 0) {
          event.preventDefault();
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
          event.preventDefault();
          (event.shiftKey ? last : first).focus?.();
          return;
        }
        if (event.shiftKey) {
          if (active === first || active === panel) {
            event.preventDefault();
            last.focus?.();
          }
        } else if (active === last) {
          event.preventDefault();
          first.focus?.();
        }
      }
    }

    window.addEventListener("keydown", onWindowKeyDown);
    return () => window.removeEventListener("keydown", onWindowKeyDown);
  }, [open, disabled, containerRef, onClose]);
}
