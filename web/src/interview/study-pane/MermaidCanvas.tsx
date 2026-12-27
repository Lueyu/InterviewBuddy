import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { sanitizeMermaidSvg } from "../../lib/sanitizeReviewAnswer";
import { VisualCanvasViewport } from "../teaching/VisualCanvasViewport";
import { parseSvgIntrinsicSize } from "../teaching/viewportMath";

interface MermaidCanvasProps {
  code: string;
  english?: boolean;
}

function isDarkTheme(): boolean {
  if (typeof document === "undefined") return false;
  return Boolean(document.querySelector('.interview-app[data-interview-theme="dark"]'));
}

export function MermaidCanvas({ code, english = false }: MermaidCanvasProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const uid = "mmd-" + useId().replace(/:/g, "");
  const probeRef = useRef<HTMLDivElement>(null);
  const [svgHtml, setSvgHtml] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string>("");
  const [measuredDims, setMeasuredDims] = useState<{ width: number; height: number } | null>(null);
  const [dark, setDark] = useState<boolean>(isDarkTheme);
  const [fullscreen, setFullscreen] = useState(false);

  useEffect(() => {
    if (typeof MutationObserver === "undefined") return;
    const root = document.querySelector(".interview-app");
    if (!root) return;
    const obs = new MutationObserver(() => setDark(isDarkTheme()));
    obs.observe(root, { attributes: true, attributeFilter: ["data-interview-theme"] });
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    let cancelled = false;
    async function renderGraph() {
      try {
        const mod = await import("mermaid");
        const mermaid = mod.default;
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: "base",
          fontFamily: '"Noto Sans SC", "PingFang SC", system-ui, sans-serif',
          themeVariables: dark
            ? {
                background: "#201e1a",
                primaryColor: "#1c2b33",
                primaryTextColor: "#f2efe9",
                primaryBorderColor: "#7ab0c7",
                secondaryColor: "#292620",
                secondaryTextColor: "#e6e1d8",
                secondaryBorderColor: "#4a443a",
                tertiaryColor: "#172e24",
                lineColor: "#7ab0c7",
                clusterBkg: "#181714",
                clusterBorder: "#3f3a31",
                edgeLabelBackground: "#201e1a",
              }
            : {
                background: "#fffefa",
                primaryColor: "#e6eff2",
                primaryTextColor: "#1c1a17",
                primaryBorderColor: "#2a5568",
                secondaryColor: "#faf8f3",
                secondaryTextColor: "#1c1a17",
                secondaryBorderColor: "#c5bda9",
                tertiaryColor: "#e6f2ec",
                lineColor: "#2a5568",
                clusterBkg: "#f5f2ea",
                clusterBorder: "#cfc8b7",
                edgeLabelBackground: "#fffefa",
              },
        });
        const { svg } = await mermaid.render(`${uid}-${dark ? "d" : "l"}`, code.trim());
        if (!cancelled) {
          setSvgHtml(sanitizeMermaidSvg(svg));
          setErrorMsg("");
          setMeasuredDims(null);
        }
      } catch (err) {
        if (!cancelled) {
          setSvgHtml("");
          setErrorMsg(err instanceof Error ? err.message : String(err));
        }
      }
    }
    void renderGraph();
    return () => {
      cancelled = true;
    };
  }, [code, dark, uid]);

  const parsedDims = useMemo(() => parseSvgIntrinsicSize(svgHtml), [svgHtml]);

  useLayoutEffect(() => {
    if (!svgHtml || !probeRef.current) return;
    const svgEl = probeRef.current.querySelector("svg");
    if (!svgEl) return;
    const vb = svgEl.viewBox?.baseVal;
    if (vb && vb.width > 0 && vb.height > 0) {
      const next = { width: Math.ceil(vb.width), height: Math.ceil(vb.height) };
      setMeasuredDims((prev) =>
        prev && prev.width === next.width && prev.height === next.height ? prev : next,
      );
      return;
    }
    try {
      const bbox = svgEl.getBBox?.();
      if (bbox && bbox.width > 0 && bbox.height > 0) {
        const next = { width: Math.ceil(bbox.width + 24), height: Math.ceil(bbox.height + 24) };
        setMeasuredDims((prev) =>
          prev && prev.width === next.width && prev.height === next.height ? prev : next,
        );
      }
    } catch {
      // Ignore getBBox errors on detached SVG nodes
    }
  }, [svgHtml]);

  if (errorMsg) {
    return (
      <div className="cp-mmd-fallback" data-testid="mermaid-fallback">
        <div className="cp-mmd-fallback-head">
          <span>{copy("Mermaid 图表语法回退展示", "Mermaid source fallback")}</span>
        </div>
        <pre>
          <code>{code}</code>
        </pre>
      </div>
    );
  }

  if (!svgHtml) {
    return (
      <div className="cp-mmd-shell" data-testid="mermaid-canvas">
        <div className="cp-tb-dagre-toolbar">
          <span className="cp-tb-dagre-tag">{copy("流程图", "Diagram")}</span>
        </div>
        <div
          className="cp-mmd-skeleton"
          role="status"
          aria-busy="true"
          aria-label={copy("正在渲染图表…", "Rendering diagram…")}
        >
          <div className="cp-skeleton-block cp-mmd-skeleton-canvas" aria-hidden="true" />
        </div>
      </div>
    );
  }

  const dims = measuredDims ?? parsedDims ?? { width: 680, height: 320 };

  return (
    <VisualCanvasViewport
      title={copy("图表全屏查看", "Diagram Fullscreen")}
      badge={copy("流程图", "Diagram")}
      contentWidth={dims.width}
      contentHeight={dims.height}
      scaleMode="css-transform"
      shellClassName="cp-mmd-shell"
      testId="mermaid-canvas"
      fullscreenBtnTestId="mermaid-fullscreen-btn"
      onFullscreenChange={setFullscreen}
      english={english}
      renderContent={({ isFullscreen }) =>
        !isFullscreen && fullscreen ? (
          <div style={{ width: dims.width, height: dims.height }} aria-hidden="true" />
        ) : (
          <div
            ref={isFullscreen ? undefined : probeRef}
            className="cp-mmd-svg-wrap"
            style={{ width: dims.width, height: dims.height }}
            dangerouslySetInnerHTML={{ __html: svgHtml }}
          />
        )
      }
    />
  );
}
