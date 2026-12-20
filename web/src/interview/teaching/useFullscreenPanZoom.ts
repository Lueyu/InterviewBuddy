import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
} from "react";
import {
  MAX_VIEWPORT_ZOOM,
  MIN_VIEWPORT_ZOOM,
  clamp,
  computeCenteredTransform,
  computeFitTransform,
  zoomAroundPoint,
  type ViewportTransform,
} from "./viewportMath";

const DRAG_THRESHOLD_PX = 5;

export function useFullscreenPanZoom(
  stageRef: RefObject<HTMLDivElement>,
  fullscreen: boolean,
  worldW: number,
  worldH: number,
) {
  const [isFitted, setIsFitted] = useState(true);
  const [isPanning, setIsPanning] = useState(false);
  const [vp, setVp] = useState<ViewportTransform>({ scale: 1, tx: 0, ty: 0 });
  const vpRef = useRef<ViewportTransform>(vp);
  useEffect(() => {
    vpRef.current = vp;
  }, [vp]);

  const pointersRef = useRef<Map<number, { x: number; y: number }>>(new Map());
  const dragRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    startTx: number;
    startTy: number;
    moved: boolean;
  } | null>(null);
  const pinchRef = useRef<{
    dist: number;
    midX: number;
    midY: number;
    startVp: ViewportTransform;
  } | null>(null);
  const suppressClickUntilRef = useRef(0);

  const fitToStage = useCallback(
    (w = worldW, h = worldH) => {
      const stage = stageRef.current;
      const stageW =
        stage && stage.clientWidth > 0
          ? stage.clientWidth
          : typeof window !== "undefined"
            ? window.innerWidth
            : 1200;
      const stageH =
        stage && stage.clientHeight > 0
          ? stage.clientHeight
          : typeof window !== "undefined"
            ? Math.max(360, window.innerHeight - 130)
            : 720;
      setVp(computeFitTransform(w, h, stageW, stageH));
      setIsFitted(true);
    },
    [stageRef, worldW, worldH],
  );

  const resetActualSize = useCallback(() => {
    const stage = stageRef.current;
    const stageW = stage && stage.clientWidth > 0 ? stage.clientWidth : 1200;
    const stageH = stage && stage.clientHeight > 0 ? stage.clientHeight : 720;
    setVp(computeCenteredTransform(worldW, worldH, stageW, stageH, 1));
    setIsFitted(false);
  }, [stageRef, worldW, worldH]);

  const zoomStageBy = useCallback(
    (factor: number) => {
      const stage = stageRef.current;
      const stageW = stage && stage.clientWidth > 0 ? stage.clientWidth : 1200;
      const stageH = stage && stage.clientHeight > 0 ? stage.clientHeight : 720;
      setVp((prev) => zoomAroundPoint(prev, prev.scale * factor, stageW / 2, stageH / 2));
      setIsFitted(false);
    },
    [stageRef],
  );

  const resetGestures = useCallback(() => {
    setIsPanning(false);
    pointersRef.current.clear();
    dragRef.current = null;
    pinchRef.current = null;
  }, []);

  // Auto-fit when opening fullscreen or when diagram dimensions change while fitted (e.g. LR <-> TB)
  useLayoutEffect(() => {
    if (!fullscreen) return;
    fitToStage(worldW, worldH);
    const raf =
      typeof requestAnimationFrame !== "undefined"
        ? requestAnimationFrame(() => fitToStage(worldW, worldH))
        : 0;
    return () => {
      if (raf && typeof cancelAnimationFrame !== "undefined") cancelAnimationFrame(raf);
    };
  }, [fullscreen, worldW, worldH, fitToStage]);

  // Keep fitted on viewport resize while in fit mode
  useEffect(() => {
    if (!fullscreen || !isFitted) return;
    const stage = stageRef.current;
    if (!stage || typeof ResizeObserver === "undefined") return;
    const obs = new ResizeObserver(() => fitToStage(worldW, worldH));
    obs.observe(stage);
    return () => obs.disconnect();
  }, [fullscreen, isFitted, stageRef, worldW, worldH, fitToStage]);

  // Non-passive cursor-anchored wheel zoom inside fullscreen stage
  useEffect(() => {
    if (!fullscreen) return;
    const stage = stageRef.current;
    if (!stage) return;
    const onWheel = (ev: WheelEvent) => {
      ev.preventDefault();
      const rect = stage.getBoundingClientRect();
      const px = ev.clientX - rect.left;
      const py = ev.clientY - rect.top;
      const sensitivity = ev.ctrlKey ? 0.01 : 0.0018;
      const factor = Math.exp(clamp(-ev.deltaY * sensitivity, -0.35, 0.35));
      setVp((prev) => zoomAroundPoint(prev, prev.scale * factor, px, py));
      setIsFitted(false);
    };
    stage.addEventListener("wheel", onWheel, { passive: false });
    return () => stage.removeEventListener("wheel", onWheel);
  }, [fullscreen, stageRef]);

  // Keyboard shortcuts while fullscreen lightbox is open
  useEffect(() => {
    if (!fullscreen || typeof window === "undefined") return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.target instanceof HTMLInputElement || ev.target instanceof HTMLTextAreaElement) return;
      if (ev.key === "+" || ev.key === "=") {
        ev.preventDefault();
        zoomStageBy(1.22);
      } else if (ev.key === "-" || ev.key === "_") {
        ev.preventDefault();
        zoomStageBy(1 / 1.22);
      } else if (ev.key === "0" || ev.key === "f" || ev.key === "F") {
        ev.preventDefault();
        fitToStage();
      } else if (ev.key === "1") {
        ev.preventDefault();
        resetActualSize();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [fullscreen, zoomStageBy, fitToStage, resetActualSize]);

  const handlePointerDown = (ev: ReactPointerEvent<HTMLDivElement>) => {
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    const stage = stageRef.current;
    if (!stage) return;
    const rect = stage.getBoundingClientRect();
    const pt = { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    pointersRef.current.set(ev.pointerId, pt);

    if (pointersRef.current.size === 1) {
      dragRef.current = {
        pointerId: ev.pointerId,
        startX: pt.x,
        startY: pt.y,
        startTx: vpRef.current.tx,
        startTy: vpRef.current.ty,
        moved: false,
      };
      pinchRef.current = null;
    } else if (pointersRef.current.size === 2) {
      const [a, b] = Array.from(pointersRef.current.values());
      const dist = Math.hypot(b.x - a.x, b.y - a.y);
      pinchRef.current = {
        dist: Math.max(10, dist),
        midX: (a.x + b.x) / 2,
        midY: (a.y + b.y) / 2,
        startVp: { ...vpRef.current },
      };
      dragRef.current = null;
      stage.setPointerCapture?.(ev.pointerId);
    }
  };

  const handlePointerMove = (ev: ReactPointerEvent<HTMLDivElement>) => {
    const stage = stageRef.current;
    if (!stage || !pointersRef.current.has(ev.pointerId)) return;
    const rect = stage.getBoundingClientRect();
    const pt = { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    pointersRef.current.set(ev.pointerId, pt);

    if (pointersRef.current.size === 2 && pinchRef.current) {
      const [a, b] = Array.from(pointersRef.current.values());
      const dist = Math.hypot(b.x - a.x, b.y - a.y);
      const midX = (a.x + b.x) / 2;
      const midY = (a.y + b.y) / 2;
      const ratio = dist / pinchRef.current.dist;
      const start = pinchRef.current.startVp;
      const nextScale = clamp(start.scale * ratio, MIN_VIEWPORT_ZOOM, MAX_VIEWPORT_ZOOM);
      const worldX = (pinchRef.current.midX - start.tx) / start.scale;
      const worldY = (pinchRef.current.midY - start.ty) / start.scale;
      setVp({
        scale: nextScale,
        tx: midX - worldX * nextScale,
        ty: midY - worldY * nextScale,
      });
      setIsFitted(false);
      return;
    }

    const drag = dragRef.current;
    if (drag && drag.pointerId === ev.pointerId) {
      const dx = pt.x - drag.startX;
      const dy = pt.y - drag.startY;
      if (!drag.moved && Math.hypot(dx, dy) > DRAG_THRESHOLD_PX) {
        drag.moved = true;
        setIsPanning(true);
        stage.setPointerCapture?.(ev.pointerId);
      }
      if (drag.moved) {
        setVp((prev) => ({ ...prev, tx: drag.startTx + dx, ty: drag.startTy + dy }));
        setIsFitted(false);
      }
    }
  };

  const handlePointerEnd = (ev: ReactPointerEvent<HTMLDivElement>) => {
    const stage = stageRef.current;
    pointersRef.current.delete(ev.pointerId);
    if (dragRef.current?.pointerId === ev.pointerId) {
      if (dragRef.current.moved) {
        suppressClickUntilRef.current = Date.now() + 240;
      }
      dragRef.current = null;
      setIsPanning(false);
    }
    if (pointersRef.current.size < 2) {
      pinchRef.current = null;
    }
    if (stage?.hasPointerCapture?.(ev.pointerId)) {
      stage.releasePointerCapture?.(ev.pointerId);
    }
  };

  const handleClickCapture = (ev: ReactMouseEvent<HTMLDivElement>) => {
    if (Date.now() < suppressClickUntilRef.current) {
      ev.stopPropagation();
      ev.preventDefault();
    }
  };

  return {
    vp,
    isFitted,
    isPanning,
    fitToStage,
    resetActualSize,
    zoomStageBy,
    resetGestures,
    stageHandlers: {
      onPointerDown: handlePointerDown,
      onPointerMove: handlePointerMove,
      onPointerUp: handlePointerEnd,
      onPointerCancel: handlePointerEnd,
      onClickCapture: handleClickCapture,
    },
  };
}
