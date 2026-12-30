import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { api, getWorkspace, normalizeError } from "../../../api/client";
import { useLocale } from "../../../i18n";
import { createRequestId } from "../../../lib/requestId";
import { useCloudFirstSpeech } from "../../voice/useSentenceTts";
import { Icon } from "../../kit/Icon";
import {
  formatCompactScheduleDates,
  isVerifiedCodeAnchor,
  parseScheduleRetestReceipt,
  type ScheduleRetestApiResponse,
  type ScheduleRetestReceipt,
} from "../../kit/retestSchedule";
import { TactileButton } from "../../kit/TactileControls";
import { triggerTactile } from "../../kit/tactileFeedback";
import { InlineCodeText } from "../InlineCodeText";
import { VisualCanvasViewport } from "../VisualCanvasViewport";
import { truncateVisualText } from "../viewportMath";
import type { InterviewPlaybookBlock, MindmapBlock } from "../teachingTypes";
import type { CopyFn } from "./DiagramAndCardRenderers";

/* -------------------------------------------------------------------------- */
/* 9. Interview Playbook                                                      */
/* -------------------------------------------------------------------------- */

export function InterviewPlaybookView({ block, copy }: { block: InterviewPlaybookBlock; copy: CopyFn }) {
  const inRouter = useInRouterContext();
  const isEn = useLocale() === "en";
  const [scheduling, setScheduling] = useState(false);
  const [scheduleReceipt, setScheduleReceipt] = useState<ScheduleRetestReceipt | null>(null);
  const [scheduleError, setScheduleError] = useState<string | null>(null);
  const [maskMode, setMaskMode] = useState(false);
  const [revealedPitch, setRevealedPitch] = useState(false);
  const speech = useCloudFirstSpeech(block.opening_pitch, isEn);
  const scheduleKeyRef = useRef<string | null>(null);

  const handleScheduleRetest = async () => {
    if (scheduling || scheduleReceipt) return;
    if (!scheduleKeyRef.current) {
      scheduleKeyRef.current = createRequestId();
    }
    const submissionKey = scheduleKeyRef.current;
    setScheduling(true);
    setScheduleError(null);
    try {
      const res = await api.post<ScheduleRetestApiResponse>("/learning/retests/schedule", {
        title: block.title || block.opening_pitch.slice(0, 40),
        intervals_days: [1, 3, 7],
        source_type: "interview_playbook",
        client_submission_key: submissionKey,
      });
      const receipt = parseScheduleRetestReceipt(res, isEn);
      setScheduleReceipt(receipt);
    } catch (err) {
      const detail =
        normalizeError(err).message || copy("服务暂不可用", "Service unavailable");
      setScheduleError(detail);
    } finally {
      setScheduling(false);
    }
  };

  const compactDates = scheduleReceipt ? formatCompactScheduleDates(scheduleReceipt.scheduledDates) : "";

  return (
    <div className="cp-tb-playbook">
      <div className="cp-tb-pitch-box">
        <div className="ib-v5-section-head">
          <span className="cp-tb-kicker">{copy("30 秒破题总述", "30-Second Opening Pitch")}</span>
          <div className="ib-v5-hub-toolbar">
            <button
              type="button"
              className={`ib-v5-btn ib-v5-btn--sm${maskMode ? " is-active" : ""}`}
              data-testid="playbook-mask-toggle-btn"
              onClick={() => {
                triggerTactile("tick");
                setMaskMode((prev) => !prev);
                setRevealedPitch(false);
              }}
            >
              {maskMode ? copy("自测遮罩：已开启", "Self-Test Mask: ON") : copy("遮住自测", "Cover to Test")}
            </button>
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--sm"
              data-testid="playbook-tts-play-btn"
              onClick={speech.toggle}
            >
              {speech.status === "starting" ? (isEn ? "Cancel" : "取消朗读") : speech.active
                ? copy("停止示范", "Stop")
                : copy("▶ 朗读一句口语示范", "▶ Play Spoken Model")}
            </button>
            {!scheduleReceipt ? (
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--sm"
                data-testid="playbook-enqueue-retest-btn"
                disabled={scheduling}
                onClick={() => void handleScheduleRetest()}
              >
                {scheduling
                  ? copy("正在排期…", "Scheduling…")
                  : copy("+ 排 1/3/7 天复测", "+ Schedule 1/3/7d Retest")}
              </button>
            ) : null}
          </div>
        </div>
        {speech.notice && <p role="status">{speech.notice}</p>}
        <div
          className={`cp-tb-maskable${maskMode && !revealedPitch ? " is-masked" : ""}`}
          onClick={() => {
            if (maskMode && !revealedPitch) setRevealedPitch(true);
          }}
        >
          <p>
            <InlineCodeText text={block.opening_pitch} />
          </p>
          {maskMode && !revealedPitch ? (
            <span className="cp-tb-mask-hint">{copy("先自己口述一遍，点击揭晓参考话术", "Speak first, click to reveal")}</span>
          ) : null}
        </div>
        {scheduleReceipt ? (
          <div
            className="ib-v5-receipt-box is-success"
            role="status"
            data-testid="playbook-schedule-receipt"
            data-task-id={scheduleReceipt.taskId}
          >
            <div className="ib-v5-receipt-head">
              <strong>
                {copy(
                  "已创建学习任务",
                  "Created learning task",
                )}
              </strong>
              {compactDates ? (
                <span className="ib-v5-receipt-dates cp-tabular">{compactDates}</span>
              ) : null}
            </div>
            <p className="ib-v5-receipt-sub">
              {copy(
                "本次仅建复测任务，未自动写入私题库",
                "Retest scheduled. Your private question bank is unchanged.",
              )}
            </p>
            <div className="ib-v5-receipt-foot">
              {inRouter ? (
                <Link to="/twin" className="ib-v5-quiet-link" data-testid="playbook-twin-link">
                  {copy("在备战档案查看今日复测 →", "View due retests in Prep Dossier →")}
                </Link>
              ) : (
                <a href="/twin" className="ib-v5-quiet-link" data-testid="playbook-twin-link">
                  {copy("在备战档案查看今日复测 →", "View due retests in Prep Dossier →")}
                </a>
              )}
            </div>
          </div>
        ) : null}
        {scheduleError ? (
          <div
            className="ib-v5-receipt-box is-error"
            role="alert"
            data-testid="playbook-schedule-error"
          >
            <div className="ib-v5-receipt-head">
              <strong>
                {copy(
                  `排期保存失败（${scheduleError}），原稿已保留`,
                  `Failed to save schedule (${scheduleError}); draft preserved.`,
                )}
              </strong>
            </div>
            <p className="ib-v5-receipt-sub">
              {copy(
                "重试会自动去重，不会重复创建任务。",
                "Retrying is deduplicated and will not create duplicate tasks.",
              )}
            </p>
            <div className="ib-v5-receipt-foot">
              <span className="ib-v5-receipt-meta">
                {copy("当前状态：未入库", "Status: Not persisted")}
              </span>
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
                data-testid="playbook-schedule-retry-btn"
                disabled={scheduling}
                onClick={() => void handleScheduleRetest()}
              >
                {scheduling ? copy("重试中…", "Retrying…") : copy("重试保存", "Retry Save")}
              </button>
            </div>
          </div>
        ) : null}
      </div>

      <ol className="cp-tb-layers-list">
        {(block.answer_layers ?? []).map((rawLayer, idx) => {
          const isStr = typeof rawLayer === "string";
          const tag = isStr ? copy(`第 ${idx + 1} 层`, `Layer ${idx + 1}`) : String(rawLayer?.tag ?? copy(`第 ${idx + 1} 层`, `Layer ${idx + 1}`));
          const content = isStr ? rawLayer : String(rawLayer?.content ?? "");
          return (
            <li key={`${tag}-${idx}`}>
              <span className="cp-tb-layer-tag">{tag}</span>
              <span>
                <InlineCodeText text={content} />
              </span>
            </li>
          );
        })}
      </ol>

      {block.follow_ups && block.follow_ups.length > 0 ? (
        <div className="cp-tb-followups">
          <span className="cp-tb-kicker">{copy("高频追问防线", "Follow-up Defense")}</span>
          {block.follow_ups.map((fu, idx) => (
            <details key={idx} className="cp-tb-followup-item">
              <summary>
                <InlineCodeText text={fu.question} />
              </summary>
              <p>
                <InlineCodeText text={fu.key_point} />
              </p>
            </details>
          ))}
        </div>
      ) : null}

      {block.red_flags && block.red_flags.length > 0 ? (
        <div className="cp-tb-redflags">
          <span className="cp-tb-redflag-badge">{copy("避坑红线", "Red Flags")}</span>
          <ul>
            {block.red_flags.map((rf, idx) => (
              <li key={idx}>
                <InlineCodeText text={rf} />
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 10. Deterministic Collapsible SVG Mindmap                                  */
/* -------------------------------------------------------------------------- */

export function MindmapView({
  block,
  copy,
  english = false,
}: {
  block: MindmapBlock;
  copy: CopyFn;
  english?: boolean;
}) {
  const safeRoot = useMemo(() => {
    const r = block.root && typeof block.root === "object" ? block.root : { label: block.title || "Root" };
    return {
      label: String(r.label || block.title || "Root"),
      detail: String(r.detail || r.note || block.summary || ""),
    };
  }, [block.root, block.summary, block.title]);

  const safeBranches = useMemo(() => {
    const raw = Array.isArray(block.branches) ? block.branches : [];
    return raw
      .filter((b): b is NonNullable<typeof b> => Boolean(b && typeof b === "object"))
      .map((br) => {
        const rawChildren = Array.isArray(br.children) ? br.children : [];
        const normChildren = rawChildren
          .map((ch) => {
            if (typeof ch === "string") {
              const trimmed = ch.trim();
              return trimmed ? { label: trimmed, detail: "" } : null;
            }
            if (ch && typeof ch === "object") {
              const lbl = String(ch.label ?? "").trim();
              if (!lbl) return null;
              return { label: lbl, detail: String(ch.detail || ch.note || "") };
            }
            return null;
          })
          .filter((x): x is { label: string; detail: string } => x !== null);
        return {
          label: String(br.label || ""),
          detail: String(br.detail || br.note || ""),
          tone: br.tone ?? ("accent" as const),
          children: normChildren,
        };
      })
      .filter((br) => Boolean(br.label));
  }, [block.branches]);

  const [collapsed, setCollapsed] = useState<Record<number, boolean>>({});
  const [selected, setSelected] = useState<{ label: string; detail: string }>({
    label: safeRoot.label,
    detail: safeRoot.detail,
  });

  const rows = useMemo(() => {
    const out: {
      bIdx: number;
      branch: (typeof safeBranches)[number];
      yCenter: number;
      leaves: { label: string; detail: string; y: number }[];
    }[] = [];
    let yCursor = 24;
    safeBranches.forEach((branch, bIdx) => {
      const isClosed = Boolean(collapsed[bIdx]);
      const visibleChildren = isClosed ? [] : branch.children;
      const count = Math.max(1, visibleChildren.length);
      const blockH = count * 38;
      const yCenter = yCursor + blockH / 2;
      const leaves = visibleChildren.map((child, cIdx) => ({
        label: child.label,
        detail: child.detail || branch.detail || branch.label,
        y: yCursor + cIdx * 38 + 19,
      }));
      out.push({ bIdx, branch, yCenter, leaves });
      yCursor += blockH + 14;
    });
    return { items: out, totalHeight: Math.max(150, yCursor + 12) };
  }, [safeBranches, collapsed]);

  const rootY = rows.totalHeight / 2;
  const width = 760;
  const allCollapsed =
    safeBranches.length > 0 && safeBranches.every((_, idx) => Boolean(collapsed[idx]));

  const toggleAllBranches = () => {
    triggerTactile("tick");
    if (allCollapsed) {
      setCollapsed({});
    } else {
      const next: Record<number, boolean> = {};
      safeBranches.forEach((_, idx) => {
        next[idx] = true;
      });
      setCollapsed(next);
    }
  };

  const renderSvg = (scaleFactor: number) => {
    const scaledW = Math.round(width * scaleFactor);
    const scaledH = Math.round(rows.totalHeight * scaleFactor);
    return (
      <svg
        className="cp-tb-svg"
        role="img"
        aria-label={block.title}
        viewBox={`0 0 ${width} ${rows.totalHeight}`}
        width={scaledW}
        height={scaledH}
      >
        {rows.items.map(({ bIdx, branch, yCenter, leaves }) => (
          <g key={`mm-b-${bIdx}`}>
            <path
              className={`cp-tb-mm-edge cp-tb-mm-tone-${branch.tone ?? "accent"}`}
              d={`M 164 ${rootY} C 202 ${rootY}, 202 ${yCenter}, 240 ${yCenter}`}
            />
            {leaves.map((leaf, lIdx) => (
              <path
                key={`mm-le-${lIdx}`}
                className={`cp-tb-mm-edge cp-tb-mm-tone-${branch.tone ?? "accent"}`}
                d={`M 412 ${yCenter} C 442 ${yCenter}, 442 ${leaf.y}, 470 ${leaf.y}`}
              />
            ))}
            <g
              role="button"
              tabIndex={0}
              className={`cp-tb-mm-branch cp-tb-mm-tone-${branch.tone ?? "accent"}`}
              aria-expanded={!collapsed[bIdx]}
              onClick={() => {
                triggerTactile("tick");
                setCollapsed((prev) => ({ ...prev, [bIdx]: !prev[bIdx] }));
                setSelected({ label: branch.label, detail: branch.detail || safeRoot.detail });
              }}
              onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
                if (ev.key === "Enter" || ev.key === " ") {
                  ev.preventDefault();
                  triggerTactile("tick");
                  setCollapsed((prev) => ({ ...prev, [bIdx]: !prev[bIdx] }));
                  setSelected({ label: branch.label, detail: branch.detail || safeRoot.detail });
                }
              }}
            >
              <title>{branch.label}</title>
              <rect x={240} y={yCenter - 16} width={172} height={32} rx={10} />
              <text x={326} y={yCenter + 4.5} textAnchor="middle">
                {collapsed[bIdx] ? "▸ " : "▾ "}
                {truncateVisualText(branch.label, 10.5)}
              </text>
            </g>
            {leaves.map((leaf, lIdx) => (
              <g
                key={`mm-l-${lIdx}`}
                role="button"
                tabIndex={0}
                className={`cp-tb-mm-leaf${selected.label === leaf.label ? " is-selected" : ""}`}
                onClick={() => {
                  triggerTactile("tick");
                  setSelected({ label: leaf.label, detail: leaf.detail });
                }}
                onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
                  if (ev.key === "Enter" || ev.key === " ") {
                    ev.preventDefault();
                    triggerTactile("tick");
                    setSelected({ label: leaf.label, detail: leaf.detail });
                  }
                }}
              >
                <title>{leaf.label}</title>
                <rect x={470} y={leaf.y - 14} width={274} height={28} rx={7} />
                <text x={482} y={leaf.y + 4}>
                  {truncateVisualText(leaf.label, 20.5)}
                </text>
              </g>
            ))}
          </g>
        ))}

        <g
          role="button"
          tabIndex={0}
          className="cp-tb-mm-root"
          onClick={() => {
            triggerTactile("tick");
            setSelected({ label: safeRoot.label, detail: safeRoot.detail });
          }}
          onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              triggerTactile("tick");
              setSelected({
                label: safeRoot.label,
                detail: safeRoot.detail,
              });
            }
          }}
        >
          <title>{safeRoot.label}</title>
          <rect x={12} y={rootY - 20} width={152} height={40} rx={12} />
          <text x={88} y={rootY + 5} textAnchor="middle">
            {truncateVisualText(safeRoot.label, 10.2)}
          </text>
        </g>
      </svg>
    );
  };

  return (
    <div className="cp-tb-mindmap">
      <VisualCanvasViewport
        title={block.title}
        badge={copy("概念导图", "Mindmap")}
        contentWidth={width}
        contentHeight={rows.totalHeight}
        testId="mindmap-canvas"
        fullscreenBtnTestId="mindmap-fullscreen-btn"
        english={english}
        toolbarActions={
          safeBranches.length > 1 ? (
            <button
              type="button"
              className="cp-tb-dagre-btn"
              data-testid="mindmap-toggle-all-btn"
              onClick={toggleAllBranches}
            >
              {allCollapsed ? copy("全部展开", "Expand all") : copy("全部收起", "Collapse all")}
            </button>
          ) : null
        }
        renderContent={({ isFullscreen, inlineScale }) => renderSvg(isFullscreen ? 1 : inlineScale)}
        renderFooter={() => (
          <div className="cp-tb-inspector cp-vp-mm-inspector" aria-live="polite">
            <span className="cp-tb-inspector-tag">{selected.label}</span>
            <span>
              {selected.detail ||
                copy(
                  "点击分支可折叠/展开，点击节点查看说明。",
                  "Click branches to fold/expand, or click nodes for details.",
                )}
            </span>
          </div>
        )}
      />
    </div>
  );
}
