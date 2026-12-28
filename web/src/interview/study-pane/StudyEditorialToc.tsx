import { useEffect, useId, useMemo, useState } from "react";
import { InlineCodeText } from "../teaching/InlineCodeText";
import type { ParsedSectionInfo } from "./sections";
import { buildTocTree } from "./tocTree";

interface StudyEditorialTocProps {
  sections: ParsedSectionInfo[];
  activeSectionId: string | null;
  onJump: (sectionId: string) => void;
  noteId: number;
  english?: boolean;
}

function isNarrowViewport(): boolean {
  if (typeof window === "undefined") return false;
  return window.innerWidth <= 768;
}

export function StudyEditorialToc({
  sections,
  activeSectionId,
  onJump,
  noteId,
  english = false,
}: StudyEditorialTocProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const listId = useId();
  const [expanded, setExpanded] = useState<boolean>(() => !isNarrowViewport());

  useEffect(() => {
    setExpanded(!isNarrowViewport());
  }, [noteId]);

  const tree = useMemo(() => buildTocTree(sections), [sections]);
  const effectiveActiveId = activeSectionId ?? sections[0]?.section_id ?? null;

  if (sections.length === 0) return null;

  const metaSummary = tree.hasSubsections
    ? copy(
        `${tree.chapterCount} 章 · ${tree.totalCount} 节`,
        `${tree.chapterCount} ch · ${tree.totalCount} sec`,
      )
    : copy(`${tree.totalCount} 节`, `${tree.totalCount} sections`);

  const handleSelect = (sectionId: string) => {
    if (isNarrowViewport()) {
      setExpanded(false);
      // Defer scroll until after the collapsed TOC commits layout so headings don't shift mid-scroll.
      if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
        window.requestAnimationFrame(() => {
          window.requestAnimationFrame(() => onJump(sectionId));
        });
      } else {
        onJump(sectionId);
      }
      return;
    }
    onJump(sectionId);
  };

  return (
    <nav
      className={`cp-study-toc${expanded ? " is-expanded" : " is-collapsed"}`}
      aria-label={copy("本讲目录", "Lesson outline")}
      data-testid="study-editorial-toc"
      data-expanded={expanded ? "true" : "false"}
    >
      <button
        type="button"
        className="cp-study-toc-head"
        aria-expanded={expanded}
        aria-controls={listId}
        data-testid="study-toc-toggle"
        onClick={() => setExpanded((prev) => !prev)}
      >
        <span className="cp-study-toc-head-left">
          <svg
            className="cp-study-toc-icon"
            width="15"
            height="15"
            viewBox="0 0 16 16"
            fill="none"
            aria-hidden="true"
          >
            <path
              d="M5.5 4h8M5.5 8h8M5.5 12h6M2.5 4h.5M2.5 8h.5M2.5 12h.5"
              stroke="currentColor"
              strokeWidth="1.45"
              strokeLinecap="round"
            />
          </svg>
          <span className="cp-study-toc-label">{copy("本讲目录", "Contents")}</span>
          <span className="cp-study-toc-count cp-tabular">{metaSummary}</span>
        </span>
        <span className="cp-study-toc-toggle-text">
          <span>{expanded ? copy("收起", "Hide") : copy("展开", "Show")}</span>
          <svg
            className="cp-study-toc-chevron"
            width="14"
            height="14"
            viewBox="0 0 14 14"
            fill="none"
            aria-hidden="true"
          >
            <path
              d="M3.5 5.25L7 8.75l3.5-3.5"
              stroke="currentColor"
              strokeWidth="1.45"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </span>
      </button>

      {expanded ? (
        <ol id={listId} className="cp-study-toc-tree">
          {tree.chapters.map((chapter) => {
            const chapterActive = effectiveActiveId === chapter.section.section_id;
            return (
              <li key={chapter.section.section_id} className="cp-study-toc-group">
                <button
                  type="button"
                  className={`cp-study-toc-chapter${chapterActive ? " is-active" : ""}`}
                  aria-current={chapterActive ? "location" : undefined}
                  data-toc-section={chapter.section.section_id}
                  onClick={() => handleSelect(chapter.section.section_id)}
                >
                  <span className="cp-study-toc-dot" aria-hidden="true" />
                  {chapter.parts.prefix ? (
                    <span className="cp-study-toc-ch-num cp-tabular">{chapter.parts.prefix}</span>
                  ) : null}
                  <span className="cp-study-toc-text">
                    <InlineCodeText text={chapter.parts.label} />
                  </span>
                </button>

                {chapter.children.length > 0 ? (
                  <ol className="cp-study-toc-sublist">
                    {chapter.children.map((sub) => {
                      const subActive = effectiveActiveId === sub.section.section_id;
                      return (
                        <li key={sub.section.section_id} className="cp-study-toc-subitem">
                          <button
                            type="button"
                            className={`cp-study-toc-sub${subActive ? " is-active" : ""}`}
                            aria-current={subActive ? "location" : undefined}
                            data-toc-section={sub.section.section_id}
                            onClick={() => handleSelect(sub.section.section_id)}
                          >
                            <span className="cp-study-toc-sub-num cp-tabular" aria-hidden={!sub.parts.prefix}>
                              {sub.parts.prefix ?? "·"}
                            </span>
                            <span className="cp-study-toc-text">
                              <InlineCodeText text={sub.parts.label} />
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ol>
                ) : null}
              </li>
            );
          })}
        </ol>
      ) : null}
    </nav>
  );
}
