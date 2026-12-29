import { useEffect, useId, useRef, useState } from "react";
import { useLocale } from "../../i18n";
import { sanitizeMermaidSvg } from "../../lib/sanitizeReviewAnswer";
import { FigureCanvas } from "./UnifiedProse";

type ThemeMode = "light" | "dark";

function detectActiveTheme(): ThemeMode {
  if (typeof document === "undefined") return "light";
  const appEl = document.querySelector(".interview-app");
  const appTheme = appEl?.getAttribute("data-interview-theme");
  if (appTheme === "dark") return "dark";
  if (appTheme === "light") return "light";
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function diagramTitleFor(code: string, english: boolean): string {
  const firstLine = (
    code
      .split(/\r?\n/)
      .map((ln) => ln.trim())
      .find((ln) => ln && !ln.startsWith("%%")) ?? ""
  ).toLowerCase();
  if (firstLine.startsWith("sequencediagram")) {
    return english ? "Interaction Sequence" : "交互时序图解";
  }
  if (firstLine.startsWith("statediagram")) {
    return english ? "State Machine Flow" : "状态机流转图";
  }
  if (firstLine.startsWith("erdiagram")) {
    return english ? "Data Model Schema" : "数据模型关系图";
  }
  if (firstLine.startsWith("classdiagram")) {
    return english ? "Component Structure" : "组件结构关系图";
  }
  return english ? "Architecture & Flow Diagram" : "机制与流转图解";
}

function mermaidThemeVariables(theme: ThemeMode) {
  if (theme === "dark") {
    return {
      darkMode: true,
      background: "#201E1A",
      mainBkg: "#26231D",
      primaryColor: "#1C2B33",
      primaryTextColor: "#F2EFE9",
      primaryBorderColor: "#7AB0C7",
      secondaryColor: "#292620",
      secondaryTextColor: "#EDE9E0",
      secondaryBorderColor: "#5C554A",
      tertiaryColor: "#162C22",
      tertiaryTextColor: "#E8F3EE",
      tertiaryBorderColor: "#5EC295",
      lineColor: "#9E978B",
      textColor: "#F2EFE9",
      nodeBorder: "#7AB0C7",
      clusterBkg: "#181714",
      clusterBorder: "#4A443A",
      edgeLabelBackground: "#201E1A",
      actorBkg: "#1C2B33",
      actorBorder: "#7AB0C7",
      actorTextColor: "#F2EFE9",
      actorLineColor: "#6B645A",
      signalColor: "#D6CFC3",
      signalTextColor: "#F2EFE9",
      labelBoxBkgColor: "#292620",
      labelBoxBorderColor: "#5C554A",
      labelTextColor: "#F2EFE9",
      loopTextColor: "#E5B96E",
      noteBkgColor: "#2E2414",
      noteTextColor: "#F2EFE9",
      noteBorderColor: "#6B5228",
      fontFamily:
        '"IBM Plex Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", -apple-system, sans-serif',
      fontSize: "13.5px",
    };
  }
  return {
    darkMode: false,
    background: "#FAF8F3",
    mainBkg: "#FFFEFA",
    primaryColor: "#E5EFF4",
    primaryTextColor: "#1C1A17",
    primaryBorderColor: "#234B61",
    secondaryColor: "#F6F3EC",
    secondaryTextColor: "#1C1A17",
    secondaryBorderColor: "#C5BDA9",
    tertiaryColor: "#E5F2EC",
    tertiaryTextColor: "#1C1A17",
    tertiaryBorderColor: "#1E6B4C",
    lineColor: "#666057",
    textColor: "#1C1A17",
    nodeBorder: "#2A5568",
    clusterBkg: "#F4F0E6",
    clusterBorder: "#CFC7B5",
    edgeLabelBackground: "#FAF8F3",
    actorBkg: "#E5EFF4",
    actorBorder: "#234B61",
    actorTextColor: "#1C1A17",
    actorLineColor: "#B3AA97",
    signalColor: "#423D36",
    signalTextColor: "#1C1A17",
    labelBoxBkgColor: "#F6F3EC",
    labelBoxBorderColor: "#C5BDA9",
    labelTextColor: "#1C1A17",
    loopTextColor: "#7C5214",
    noteBkgColor: "#F7EEDB",
    noteTextColor: "#1C1A17",
    noteBorderColor: "#D8BC84",
    fontFamily:
      '"IBM Plex Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", -apple-system, sans-serif',
    fontSize: "13.5px",
  };
}

let renderQueue: Promise<unknown> = Promise.resolve();

function enqueueMermaidRender(code: string, renderId: string, theme: ThemeMode): Promise<string> {
  const job = renderQueue.then(async () => {
    const mod = await import("mermaid");
    const mermaid = mod.default;
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: "base",
      themeVariables: mermaidThemeVariables(theme),
      flowchart: {
        useMaxWidth: true,
        curve: "basis",
        padding: 14,
      },
      sequence: {
        useMaxWidth: true,
        wrap: true,
        actorMargin: 42,
        messageMargin: 30,
      },
      suppressErrorRendering: true,
    });
    const { svg } = await mermaid.render(renderId, code.trim());
    return sanitizeMermaidSvg(svg);
  });
  renderQueue = job.catch(() => undefined);
  return job;
}

export function MermaidFigure({ code }: { code: string }) {
  const english = useLocale() === "en";
  const rawId = useId();
  const safeDomId = `cp-mmd-${rawId.replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const seqRef = useRef(0);
  const [theme, setTheme] = useState<ThemeMode>(() => detectActiveTheme());
  const [svg, setSvg] = useState<string>("");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (typeof document === "undefined" || typeof MutationObserver === "undefined") return;
    const sync = () => setTheme(detectActiveTheme());
    sync();
    const obs = new MutationObserver(sync);
    const appEl = document.querySelector(".interview-app");
    if (appEl) {
      obs.observe(appEl, { attributes: true, attributeFilter: ["data-interview-theme"] });
    }
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    const trimmed = code.trim();
    if (!trimmed) return;
    let cancelled = false;
    setFailed(false);
    seqRef.current += 1;
    const uniqueId = `${safeDomId}-${theme}-${seqRef.current}`;

    void enqueueMermaidRender(trimmed, uniqueId, theme)
      .then((rendered) => {
        if (!cancelled) {
          if (rendered && rendered.includes("<svg")) {
            setSvg(rendered);
          } else {
            setFailed(true);
          }
        }
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });

    return () => {
      cancelled = true;
    };
  }, [code, safeDomId, theme]);

  if (failed) {
    return (
      <div className="cp-prose-code" data-language="mermaid">
        <div className="cp-prose-code-head">
          <span className="cp-prose-code-lang">Mermaid</span>
        </div>
        <pre>
          <code>{code}</code>
        </pre>
      </div>
    );
  }

  return (
    <FigureCanvas
      title={diagramTitleFor(code, english)}
      basisLabel={english ? "Diagram" : "图解"}
      className="cp-mermaid-figure"
    >
      {svg ? (
        <div
          className="cp-mermaid-stage"
          data-testid="mermaid-rendered-svg"
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      ) : (
        <div className="cp-mermaid-loading" role="status" aria-live="polite">
          {english ? "Rendering diagram…" : "正在绘制图解…"}
        </div>
      )}
    </FigureCanvas>
  );
}
