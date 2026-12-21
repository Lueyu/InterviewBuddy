import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
} from "react";
import { triggerTactile } from "../kit/tactileFeedback";
import { useFullscreenPanZoom } from "./useFullscreenPanZoom";
import { MIN_VIEWPORT_ZOOM, clamp, computeInlineFitScale } from "./viewportMath";

interface VisualViewportRenderContext {
  isFullscreen: boolean;
  inlineScale: number;
}

interface VisualViewportFooterContext {
  isFullscreen: boolean;
  closeFullscreen: () => void;
}

interface VisualCanvasViewportProps {
  title: string;
  badge?: string;
  contentWidth: number;
  contentHeight: number;
  onInlineWidthChange?: (availableWidth: number) => void;
  onFullscreenChange?: (open: boolean) => void;
  toolbarMeta?: ReactNode;
  toolbarActions?: ReactNode;
  renderContent: (ctx: VisualViewportRenderContext) => ReactNode;
  renderFooter?: (ctx: VisualViewportFooterContext) => ReactNode;
  shellClassName?: string;
  testId?: string;
  fullscreenBtnTestId?: string;
  english?: boolean;
  scaleMode?: "svg-prop" | "css-transform";
  inlineMinScale?: number;
}

const WORLD_PADDING_PX = 18;

function ExpandGlyph() {
  return (
    <svg width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M6 2.5H2.5V6M10 2.5H13.5V6M6 13.5H2.5V10M10 13.5H13.5V10"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function isInteractiveTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  return Boolean(
    target.closest('button, a, input, select, textarea, [role="button"], [role="switch"]'),
  );
}

export function VisualCanvasViewport({
  title,
  badge,
  contentWidth,
  contentHeight,
  onInlineWidthChange,
  onFullscreenChange,
  toolbarMeta,
  toolbarActions,
  renderContent,
  renderFooter,
  shellClassName = "cp-tb-dagre-shell",
  testId,
  fullscreenBtnTestId,
  english = false,
  scaleMode = "svg-prop",
  inlineMinScale,
}: VisualCanvasViewportProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const inlineStageRef = useRef<HTMLDivElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const expandBtnRef = useRef<HTMLButtonElement>(null);

  const safeW = Number.isFinite(contentWidth) && contentWidth > 0 ? contentWidth : 640;
  const safeH = Number.isFinite(contentHeight) && contentHeight > 0 ? contentHeight : 280;
  const worldW = safeW + WORLD_PADDING_PX * 2;
  const worldH = safeH + WORLD_PADDING_PX * 2;

  const [measuredInlineW, setMeasuredInlineW] = useState<number | null>(null);
  const [inlineMode, setInlineMode] = useState<"fit" | "manual">("fit");
  const [manualInlineZoom, setManualInlineZoom] = useState(1);
  const [fullscreen, setFullscreen] = useState(false);
  const [nativeFs, setNativeFs] = useState(false);

  const onInlineWidthChangeRef = useRef(onInlineWidthChange);
  const fullscreenRef = useRef(fullscreen);
  useLayoutEffect(() => {
    onInlineWidthChangeRef.current = onInlineWidthChange;
  }, [onInlineWidthChange]);
  useLayoutEffect(() => {
    fullscreenRef.current = fullscreen;
  }, [fullscreen]);

  // Open <dialog> top-layer BEFORE useFullscreenPanZoom measures stage dimensions
  useLayoutEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (fullscreen && !dlg.open) {
      dlg.showModal?.();
    } else if (!fullscreen && dlg.open) {
      dlg.close?.();
    }
  }, [fullscreen]);

  useLayoutEffect(() => {
    const box = inlineStageRef.current;
    if (!box) return;
    const measure = () => {
      const w = box.clientWidth;
      if (!Number.isFinite(w) || w <= 0) return;
      let padX = 16;
      if (typeof window !== "undefined" && typeof Element !== "undefined" && box instanceof Element) {
        const cs = window.getComputedStyle(box);
        const pl = Number.parseFloat(cs.paddingLeft) || 0;
        const pr = Number.parseFloat(cs.paddingRight) || 0;
        padX = Math.max(16, Math.ceil(pl + pr));
      }
      const avail = Math.max(200, w - padX - 4);
      setMeasuredInlineW(avail);
      onInlineWidthChangeRef.current?.(avail);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  const {
    vp,
    isFitted,
    isPanning,
    fitToStage,
    resetActualSize,
    zoomStageBy,
    resetGestures,
    stageHandlers,
  } = useFullscreenPanZoom(stageRef, fullscreen, worldW, worldH);

  const fitInlineScale = computeInlineFitScale(safeW, measuredInlineW, inlineMinScale);
  const effectiveInlineScale = inlineMode === "fit" ? fitInlineScale : manualInlineZoom;

  const openFullscreen = useCallback(() => {
    triggerTactile("tick");
    setFullscreen(true);
    onFullscreenChange?.(true);
  }, [onFullscreenChange]);

  const closeFullscreen = useCallback(() => {
    if (typeof document !== "undefined" && document.fullscreenElement === dialogRef.current) {
      void document.exitFullscreen?.().catch(() => {});
    }
    const wasOpen = fullscreenRef.current;
    fullscreenRef.current = false;
    setNativeFs(false);
    setFullscreen(false);
    resetGestures();
    if (wasOpen) {
      onFullscreenChange?.(false);
    }
    if (dialogRef.current?.open) {
      dialogRef.current.close?.();
    }
    expandBtnRef.current?.focus?.({ preventScroll: true });
  }, [onFullscreenChange, resetGestures]);

  useEffect(() => {
    if (!fullscreen || typeof document === "undefined") return;
    const onFsChange = () => setNativeFs(document.fullscreenElement === dialogRef.current);
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, [fullscreen]);

  const toggleNativeFullscreen = () => {
    const dlg = dialogRef.current;
    if (!dlg || typeof document === "undefined") return;
    if (document.fullscreenElement === dlg) {
      void document.exitFullscreen?.().catch(() => {});
    } else {
      void dlg.requestFullscreen?.().catch(() => {});
    }
  };

  const handleInlineDoubleClick = (ev: ReactMouseEvent<HTMLDivElement>) => {
    if (isInteractiveTarget(ev.target)) return;
    openFullscreen();
  };

  const stepInlineZoom = (delta: number) => {
    const floor = inlineMinScale ?? MIN_VIEWPORT_ZOOM;
    const next = clamp(Number((effectiveInlineScale + delta).toFixed(2)), floor, 2.0);
    setManualInlineZoom(next);
    setInlineMode("manual");
  };

  const toggleInlineFit = () => {
    if (inlineMode === "manual") {
      setInlineMode("fit");
    } else if (fitInlineScale < 0.99) {
      setManualInlineZoom(1);
      setInlineMode("manual");
    } else {
      setInlineMode("fit");
    }
  };

  const inlinePct = Math.round(effectiveInlineScale * 100);
  const fullPct = Math.round(vp.scale * 100);
  const canNativeFs = typeof document !== "undefined" && Boolean(document.fullscreenEnabled);

  const inlineContent =
    scaleMode === "css-transform" ? (
      <div
        className="cp-vp-css-fit-box"
        style={{
          width: Math.round(safeW * effectiveInlineScale),
          height: Math.round(safeH * effectiveInlineScale),
        }}
      >
        <div
          className="cp-vp-css-fit-inner"
          style={{
            width: safeW,
            height: safeH,
            transform: `scale(${effectiveInlineScale})`,
            transformOrigin: "top left",
          }}
        >
          {renderContent({ isFullscreen: false, inlineScale: 1 })}
        </div>
      </div>
    ) : (
      renderContent({ isFullscreen: false, inlineScale: effectiveInlineScale })
    );

  return (
    <div className={shellClassName} data-testid={testId}>
      <div className="cp-tb-dagre-toolbar">
        <div className="cp-tb-dagre-meta">
          {badge ? <span className="cp-tb-dagre-tag">{badge}</span> : null}
          {toolbarMeta}
        </div>
        <div className="cp-tb-dagre-actions">
          {toolbarActions}
          <div
            className="cp-tb-dagre-zoom"
            role="group"
            aria-label={copy("缩放控制", "Zoom controls")}
          >
            <button
              type="button"
              className="cp-tb-dagre-btn"
              onClick={() => stepInlineZoom(-0.15)}
              aria-label={copy("缩小", "Zoom out")}
            >
              −
            </button>
            <button
              type="button"
              className={`cp-tb-dagre-btn cp-tabular${inlineMode === "fit" ? " is-fitted" : ""}`}
              data-testid="viewport-inline-fit-btn"
              onClick={toggleInlineFit}
              title={
                inlineMode === "fit"
                  ? copy("当前已适配全局，点击切回 100%", "Fitted to card, click for 100%")
                  : copy("点击一键适配全局", "Click to fit overview")
              }
            >
              {inlinePct}%
            </button>
            <button
              type="button"
              className="cp-tb-dagre-btn"
              onClick={() => stepInlineZoom(0.15)}
              aria-label={copy("放大", "Zoom in")}
            >
              +
            </button>
          </div>
          <button
            ref={expandBtnRef}
            type="button"
            className="cp-tb-dagre-btn cp-vp-expand-btn"
            data-testid={fullscreenBtnTestId ?? "viewport-fullscreen-btn"}
            onClick={openFullscreen}
          >
            <ExpandGlyph />
            <span>{copy("全屏", "Fullscreen")}</span>
          </button>
        </div>
      </div>

      <div
        className="cp-tb-svg-scroll"
        ref={inlineStageRef}
        data-fit-mode={inlineMode}
        onDoubleClick={handleInlineDoubleClick}
      >
        {inlineContent}
      </div>

      {inlineMode === "fit" && effectiveInlineScale < 0.9 ? (
        <div className="cp-vp-inline-hint">
          <span>
            {copy(
              `已按全局比例适配（${inlinePct}%）· 双击画布或点「全屏」自由缩放拖拽`,
              `Fitted to overview (${inlinePct}%) · Double-click or click Fullscreen to zoom & pan`,
            )}
          </span>
        </div>
      ) : null}

      {renderFooter?.({ isFullscreen: false, closeFullscreen })}

      <dialog
        ref={dialogRef}
        className="cp-tb-dagre-dialog cp-vp-dialog"
        aria-label={title}
        onCancel={(ev) => {
          ev.preventDefault();
          closeFullscreen();
        }}
        onClose={() => {
          if (fullscreenRef.current) {
            closeFullscreen();
          }
        }}
      >
        {fullscreen ? (
          <>
            <div className="cp-tb-dagre-dialog-head cp-vp-dialog-head">
              <div className="cp-vp-dialog-head-left">
                <strong className="cp-vp-dialog-title">{title}</strong>
                {badge ? <span className="cp-tb-dagre-tag cp-vp-dialog-badge">{badge}</span> : null}
                {toolbarMeta}
              </div>
              <div className="cp-tb-dagre-actions">
                {toolbarActions}
                {canNativeFs ? (
                  <button
                    type="button"
                    className="cp-tb-dagre-btn cp-vp-native-fs-btn"
                    onClick={toggleNativeFullscreen}
                    aria-pressed={nativeFs}
                  >
                    {nativeFs ? copy("还原窗口", "Exit screen") : copy("铺满屏幕", "Full monitor")}
                  </button>
                ) : null}
                <button
                  type="button"
                  className="cp-tb-dagre-btn"
                  data-testid="viewport-close-btn"
                  onClick={closeFullscreen}
                >
                  {copy("关闭", "Close")}
                </button>
              </div>
            </div>

            <div
              ref={stageRef}
              className="cp-vp-stage"
              data-testid="viewport-fullscreen-stage"
              data-panning={isPanning ? "true" : "false"}
              {...stageHandlers}
            >
              <span className="cp-vp-stage-hint" aria-hidden="true">
                {copy(
                  "滚轮缩放 · 拖拽画布平移 · 按 0 适应全局",
                  "Scroll to zoom · Drag to pan · Press 0 to fit",
                )}
              </span>

              <div
                className="cp-vp-world"
                data-testid="viewport-world"
                style={{
                  width: worldW,
                  height: worldH,
                  transform: `translate3d(${vp.tx}px, ${vp.ty}px, 0) scale(${vp.scale})`,
                  transformOrigin: "top left",
                }}
              >
                {renderContent({ isFullscreen: true, inlineScale: 1 })}
              </div>

              <div
                className="cp-vp-float-controls"
                role="toolbar"
                aria-label={copy("画布缩放控制", "Canvas zoom controls")}
                onPointerDown={(ev) => ev.stopPropagation()}
              >
                <button
                  type="button"
                  className={`cp-vp-ctrl-btn${isFitted ? " is-active" : ""}`}
                  data-testid="viewport-fit-btn"
                  onClick={() => fitToStage()}
                >
                  {copy("适应全局", "Fit all")}
                </button>
                <button
                  type="button"
                  className="cp-vp-ctrl-btn cp-tabular"
                  data-testid="viewport-zoom-out-btn"
                  aria-label={copy("缩小画布", "Zoom out canvas")}
                  onClick={() => zoomStageBy(1 / 1.25)}
                >
                  −
                </button>
                <button
                  type="button"
                  className="cp-vp-ctrl-btn cp-vp-ctrl-pct cp-tabular"
                  data-testid="viewport-zoom-readout"
                  onClick={() => fitToStage()}
                  title={copy("点击适应全局", "Click to fit all")}
                >
                  {fullPct}%
                </button>
                <button
                  type="button"
                  className="cp-vp-ctrl-btn cp-tabular"
                  data-testid="viewport-zoom-in-btn"
                  aria-label={copy("放大画布", "Zoom in canvas")}
                  onClick={() => zoomStageBy(1.25)}
                >
                  +
                </button>
                <button
                  type="button"
                  className="cp-vp-ctrl-btn cp-tabular"
                  data-testid="viewport-reset-100-btn"
                  onClick={resetActualSize}
                >
                  1:1
                </button>
              </div>
            </div>

            {renderFooter ? (
              <div className="cp-vp-dialog-foot">
                {renderFooter({ isFullscreen: true, closeFullscreen })}
              </div>
            ) : null}
          </>
        ) : null}
      </dialog>
    </div>
  );
}
