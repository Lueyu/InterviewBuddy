import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

export interface SwipeCardDeckProps {
  /** Total number of cards in the horizontal snap carousel. */
  count: number;
  /** Optional left section heading above the carousel. */
  heading?: ReactNode;
  /** Optional right accessory (defaults to mono `01 / 0N` counter). */
  headerRight?: ReactNode;
  /** Show clickable pill dot indicators under the deck (default true when count > 1). */
  showDots?: boolean;
  /** Accessible label for the carousel region. */
  ariaLabel: string;
  /** Optional data-testid for the carousel container. */
  testId?: string;
  /** Optional extra CSS class on the root container. */
  className?: string;
  /** Callback when active snapped card index changes. */
  onIndexChange?: (index: number) => void;
  children: ReactNode;
}

function padTwo(n: number): string {
  return String(n).padStart(2, "0");
}

/**
 * Zero-dependency mobile swipeable card deck using native CSS scroll-snap
 * with right-edge next-card peek and live tabular index tracking.
 */
export function SwipeCardDeck({
  count,
  heading,
  headerRight,
  showDots = true,
  ariaLabel,
  testId,
  className = "",
  onIndexChange,
  children,
}: SwipeCardDeckProps) {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const [activeIndex, setActiveIndex] = useState(0);

  useEffect(() => {
    setActiveIndex((prev) => (count > 0 ? Math.min(prev, count - 1) : 0));
  }, [count]);

  const syncIndexFromScroll = useCallback(() => {
    const track = trackRef.current;
    if (!track || count <= 1) return;
    const items = track.children;
    if (!items.length) return;
    const firstItem = items[0] as HTMLElement;
    const firstLeft = firstItem.offsetLeft;
    const maxScroll = Math.max(0, track.scrollWidth - track.clientWidth);
    let bestIdx = 0;
    if (maxScroll > 0 && track.scrollLeft >= maxScroll - 8) {
      bestIdx = count - 1;
    } else {
      let bestDist = Infinity;
      for (let i = 0; i < items.length; i += 1) {
        const el = items[i] as HTMLElement;
        const itemLeft = el.offsetLeft - firstLeft;
        const dist = Math.abs(itemLeft - track.scrollLeft);
        if (dist < bestDist) {
          bestDist = dist;
          bestIdx = i;
        }
      }
    }
    const clamped = Math.max(0, Math.min(count - 1, bestIdx));
    setActiveIndex((prev) => {
      if (prev !== clamped) onIndexChange?.(clamped);
      return clamped;
    });
  }, [count, onIndexChange]);

  useEffect(() => {
    const track = trackRef.current;
    if (!track || typeof track.addEventListener !== "function") return;
    const onScrollEnd = () => syncIndexFromScroll();
    track.addEventListener("scrollend", onScrollEnd);
    return () => track.removeEventListener("scrollend", onScrollEnd);
  }, [syncIndexFromScroll]);

  const scrollToIndex = useCallback(
    (index: number) => {
      const track = trackRef.current;
      const clamped = Math.max(0, Math.min(count - 1, index));
      setActiveIndex(clamped);
      onIndexChange?.(clamped);
      const firstItem = track?.children?.[0] as HTMLElement | undefined;
      const target = track?.children?.[clamped] as HTMLElement | undefined;
      if (track && target && firstItem) {
        const left = Math.max(0, target.offsetLeft - firstItem.offsetLeft);
        if (typeof track.scrollTo === "function") {
          const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
          track.scrollTo({ left, behavior: reduce ? "instant" : "smooth" });
        } else {
          track.scrollLeft = left;
        }
      }
    },
    [count, onIndexChange],
  );

  const counterText = count > 0 ? `${padTwo(activeIndex + 1)} / ${padTwo(count)}` : "00 / 00";

  return (
    <section
      className={`cp-m-swipe-deck${className ? ` ${className}` : ""}`}
      aria-label={ariaLabel}
      data-testid={testId}
      data-active-index={activeIndex}
    >
      {(heading || headerRight !== null) && (
        <div className="cp-m-swipe-deck-head">
          <div className="cp-m-swipe-deck-title">{heading}</div>
          <div className="cp-m-swipe-deck-right">
            {headerRight !== undefined ? (
              headerRight
            ) : count > 1 ? (
              <span className="cp-m-swipe-counter cp-tabular" data-testid={testId ? `${testId}-counter` : undefined}>
                {counterText}
              </span>
            ) : null}
          </div>
        </div>
      )}

      <div
        ref={trackRef}
        className={`cp-m-swipe-track${count <= 1 ? " is-single" : ""}`}
        onScroll={syncIndexFromScroll}
      >
        {children}
      </div>

      {showDots && count > 1 && (
        <div className="cp-m-swipe-dots" role="tablist" aria-label={ariaLabel}>
          {Array.from({ length: count }, (_, idx) => {
            const active = idx === activeIndex;
            return (
              <button
                key={idx}
                type="button"
                role="tab"
                aria-selected={active}
                aria-label={`${idx + 1} / ${count}`}
                className={`cp-m-swipe-dot${active ? " is-active" : ""}`}
                onClick={() => scrollToIndex(idx)}
              />
            );
          })}
        </div>
      )}
    </section>
  );
}
