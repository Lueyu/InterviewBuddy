import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { parseBlankSegments } from "../../exam/examState";
import { ProvenanceBadge } from "../../kit/EditorialProvenance";
import { Icon } from "../../kit/Icon";
import { isVerifiedCodeAnchor } from "../../kit/retestSchedule";
import { TactileButton } from "../../kit/TactileControls";
import { triggerTactile } from "../../kit/tactileFeedback";
import { InlineCodeText } from "../InlineCodeText";
import { VisualCanvasViewport } from "../VisualCanvasViewport";
import { truncateVisualText } from "../viewportMath";
import type { CodeBlock, MetricChartBlock, MicroCheckBlock, TeachingEvidence } from "../teachingTypes";
import { DiagramSources, type CopyFn } from "./DiagramAndCardRenderers";

/* -------------------------------------------------------------------------- */
/* 6. Code Block (Annotated / Diff, dual-theme ceramic/obsidian)              */
/* -------------------------------------------------------------------------- */

const MAX_MICRO_TEACHING_CODE_LINES = 25;

export function CodeBlockView({ block, copy }: { block: CodeBlock; copy: CopyFn }) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const totalLines = block.lines.length;
  const visibleLines =
    expanded || totalLines <= MAX_MICRO_TEACHING_CODE_LINES
      ? block.lines
      : block.lines.slice(0, MAX_MICRO_TEACHING_CODE_LINES);
  const hasVerifiedCodePath = isVerifiedCodeAnchor(block.title);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        globalThis.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const handleCopy = async () => {
    const raw = block.lines
      .filter((l) => l.kind !== "del")
      .map((l) => l.code)
      .join("\n");
    try {
      await navigator.clipboard.writeText(raw);
      triggerTactile("tick");
      setCopied(true);
      if (copyTimerRef.current !== null) {
        globalThis.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = globalThis.setTimeout(() => {
        copyTimerRef.current = null;
        setCopied(false);
      }, 1600);
    } catch {
      /* Clipboard unavailable in headless/non-HTTPS contexts. */
    }
  };

  return (
    <div className="cp-tb-code-wrap">
      <div className="cp-tb-code-bar">
        <div className="ib-v5-hub-toolbar">
          <span className="cp-tb-code-lang cp-tabular">
            {block.language} · {block.mode === "diff" ? "diff" : copy("逐行剖析", "annotated")}
          </span>
          <ProvenanceBadge
            source={hasVerifiedCodePath ? "code_ast" : "rubric"}
            anchor={hasVerifiedCodePath ? block.title : undefined}
          />
        </div>
        <div className="ib-v5-hub-toolbar">
          {totalLines > MAX_MICRO_TEACHING_CODE_LINES ? (
            <button
              type="button"
              className="cp-tb-copy-btn"
              data-testid="code-block-expand-toggle"
              onClick={() => setExpanded((v) => !v)}
            >
              <span>
                {expanded
                  ? copy("收起至 25 行", "Cap at 25 lines")
                  : copy(`展开全部 ${totalLines} 行`, `Show all ${totalLines} lines`)}
              </span>
            </button>
          ) : null}
          <button type="button" className="cp-tb-copy-btn" onClick={() => void handleCopy()}>
            <Icon name={copied ? "check" : "clipboard"} size={13} />
            <span>{copied ? copy("已复制", "Copied") : copy("复制", "Copy")}</span>
          </button>
        </div>
      </div>
      <div className="cp-tb-code-scroll">
        <div className="cp-tb-code-lines" role="region" aria-label={block.title}>
          {visibleLines.map((line, idx) => {
            const prefix =
              block.mode === "diff"
                ? line.kind === "add"
                  ? "+"
                  : line.kind === "del"
                    ? "-"
                    : " "
                : "";
            return (
              <div key={idx} className={`cp-tb-code-line cp-tb-code-${line.kind ?? "context"}`}>
                <span className="cp-tb-code-no cp-tabular">{line.no ?? idx + 1}</span>
                {block.mode === "diff" ? (
                  <span className="cp-tb-code-sign cp-tabular" aria-hidden="true">
                    {prefix}
                  </span>
                ) : null}
                <code className="cp-tb-code-text">{line.code}</code>
                {line.annotation ? (
                  <span className="cp-tb-code-anno"># {line.annotation}</span>
                ) : null}
              </div>
            );
          })}
        </div>
      </div>
      {block.footnote ? (
        <p className="cp-tb-footnote">
          <InlineCodeText text={block.footnote} />
        </p>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 7. Honest Metric Chart (Mandatory Observed vs Teaching Provenance)         */
/* -------------------------------------------------------------------------- */

export function MetricChartView({
  block,
  sources,
  copy,
}: {
  block: MetricChartBlock;
  sources: TeachingEvidence[];
  copy: CopyFn;
}) {
  const originRaw = String(block.data_origin || block.basis || "teaching").toLowerCase();
  const isObserved = originRaw === "observed";
  const series = useMemo(() => {
    if (Array.isArray(block.series_points) && block.series_points.length > 0) {
      return block.series_points.map((pt) => ({
        label: String(pt?.label ?? ""),
        value: Number(pt?.value ?? 0) || 0,
        delta: pt?.delta ?? "",
        tone: pt?.tone ?? ("accent" as const),
        source_ref: typeof pt?.source_ref === "number" ? pt.source_ref : null,
      }));
    }
    const rawPoints = Array.isArray(block.points) ? block.points : [];
    return rawPoints
      .map((item) => {
        if (Array.isArray(item)) {
          const [label, value, ref] = item;
          return {
            label: String(label ?? ""),
            value: Number(value ?? 0) || 0,
            delta: "",
            tone: "accent" as const,
            source_ref: typeof ref === "number" ? ref : null,
          };
        }
        if (item && typeof item === "object") {
          return {
            label: String(item.label ?? ""),
            value: Number(item.value ?? 0) || 0,
            delta: item.delta ?? "",
            tone: item.tone ?? ("accent" as const),
            source_ref: typeof item.source_ref === "number" ? item.source_ref : null,
          };
        }
        return null;
      })
      .filter((pt): pt is NonNullable<typeof pt> => pt !== null && Boolean(pt.label));
  }, [block.points, block.series_points]);

  const maxVal = Math.max(1, ...series.map((p) => Math.abs(p.value)));
  const sourceRefs = [
    ...new Set(series.map((p) => p.source_ref).filter((r): r is number => typeof r === "number")),
  ];

  return (
    <div className="cp-tb-chart">
      <div className="cp-tb-chart-origin">
        <span className={`cp-tb-badge ${isObserved ? "cp-tb-badge-pass" : "cp-tb-badge-partial"}`}>
          {isObserved
            ? copy("● 真实观测数据（来源可溯）", "● Observed data (source-verified)")
            : copy("● 教学示意数据（非线上实测）", "● Teaching illustration (not live telemetry)")}
        </span>
        <span className="cp-tb-chart-unit cp-tabular">
          {copy("单位：", "Unit: ")}
          {block.unit}
        </span>
      </div>

      {block.chart_kind === "line" && series.length >= 2 ? (
        (() => {
          const minVal = Math.min(0, ...series.map((p) => p.value));
          const maxPos = Math.max(0, ...series.map((p) => p.value));
          const span = Math.max(1e-6, maxPos - minVal);
          const toY = (v: number) => 126 - ((v - minVal) / span) * 94;
          const zeroY = toY(0);
          const chartW = 520;
          const padX = 56;
          const stepX = (chartW - padX * 2) / Math.max(1, series.length - 1);
          const maxLabelUnits = Math.max(4.5, Math.min(10, Math.floor((stepX - 8) / 10.5)));
          return (
            <div className="cp-tb-line-wrap">
              <svg
                className="cp-tb-line-svg"
                role="img"
                aria-label={block.title}
                viewBox={`0 0 ${chartW} 164`}
                width={chartW}
                height={164}
                style={{ width: "100%", maxWidth: 560, height: "auto" }}
              >
                {minVal < 0 ? (
                  <line x1={32} y1={zeroY} x2={chartW - 32} y2={zeroY} className="cp-tb-line-zero" />
                ) : null}
                {series.map((pt, i) => {
                  const x = padX + i * stepX;
                  const y = toY(pt.value);
                  const next = series[i + 1];
                  const nx = next ? padX + (i + 1) * stepX : x;
                  const ny = next ? toY(next.value) : y;
                  return (
                    <g key={i}>
                      <title>{`${pt.label}: ${pt.value} ${block.unit}`}</title>
                      {next ? (
                        <line x1={x} y1={y} x2={nx} y2={ny} className="cp-tb-line-seg" />
                      ) : null}
                      <circle cx={x} cy={y} r={4.5} className="cp-tb-line-dot" />
                      <text
                        x={x}
                        y={y - 10}
                        textAnchor="middle"
                        className="cp-tb-line-val cp-tabular"
                      >
                        {pt.value}
                      </text>
                      <text x={x} y={148} textAnchor="middle" className="cp-tb-line-lbl">
                        {truncateVisualText(pt.label, maxLabelUnits)}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>
          );
        })()
      ) : (
        <div className="cp-tb-bars">
          {series.map((pt, idx) => {
            const pct = Math.max(4, Math.min(100, (Math.abs(pt.value) / maxVal) * 100));
            return (
              <div key={`${pt.label}-${idx}`} className="cp-tb-bar-row">
                <div className="cp-tb-bar-head">
                  <span className="cp-tb-bar-label">{pt.label}</span>
                  <span className="cp-tb-bar-vals cp-tabular">
                    <strong>
                      {pt.value} {block.unit}
                    </strong>
                    {pt.delta ? (
                      <span className={`cp-tb-badge cp-tb-badge-${pt.tone ?? "neutral"}`}>
                        {pt.delta}
                      </span>
                    ) : null}
                  </span>
                </div>
                <div className="cp-tb-bar-track">
                  <div
                    className={`cp-tb-bar-fill cp-tb-bar-${pt.tone ?? "accent"}`}
                    style={{ width: `${pct}%` }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}

      {block.footnote ? (
        <p className="cp-tb-footnote">
          <InlineCodeText text={block.footnote} />
        </p>
      ) : null}
      {isObserved ? <DiagramSources refs={sourceRefs} sources={sources} copy={copy} /> : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 8. Micro Check (Instant self-check + Retest handoff into W3 Exam)          */
/* -------------------------------------------------------------------------- */

export function MicroCheckView({
  block,
  copy,
  onRetest,
}: {
  block: MicroCheckBlock;
  copy: CopyFn;
  onRetest?: (topic: string) => void;
}) {
  const [picked, setPicked] = useState<number | null>(null);
  const [blanks, setBlanks] = useState<string[]>(() =>
    Array.from({ length: block.blanks?.length ?? 0 }, () => ""),
  );
  const [checked, setChecked] = useState(false);

  const blankResults = useMemo(() => {
    if (block.kind !== "fill_blank" || !block.blanks) return [];
    return block.blanks.map((spec, idx) => {
      const val = (blanks[idx] ?? "").trim().toLowerCase();
      if (!val) return false;
      return spec.accepted_keywords.some((kw) => val.includes(kw.trim().toLowerCase()));
    });
  }, [blanks, block.blanks, block.kind]);

  const isCorrect =
    block.kind === "single_choice"
      ? picked !== null && picked === block.answer_index
      : checked && blankResults.length > 0 && blankResults.every(Boolean);

  const blankSegments = useMemo(
    () =>
      block.kind === "fill_blank"
        ? parseBlankSegments(block.prompt, block.blanks?.length ?? 1)
        : [],
    [block.blanks?.length, block.kind, block.prompt],
  );

  return (
    <div className="cp-tb-check">
      {block.kind === "single_choice" ? (
        <>
          <p className="cp-tb-check-prompt">
            <InlineCodeText text={block.prompt} />
          </p>
          <div className="cp-tb-check-options">
            {(block.options ?? []).map((opt, idx) => {
              const selected = picked === idx;
              const correct = checked && idx === block.answer_index;
              const wrong = checked && selected && idx !== block.answer_index;
              return (
                <button
                  key={idx}
                  type="button"
                  aria-pressed={selected}
                  className={`cp-tb-check-opt${selected ? " is-selected" : ""}${correct ? " is-correct" : ""}${wrong ? " is-wrong" : ""}`}
                  onClick={() => {
                    triggerTactile("tick");
                    setPicked(idx);
                    setChecked(true);
                  }}
                >
                  <span className="cp-tb-check-letter cp-tabular">
                    {String.fromCharCode(65 + idx)}.
                  </span>
                  <span>
                    <InlineCodeText text={opt} />
                  </span>
                </button>
              );
            })}
          </div>
        </>
      ) : (
        <div className="cp-tb-check-sentence">
          {blankSegments.map((seg, idx) =>
            seg.kind === "text" ? (
              <span key={`t-${idx}`}>
                <InlineCodeText text={seg.text} />
              </span>
            ) : (
              <input
                key={`b-${idx}-${seg.index}`}
                type="text"
                className={`cp-tb-blank-input${checked ? (blankResults[seg.index] ? " is-correct" : " is-wrong") : ""}`}
                aria-label={
                  block.blanks?.[seg.index]?.label ||
                  copy(`第 ${seg.index + 1} 空`, `Blank ${seg.index + 1}`)
                }
                placeholder={
                  block.blanks?.[seg.index]?.label || copy(`输入关键词…`, `Enter keyword…`)
                }
                value={blanks[seg.index] ?? ""}
                onChange={(ev) => {
                  const next = [...blanks];
                  next[seg.index] = ev.target.value;
                  setBlanks(next);
                  setChecked(false);
                }}
              />
            ),
          )}
        </div>
      )}

      {checked ? (
        <div
          className={`cp-tb-check-feedback ${isCorrect ? "is-correct" : "is-wrong"}`}
          aria-live="polite"
        >
          <strong>
            {isCorrect
              ? copy("答对了！概念已掌握", "Correct!")
              : copy("还差一点，对照解析复盘：", "Not quite — review the key point:")}
          </strong>
          <p>
            <InlineCodeText text={block.explanation} />
          </p>
        </div>
      ) : null}

      <div className="cp-tb-check-actions">
        {block.kind === "fill_blank" ? (
          <TactileButton
            size="sm"
            variant="secondary"
            onClick={() => {
              triggerTactile("detent");
              setChecked(true);
            }}
          >
            {copy("校验答案", "Check answer")}
          </TactileButton>
        ) : null}
        {onRetest ? (
          <TactileButton
            size="sm"
            variant="primary"
            onClick={() => {
              triggerTactile("detent");
              onRetest(block.retest_topic || block.title);
            }}
          >
            <span>
              {copy("学透了 · 抽同域新题独立复测", "Mastered · Launch independent retest")}
            </span>
            <Icon name="arrow-right" size={14} />
          </TactileButton>
        ) : null}
      </div>
    </div>
  );
}

