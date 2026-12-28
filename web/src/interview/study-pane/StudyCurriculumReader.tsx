import { useEffect, useMemo, useRef, useState } from "react";
import { masteryStatusLabel, type CurriculumNoteDetail, type StudyCodeRef, type StudyTocItem } from "../../api/curriculum";
import { Icon } from "../kit/Icon";
import { UnifiedProse } from "../kit/UnifiedProse";
import type { JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import type { DiagramAskNodePayload } from "../teaching/DiagramCanvas";
import { InlineCodeText } from "../teaching/InlineCodeText";
import { TeachingBlockBody } from "../teaching/TeachingRenderers";
import "../teaching/teaching.css";
import { AnnotatedCodeBlock, type LiveSourceAskPayload } from "./AnnotatedCodeBlock";
import { MermaidCanvas } from "./MermaidCanvas";
import { SelectionAskPopover, type SelectionAskEvent } from "./SelectionAskPopover";
import { StudyEditorialToc } from "./StudyEditorialToc";
import { parseCurriculumMarkdown, type SelfCheckSpec } from "./sections";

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

      <p className="cp-sc-prompt">{spec.prompt}</p>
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

export function StudyCurriculumReader({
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
          <h1 className="cp-study-title">{note.title}</h1>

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
                  <AnnotatedCodeBlock
                    spec={seg.spec}
                    repoScanAllowed={repoScanAllowed}
                    liveDeviceOnline={liveDeviceOnline}
                    cloudSourceAllowed={cloudSourceAllowed}
                    onAsk={(payload) => handleCodeAsk(seg.section_id, payload)}
                    english={english}
                  />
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
                  <MermaidCanvas code={seg.code} english={english} />
                </div>
              );
            }
            if (seg.kind === "teaching-block") {
              const isSelfFramed =
                seg.block.type === "jd_battleground_card" ||
                seg.block.type === "coach_retake_card";
              return (
                <div
                  key={`tb-${idx}`}
                  data-section={seg.section_id ?? undefined}
                  className="cp-study-visual-seg"
                >
                  <div
                    className={`cp-tb-card${isSelfFramed ? " is-self-framed" : ""}`}
                    data-block-type={seg.block.type}
                  >
                    {!isSelfFramed ? (
                      <div className="cp-tb-card-head">
                        <strong>{seg.block.title}</strong>
                      </div>
                    ) : null}
                    <TeachingBlockBody
                      block={seg.block}
                      sources={[]}
                      onStartMock={onStartMock}
                      onRetest={onRetest}
                      onAskNode={(payload) => handleDiagramAskNode(seg.section_id, payload)}
                    />
                  </div>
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
