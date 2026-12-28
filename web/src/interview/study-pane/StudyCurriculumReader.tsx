import { Component, useEffect, useMemo, useRef, useState, type ErrorInfo, type ReactNode } from "react";
import { cleanCurriculumLessonTitle, masteryStatusLabel, type CurriculumNoteDetail, type StudyCodeRef, type StudyTocItem } from "../../api/curriculum";
import { Icon } from "../kit/Icon";
import { triggerTactile } from "../kit/tactileFeedback";
import { UnifiedProse } from "../kit/UnifiedProse";
import type { JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import type { DiagramAskNodePayload } from "../teaching/DiagramCanvas";
import { InlineCodeText } from "../teaching/InlineCodeText";
import { TeachingBlockBody } from "../teaching/TeachingRenderers";
import { blockCategoryMeta, type TeachingBlock } from "../teaching/teachingTypes";
import "../teaching/teaching.css";
import { AnnotatedCodeBlock, type LiveSourceAskPayload } from "./AnnotatedCodeBlock";
import { ExplorableHtmlFrame } from "./ExplorableHtmlFrame";
import { MermaidCanvas } from "./MermaidCanvas";
import { SelectionAskPopover, type SelectionAskEvent } from "./SelectionAskPopover";
import { StudyEditorialToc } from "./StudyEditorialToc";
import { parseCurriculumMarkdown, type SelfCheckSpec } from "./sections";

class StudyBlockErrorBoundary extends Component<
  { title?: string; english?: boolean; children: ReactNode },
  { hasError: boolean }
> {
  constructor(props: { title?: string; english?: boolean; children: ReactNode }) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError(): { hasError: boolean } {
    return { hasError: true };
  }

  componentDidCatch(_err: Error, _info: ErrorInfo): void {
    // Contained per-block failure so the rest of the lesson stays readable.
  }

  render() {
    if (this.state.hasError) {
      const msg = this.props.english
        ? `Unable to render visual block${this.props.title ? ` (${this.props.title})` : ""}. The rest of the lesson remains readable.`
        : `该视觉卡片渲染异常${this.props.title ? `（${this.props.title}）` : ""}，其余精讲正文不受影响。`;
      return (
        <div className="cp-study-block-error" role="status" data-testid="study-block-error-fallback">
          <Icon name="alert" size={14} />
          <span>{msg}</span>
        </div>
      );
    }
    return this.props.children;
  }
}

function StudyTeachingBlockCard({
  block,
  onStartMock,
  onRetest,
  onAskNode,
  english = false,
}: {
  block: TeachingBlock;
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
  onRetest?: (topic: string) => void;
  onAskNode?: (payload: DiagramAskNodePayload) => void;
  english?: boolean;
}) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const [zoom, setZoom] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const zoomTrigger = useRef<HTMLButtonElement>(null);

  const isSelfFramed =
    block.type === "jd_battleground_card" || block.type === "coach_retake_card";
  const isLayeredArchitecture =
    block.type === "diagram" &&
    block.kind === "layered_architecture" &&
    Array.isArray(block.layers) &&
    block.layers.length > 0;
  const hasBuiltInViewport =
    block.type === "mindmap" ||
    block.type === "formula_breakdown" ||
    (block.type === "diagram" && !isLayeredArchitecture);
  const meta = blockCategoryMeta(block, copy);

  const closeZoom = () => {
    dialogRef.current?.close?.();
    setZoom(false);
  };

  useEffect(() => {
    if (zoom && dialogRef.current && !dialogRef.current.open) {
      zoomTrigger.current?.focus({ preventScroll: true });
      dialogRef.current.showModal?.();
    }
  }, [zoom]);

  return (
    <div
      className={`cp-tb-card${isSelfFramed ? " is-self-framed" : ""}`}
      data-block-type={block.type}
    >
      {!isSelfFramed ? (
        <div className="cp-tb-card-head">
          <div className="cp-tb-card-title-wrap">
            <span className={`cp-tb-sec-pill cp-tb-sec-${meta.tone}`}>
              <Icon name={meta.icon} size={12} />
              <span>{meta.badgeLabel}</span>
            </span>
            <h4 className="cp-tb-card-title">{block.title}</h4>
          </div>
          {!hasBuiltInViewport ? (
            <button
              ref={zoomTrigger}
              type="button"
              className="cp-tb-zoom-btn"
              data-testid="study-tb-zoom-btn"
              aria-label={copy(`放大查看：${block.title}`, `Expand: ${block.title}`)}
              onClick={() => {
                triggerTactile("tick");
                setZoom(true);
              }}
            >
              {copy("放大", "Expand")}
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="cp-tb-card-body">
        <TeachingBlockBody
          block={block}
          sources={[]}
          onStartMock={onStartMock}
          onRetest={onRetest}
          onAskNode={onAskNode}
        />
      </div>

      {!isSelfFramed && block.summary ? (
        <footer className="cp-tb-card-foot">
          <p className="cp-tb-card-summary">
            <InlineCodeText text={block.summary} />
          </p>
        </footer>
      ) : null}

      {zoom ? (
        <dialog
          ref={dialogRef}
          className="cp-tb-dialog"
          aria-label={block.title}
          onClose={() => setZoom(false)}
          onClick={(ev) => {
            if (ev.target === dialogRef.current) {
              closeZoom();
            }
          }}
        >
          <div className="cp-tb-dialog-head">
            <div>
              <span className={`cp-tb-sec-pill cp-tb-sec-${meta.tone}`}>{meta.badgeLabel}</span>
              <h3>{block.title}</h3>
            </div>
            <button type="button" className="cp-tb-zoom-btn" onClick={closeZoom}>
              {copy("关闭", "Close")}
            </button>
          </div>
          <div className="cp-tb-dialog-body">
            <TeachingBlockBody
              block={block}
              sources={[]}
              onStartMock={
                onStartMock
                  ? (dur, b) => {
                      closeZoom();
                      onStartMock(dur, b);
                    }
                  : undefined
              }
              onRetest={
                onRetest
                  ? (topic) => {
                      closeZoom();
                      onRetest(topic);
                    }
                  : undefined
              }
              onAskNode={
                onAskNode
                  ? (payload) => {
                      closeZoom();
                      onAskNode(payload);
                    }
                  : undefined
              }
            />
            {block.summary ? (
              <p className="cp-tb-card-summary">
                <InlineCodeText text={block.summary} />
              </p>
            ) : null}
          </div>
        </dialog>
      ) : null}
    </div>
  );
}

export interface StudyPaneAskRequest {
  noteId: number;
  noteTitle: string;
  sectionId?: string | null;
  tocOutline: StudyTocItem[];
  quotedText: string;
  codeRef?: StudyCodeRef | null;
  action: "ask_excerpt" | "explain_with_live_source" | "ask_diagram_node";
}

function SelfCheckCard({
  spec,
  onAsk,
  english = false,
}: {
  spec: SelfCheckSpec;
  onAsk?: (quoted: string) => void;
  english?: boolean;
}) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const [revealed, setRevealed] = useState(false);

  return (
    <section className="cp-sc-card" data-testid="self-check-card">
      <div className="cp-sc-head">
        <span className="cp-sc-badge">
          <Icon name="target" size={13} />
          {spec.title || copy("口述自测遮罩", "Active Recall Check")}
        </span>
        <div className="cp-sc-head-actions">
          <button
            type="button"
            className="cp-sc-btn"
            data-testid="self-check-toggle-btn"
            onClick={() => setRevealed((v) => !v)}
          >
            {revealed ? copy("重新遮住", "Cover again") : copy("揭晓参考思路", "Reveal answer")}
          </button>
          {onAsk ? (
            <button
              type="button"
              className="cp-sc-btn is-accent"
              onClick={() => onAsk(spec.prompt)}
            >
              {copy("在对话中追问我", "Quiz me in chat")}
            </button>
          ) : null}
        </div>
      </div>

      <p className="cp-sc-prompt">
        <InlineCodeText text={spec.prompt} />
      </p>
      {spec.hint ? (
        <p className="cp-sc-hint">
          {copy("提示：", "Hint: ")}
          <InlineCodeText text={spec.hint} />
        </p>
      ) : null}

      <div
        className={`cp-sc-answer-box${revealed ? " is-revealed" : " is-masked"}`}
        role={revealed ? undefined : "button"}
        tabIndex={revealed ? undefined : 0}
        onClick={() => {
          if (!revealed) setRevealed(true);
        }}
        onKeyDown={(ev) => {
          if (!revealed && (ev.key === "Enter" || ev.key === " ")) {
            ev.preventDefault();
            setRevealed(true);
          }
        }}
      >
        <div className="cp-sc-answer-content">
          <UnifiedProse text={spec.answer} />
          {spec.key_points && spec.key_points.length > 0 ? (
            <ul className="cp-sc-keypoints">
              {spec.key_points.map((pt, idx) => (
                <li key={idx}>
                  <InlineCodeText text={pt} />
                </li>
              ))}
            </ul>
          ) : null}
        </div>
        {!revealed ? (
          <div className="cp-sc-cover-overlay">
            <Icon name="eye" size={15} />
            <span>{copy("先自己完整讲出核心权衡与数据，点击揭晓答案", "Speak your answer first, then click to reveal")}</span>
          </div>
        ) : null}
      </div>
    </section>
  );
}

interface StudyCurriculumReaderProps {
  note: CurriculumNoteDetail;
  activeSectionId?: string | null;
  onActiveSectionChange?: (sectionId: string) => void;
  repoScanAllowed: boolean;
  liveDeviceOnline: boolean;
  cloudSourceAllowed: boolean;
  onAsk: (req: StudyPaneAskRequest) => void;
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
  onRetest?: (topic: string) => void;
  english?: boolean;
}

export function StudyCurriculumReader(props: StudyCurriculumReaderProps) {
  if (props.note.content_format === "html_explorable") {
    return (
      <ExplorableHtmlFrame
        note={props.note}
        activeSectionId={props.activeSectionId}
        onAsk={props.onAsk}
        english={props.english}
      />
    );
  }
  return <MarkdownCurriculumReader {...props} />;
}

function MarkdownCurriculumReader({
  note,
  activeSectionId,
  onActiveSectionChange,
  repoScanAllowed,
  liveDeviceOnline,
  cloudSourceAllowed,
  onAsk,
  onStartMock,
  onRetest,
  english = false,
}: StudyCurriculumReaderProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const readerRef = useRef<HTMLDivElement>(null);
  const programmaticScrollUntilRef = useRef<number>(0);
  const [highlightedSec, setHighlightedSec] = useState<string | null>(activeSectionId ?? null);

  const parsed = useMemo(() => parseCurriculumMarkdown(note.body), [note.body]);
  const tocOutline = useMemo<StudyTocItem[]>(
    () => parsed.sections.slice(0, 24).map((s) => ({ id: s.section_id, title: s.title })),
    [parsed.sections],
  );
  const displayTitle = cleanCurriculumLessonTitle(note.title) || note.title;

  // Reset active section when switching lessons without an explicit deep-link target
  useEffect(() => {
    if (!activeSectionId) {
      setHighlightedSec(parsed.sections[0]?.section_id ?? null);
    }
  }, [note.id, activeSectionId, parsed.sections]);

  // Passive scroll-spy tracking reading position across lesson headings
  useEffect(() => {
    const root = readerRef.current;
    if (!root || parsed.sections.length === 0 || typeof IntersectionObserver === "undefined") return;
    const headings = Array.from(root.querySelectorAll<HTMLElement>(".cp-study-heading[data-section]"));
    if (headings.length === 0) return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (Date.now() < programmaticScrollUntilRef.current) return;
        const visible = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        const topHeading = visible[0]?.target as HTMLElement | undefined;
        const secId = topHeading?.dataset.section;
        if (secId) {
          setHighlightedSec(secId);
        }
      },
      {
        root,
        rootMargin: "-8% 0px -74% 0px",
        threshold: [0, 1],
      },
    );

    for (const heading of headings) observer.observe(heading);
    return () => observer.disconnect();
  }, [note.id, parsed.sections]);

  // Scroll & flash-highlight whenever URL/AI specifies a target section
  useEffect(() => {
    if (!activeSectionId || !readerRef.current) return;
    setHighlightedSec(activeSectionId);
    programmaticScrollUntilRef.current = Date.now() + 700;
    const el = readerRef.current.querySelector<HTMLElement>(
      `[data-section="${CSS.escape(activeSectionId)}"]`,
    );
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
      el.classList.add("cp-sec-flash");
      const timer = window.setTimeout(() => el.classList.remove("cp-sec-flash"), 2000);
      return () => window.clearTimeout(timer);
    }
  }, [activeSectionId, note.id]);

  const jumpToSection = (sectionId: string) => {
    setHighlightedSec(sectionId);
    programmaticScrollUntilRef.current = Date.now() + 700;
    onActiveSectionChange?.(sectionId);
    const el = readerRef.current?.querySelector<HTMLElement>(
      `[data-section="${CSS.escape(sectionId)}"]`,
    );
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  };

  const handleSelectionAsk = (ev: SelectionAskEvent) => {
    onAsk({
      noteId: note.id,
      noteTitle: note.title,
      sectionId: ev.sectionId ?? highlightedSec ?? parsed.sections[0]?.section_id ?? null,
      tocOutline,
      quotedText: ev.quotedText,
      codeRef: ev.codeRef ?? null,
      action: ev.action,
    });
  };

  const handleCodeAsk = (sectionId: string | null, payload: LiveSourceAskPayload) => {
    onAsk({
      noteId: note.id,
      noteTitle: note.title,
      sectionId: sectionId ?? highlightedSec ?? null,
      tocOutline,
      quotedText: payload.quotedText,
      codeRef: payload.codeRef ?? null,
      action: payload.action,
    });
  };

  const handleDiagramAskNode = (sectionId: string | null, payload: DiagramAskNodePayload) => {
    const quoted = payload.detail
      ? `【架构图节点：${payload.nodeLabel}】${payload.detail}`
      : `【架构图：${payload.title}】节点：${payload.nodeLabel}`;
    onAsk({
      noteId: note.id,
      noteTitle: note.title,
      sectionId: sectionId ?? highlightedSec ?? null,
      tocOutline,
      quotedText: quoted,
      codeRef: payload.codeRef ?? null,
      action: "ask_diagram_node",
    });
  };

  return (
    <div className="cp-study-reader-scroll" ref={readerRef} data-testid="study-curriculum-reader">
      <SelectionAskPopover
        containerRef={readerRef}
        repoScanAllowed={repoScanAllowed}
        liveDeviceOnline={liveDeviceOnline}
        cloudSourceAllowed={cloudSourceAllowed}
        onAsk={handleSelectionAsk}
        english={english}
      />

      <article className="cp-study-article">
        <header className="cp-study-hero">
          <div className="cp-study-hero-meta">
            {note.order_no != null ? (
              <span className="cp-study-kicker cp-tabular">
                {copy(`第 ${note.order_no} 讲`, `Lesson ${note.order_no}`)}
              </span>
            ) : null}
            <span className={`cp-study-status-pill is-${(note.mastery_status || "UNSTARTED").toLowerCase()}`}>
              {masteryStatusLabel(note.mastery_status, english)}
            </span>
            {note.source_repo ? (
              <span className="cp-study-repo-pill">
                <Icon name="git-branch" size={12} />
                {note.source_repo}
              </span>
            ) : null}
          </div>
          <h1 className="cp-study-title">{displayTitle}</h1>

          <StudyEditorialToc
            sections={parsed.sections}
            activeSectionId={highlightedSec}
            onJump={jumpToSection}
            noteId={note.id}
            english={english}
          />
        </header>

        <div className="cp-study-body">
          {parsed.segments.map((seg, idx) => {
            if (seg.kind === "heading") {
              const Tag = seg.level === 2 ? "h2" : "h3";
              return (
                <Tag
                  key={`h-${seg.section_id}-${idx}`}
                  data-section={seg.section_id}
                  className={`cp-study-heading cp-study-h${seg.level}`}
                >
                  <InlineCodeText text={seg.title} />
                </Tag>
              );
            }
            if (seg.kind === "prose") {
              return (
                <div
                  key={`p-${idx}`}
                  data-section={seg.section_id ?? undefined}
                  className="cp-study-prose-seg"
                >
                  <UnifiedProse text={seg.markdown} allowLinks />
                </div>
              );
            }
            if (seg.kind === "code-walkthrough") {
              return (
                <div
                  key={`cw-${idx}`}
                  data-section={seg.section_id ?? undefined}
                  className="cp-study-visual-seg"
                >
                  <StudyBlockErrorBoundary title={seg.spec.title || seg.spec.code_ref?.path} english={english}>
                    <AnnotatedCodeBlock
                      spec={seg.spec}
                      repoScanAllowed={repoScanAllowed}
                      liveDeviceOnline={liveDeviceOnline}
                      cloudSourceAllowed={cloudSourceAllowed}
                      onAsk={(payload) => handleCodeAsk(seg.section_id, payload)}
                      english={english}
                    />
                  </StudyBlockErrorBoundary>
                </div>
              );
            }
            if (seg.kind === "mermaid") {
              return (
                <div
                  key={`mmd-${idx}`}
                  data-section={seg.section_id ?? undefined}
                  className="cp-study-visual-seg"
                >
                  <StudyBlockErrorBoundary title="Mermaid" english={english}>
                    <MermaidCanvas code={seg.code} english={english} />
                  </StudyBlockErrorBoundary>
                </div>
              );
            }
            if (seg.kind === "teaching-block") {
              return (
                <div
                  key={`tb-${idx}`}
                  data-section={seg.section_id ?? undefined}
                  className="cp-study-visual-seg"
                >
                  <StudyBlockErrorBoundary title={seg.block.title} english={english}>
                    <StudyTeachingBlockCard
                      block={seg.block}
                      onStartMock={onStartMock}
                      onRetest={onRetest}
                      onAskNode={(payload) => handleDiagramAskNode(seg.section_id, payload)}
                      english={english}
                    />
                  </StudyBlockErrorBoundary>
                </div>
              );
            }
            return (
              <div
                key={`sc-${idx}`}
                data-section={seg.section_id ?? undefined}
                className="cp-study-visual-seg"
              >
                <SelfCheckCard
                  spec={seg.spec}
                  english={english}
                  onAsk={(prompt) =>
                    onAsk({
                      noteId: note.id,
                      noteTitle: note.title,
                      sectionId: seg.section_id ?? highlightedSec ?? null,
                      tocOutline,
                      quotedText: `【自测追问】${prompt}`,
                      action: "ask_excerpt",
                    })
                  }
                />
              </div>
            );
          })}
        </div>
      </article>
    </div>
  );
}
