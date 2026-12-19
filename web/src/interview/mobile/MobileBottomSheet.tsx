import { useEffect, useRef, useState, type ReactNode, type TouchEvent } from "react";
import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { useDialogFocusTrap } from "../kit/useDialogFocusTrap";

export interface MobileBottomSheetProps {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  ariaLabel?: string;
  testId?: string;
  fullHeight?: boolean;
  headerActions?: ReactNode;
  footer?: ReactNode;
  children: ReactNode;
  className?: string;
  closeLabel?: string;
}

const DISMISS_DRAG_PX = 76;

/**
 * Native-feel mobile bottom sheet with grabber handle, touch swipe-down dismiss,
 * backdrop click dismissal, accessible focus trap, Escape key handling, and iOS safe-area bottom inset.
 */
export function MobileBottomSheet({
  open,
  onClose,
  title,
  subtitle,
  ariaLabel,
  testId,
  fullHeight = false,
  headerActions,
  footer,
  children,
  className = "",
  closeLabel,
}: MobileBottomSheetProps) {
  const english = useLocale() === "en";
  const resolvedCloseLabel = closeLabel ?? (english ? "Close panel" : "关闭面板");
  const [dragOffset, setDragOffset] = useState(0);
  const startYRef = useRef<number | null>(null);
  const backdropDownRef = useRef(false);
  const sheetRef = useRef<HTMLElement | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);

  useDialogFocusTrap({
    open,
    containerRef: sheetRef,
    initialFocusRef: closeBtnRef,
    onClose,
  });

  useEffect(() => {
    if (!open) {
      setDragOffset(0);
    }
  }, [open]);

  if (!open) return null;

  function onHandleTouchStart(event: TouchEvent) {
    const touch = event.touches?.[0];
    if (!touch) return;
    startYRef.current = touch.clientY;
    setDragOffset(0);
  }

  function onHandleTouchMove(event: TouchEvent) {
    if (startYRef.current == null) return;
    const touch = event.touches?.[0];
    if (!touch) return;
    const delta = Math.max(0, touch.clientY - startYRef.current);
    setDragOffset(delta);
  }

  function onHandleTouchEnd() {
    if (dragOffset >= DISMISS_DRAG_PX) {
      setDragOffset(0);
      startYRef.current = null;
      onClose();
      return;
    }
    setDragOffset(0);
    startYRef.current = null;
  }

  const sheetDragging = dragOffset > 0;

  return (
    <div
      className={`cp-m-sheet-backdrop${fullHeight ? " is-full" : ""}`}
      data-testid={testId ? `${testId}-backdrop` : undefined}
      onMouseDown={(event) => {
        backdropDownRef.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        const shouldClose = backdropDownRef.current && event.target === event.currentTarget;
        backdropDownRef.current = false;
        if (shouldClose) onClose();
      }}
    >
      <section
        ref={sheetRef}
        tabIndex={-1}
        className={`cp-m-sheet${fullHeight ? " is-full" : ""}${sheetDragging ? " is-dragging" : ""}${className ? ` ${className}` : ""}`}
        role="dialog"
        aria-modal="true"
        aria-label={ariaLabel || title}
        data-testid={testId}
        data-drag-offset={sheetDragging ? Math.round(dragOffset) : undefined}
        style={
          sheetDragging
            ? { transform: `translateY(${Math.round(dragOffset)}px)`, transition: "none" }
            : undefined
        }
        onClick={(event) => event.stopPropagation()}
      >
        <div
          className="cp-m-sheet-handle-zone"
          onTouchStart={onHandleTouchStart}
          onTouchMove={onHandleTouchMove}
          onTouchEnd={onHandleTouchEnd}
        >
          <span className="cp-m-sheet-grabber" aria-hidden="true" />
        </div>

        <header className="cp-m-sheet-head">
          <div className="cp-m-sheet-titles">
            <h2>{title}</h2>
            {subtitle ? <p>{subtitle}</p> : null}
          </div>
          <div className="cp-m-sheet-head-actions">
            {headerActions}
            <button
              ref={closeBtnRef}
              type="button"
              className="cp-m-sheet-close"
              aria-label={resolvedCloseLabel}
              onClick={onClose}
            >
              <Icon name="close" size={19} />
            </button>
          </div>
        </header>

        <div className="cp-m-sheet-body">{children}</div>

        {footer ? <footer className="cp-m-sheet-foot">{footer}</footer> : null}
      </section>
    </div>
  );
}
