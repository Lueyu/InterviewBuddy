import { useLayoutEffect, useRef, useState } from "react";
import { NavLink } from "react-router-dom";
import { useLocale } from "../../i18n";
import { SidebarBrushMark } from "../kit/ConsoleArtwork";
import { Icon } from "../kit/Icon";
import { matchSidebarDestinationIndex, SIDEBAR_NAV_DESTINATIONS } from "../routes";
import { useTaskCenter } from "../tasks/TaskCenterContext";

export const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export type Focusable = { focus: () => void; isConnected?: boolean };

export const RAIL_WIDTH_MIN = 196;
export const RAIL_WIDTH_MAX = 420;
export const RAIL_WIDTH_DEFAULT = 224;

export function clampRailWidth(raw: number): number {
  if (!Number.isFinite(raw)) return RAIL_WIDTH_DEFAULT;
  return Math.max(RAIL_WIDTH_MIN, Math.min(RAIL_WIDTH_MAX, Math.round(raw)));
}

export function readRailWidth(storageKey: string): number {
  try {
    const value = localStorage.getItem(storageKey);
    if (!value) return RAIL_WIDTH_DEFAULT;
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed > 0 ? clampRailWidth(parsed) : RAIL_WIDTH_DEFAULT;
  } catch {
    return RAIL_WIDTH_DEFAULT;
  }
}

export function isFocusable(value: unknown): value is Focusable {
  return (
    typeof value === "object" && value !== null && typeof (value as Focusable).focus === "function"
  );
}

export function readRailCollapsed(storageKey: string): boolean | null {
  try {
    const value = localStorage.getItem(storageKey);
    return value === "true" || value === "false" ? value === "true" : null;
  } catch {
    return null;
  }
}

export function matchDestinationIndex(pathname: string): number {
  return matchSidebarDestinationIndex(pathname);
}

interface SlidingSidebarNavProps {
  className: string;
  pathname: string;
  collapsed: boolean;
  canRepoScan?: boolean;
  tourId?: string;
  ariaLabel: string;
  label: (zh: string, en: string) => string;
  onNavigate?: () => void;
  onPrefetch?: (to: string) => void;
}

export function SlidingSidebarNav({
  className,
  pathname,
  collapsed,
  canRepoScan = true,
  tourId,
  ariaLabel,
  label,
  onNavigate,
  onPrefetch,
}: SlidingSidebarNavProps) {
  const linkRefs = useRef<Array<HTMLAnchorElement | null>>([]);
  const activeIndex = matchDestinationIndex(pathname);
  const [activeBar, setActiveBar] = useState<{ top: number; height: number }>(() => ({
    top: Math.max(0, activeIndex) * 44 + 10,
    height: 20,
  }));
  const [hoverPill, setHoverPill] = useState<{
    left: number;
    top: number;
    width: number;
    height: number;
    visible: boolean;
  }>({ left: 0, top: 0, width: 0, height: 40, visible: false });

  useLayoutEffect(() => {
    if (activeIndex < 0) return;
    const el = linkRefs.current[activeIndex];
    const measure = () => {
      const rowHeight = el?.offsetHeight || 40;
      const height = Math.max(16, Math.round(rowHeight / 2));
      const rowTop = el?.offsetHeight ? el.offsetTop : activeIndex * 44;
      const top = rowTop + Math.round((rowHeight - height) / 2);
      setActiveBar((prev) =>
        prev.top === top && prev.height === height ? prev : { top, height },
      );
    };
    measure();
    // Row labels can wrap temporarily while the rail expands, or after a font change.
    if (!el?.parentElement || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el.parentElement);
    return () => observer.disconnect();
  }, [activeIndex, collapsed]);

  function handleItemHover(
    index: number,
    target: Pick<HTMLElement, "offsetLeft" | "offsetTop" | "offsetWidth" | "offsetHeight"> | null,
  ) {
    if (index === activeIndex) {
      setHoverPill((prev) => (prev.visible ? { ...prev, visible: false } : prev));
      return;
    }
    const left = target && typeof target.offsetLeft === "number" ? target.offsetLeft : 0;
    const top =
      target && typeof target.offsetTop === "number" && target.offsetHeight > 0
        ? target.offsetTop
        : index * 44;
    const width =
      target && typeof target.offsetWidth === "number" && target.offsetWidth > 0
        ? target.offsetWidth
        : collapsed
          ? 40
          : 212;
    const height =
      target && typeof target.offsetHeight === "number" && target.offsetHeight > 0
        ? target.offsetHeight
        : 40;
    setHoverPill({ left, top, width, height, visible: true });
  }

  return (
    <nav
      className={className}
      data-tour-id={tourId}
      aria-label={ariaLabel}
      onMouseLeave={() => setHoverPill((prev) => (prev.visible ? { ...prev, visible: false } : prev))}
    >
      <span
        className="ia-nav-hover-pill"
        aria-hidden="true"
        data-visible={hoverPill.visible ? "true" : "false"}
        style={{
          transform: `translate3d(${hoverPill.left}px, ${hoverPill.top}px, 0)`,
          width: hoverPill.width > 0 ? `${hoverPill.width}px` : undefined,
          height: `${hoverPill.height}px`,
        }}
      />
      <span
        className="ia-nav-active-bar"
        data-brush-bar="true"
        aria-hidden="true"
        data-visible={activeIndex >= 0 ? "true" : "false"}
        data-active-index={activeIndex}
        style={{
          transform: `translate3d(0, ${activeBar.top}px, 0)`,
          height: `${activeBar.height}px`,
        }}
      >
        <SidebarBrushMark />
      </span>
      {SIDEBAR_NAV_DESTINATIONS.map((item, idx) => {
        const fullLabel =
          !canRepoScan && item.to === "/settings"
            ? label("设置", "Settings")
            : !canRepoScan && item.to === "/library"
              ? label("案例库与资料", "Case Library")
              : label(item.zh, item.en);
        const isMatched = idx === activeIndex;
        return (
          <NavLink
            key={item.to}
            ref={(node) => {
              linkRefs.current[idx] = node;
            }}
            to={item.to}
            className={({ isActive }) => (isActive || isMatched ? "active" : undefined)}
            data-testid={`hub-nav-${item.to.slice(1)}`}
            title={fullLabel}
            aria-label={fullLabel}
            onMouseEnter={(e) => {
              handleItemHover(idx, e.currentTarget);
              onPrefetch?.(item.to);
            }}
            onFocus={(e) => {
              handleItemHover(idx, e.currentTarget);
              onPrefetch?.(item.to);
            }}
            onTouchStart={() => onPrefetch?.(item.to)}
            onBlur={() =>
              setHoverPill((prev) => (prev.visible ? { ...prev, visible: false } : prev))
            }
            onClick={onNavigate}
          >
            <Icon name={item.icon} size={18} />
            {!collapsed && <span>{fullLabel}</span>}
          </NavLink>
        );
      })}
    </nav>
  );
}

export function TaskCenterTopbarButton({ onBeforeOpen }: { onBeforeOpen?: () => void }) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const { activeCount, unreadErrorCount, openDrawer } = useTaskCenter();

  const ariaLabel =
    activeCount > 0
      ? label(`任务与消息中心（${activeCount} 项进行中）`, `Task & Message Center (${activeCount} active)`)
      : unreadErrorCount > 0
        ? label(
            `任务与消息中心（${unreadErrorCount} 条未读报错）`,
            `Task & Message Center (${unreadErrorCount} unread errors)`,
          )
        : label("任务与消息中心", "Task & Message Center");

  return (
    <button
      type="button"
      className={`ia-task-center-trigger${activeCount > 0 ? " has-active" : ""}${unreadErrorCount > 0 ? " has-errors" : ""}`}
      data-testid="task-center-trigger"
      aria-label={ariaLabel}
      title={ariaLabel}
      onClick={() => {
        onBeforeOpen?.();
        openDrawer(
          unreadErrorCount > 0 && activeCount === 0
            ? "errors"
            : activeCount > 0
              ? "active"
              : "all",
        );
      }}
    >
      {activeCount > 0 ? (
        <span className="cp-pulse-dot is-running" aria-hidden="true" />
      ) : (
        <Icon name="layers" size={14} />
      )}
      <span className="ia-tc-trigger-label">{label("消息中心", "Tasks")}</span>
      {activeCount > 0 && <span className="ia-tc-badge is-active cp-tabular">{activeCount}</span>}
      {unreadErrorCount > 0 && (
        <span className="ia-tc-badge is-error cp-tabular">{unreadErrorCount}</span>
      )}
    </button>
  );
}
