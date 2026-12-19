import { useEffect, useId, useRef, useState } from "react";
import { sanitizeMermaidSvg } from "../../lib/sanitizeReviewAnswer";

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
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [svgHtml, setSvgHtml] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string>("");
  const [zoom, setZoom] = useState(1);
  const [fullscreen, setFullscreen] = useState(false);
  const [dark, setDark] = useState<boolean>(isDarkTheme);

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

  const openFull = () => {
    setFullscreen(true);
    dialogRef.current?.showModal?.();
  };
  const closeFull = () => {
    setFullscreen(false);
    dialogRef.current?.close?.();
  };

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

  return (
    <div className="cp-mmd-shell" data-testid="mermaid-canvas">
      <div className="cp-tb-dagre-toolbar">
        <span className="cp-tb-dagre-tag">Mermaid · Editorial</span>
        <div className="cp-tb-dagre-actions">
          <div className="cp-tb-dagre-zoom">
            <button type="button" className="cp-tb-dagre-btn" onClick={() => setZoom((z) => Math.max(0.65, Number((z - 0.15).toFixed(2))))}>
              −
            </button>
            <button type="button" className="cp-tb-dagre-btn cp-tabular" onClick={() => setZoom(1)}>
              {Math.round(zoom * 100)}%
            </button>
            <button type="button" className="cp-tb-dagre-btn" onClick={() => setZoom((z) => Math.min(1.6, Number((z + 0.15).toFixed(2))))}>
              +
            </button>
          </div>
          <button type="button" className="cp-tb-dagre-btn" onClick={openFull}>
            {copy("全屏", "Expand")}
          </button>
        </div>
      </div>
      <div className="cp-mmd-stage">
        {svgHtml ? (
          <div
            className="cp-mmd-svg-wrap"
            style={{ transform: `scale(${zoom})`, transformOrigin: "top left" }}
            dangerouslySetInnerHTML={{ __html: svgHtml }}
          />
        ) : (
          <p className="cp-mmd-loading">{copy("正在渲染图表…", "Rendering diagram…")}</p>
        )}
      </div>
      <dialog ref={dialogRef} className="cp-tb-dagre-dialog" onCancel={closeFull}>
        <div className="cp-tb-dagre-dialog-head">
          <strong>{copy("图表全屏查看", "Diagram Fullscreen")}</strong>
          <div className="cp-tb-dagre-actions">
            <div className="cp-tb-dagre-zoom">
              <button
                type="button"
                className="cp-tb-dagre-btn"
                aria-label={copy("缩小图表", "Zoom out")}
                onClick={() => setZoom((z) => Math.max(0.65, Number((z - 0.15).toFixed(2))))}
              >
                −
              </button>
              <button type="button" className="cp-tb-dagre-btn cp-tabular" onClick={() => setZoom(1)}>
                {Math.round(zoom * 100)}%
              </button>
              <button
                type="button"
                className="cp-tb-dagre-btn"
                aria-label={copy("放大图表", "Zoom in")}
                onClick={() => setZoom((z) => Math.min(2.0, Number((z + 0.15).toFixed(2))))}
              >
                +
              </button>
            </div>
            <button type="button" className="cp-tb-dagre-btn" onClick={closeFull}>
              {copy("关闭", "Close")}
            </button>
          </div>
        </div>
        <div className="cp-tb-dagre-dialog-body">
          {fullscreen && svgHtml ? (
            <div
              className="cp-mmd-svg-wrap"
              style={{ transform: `scale(${zoom})`, transformOrigin: "top left" }}
              dangerouslySetInnerHTML={{ __html: svgHtml }}
            />
          ) : null}
        </div>
      </dialog>
    </div>
  );
}
