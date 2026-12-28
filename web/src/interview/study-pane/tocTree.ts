import type { ParsedSectionInfo } from "./sections";

export interface HeadingParts {
  prefix: string | null;
  label: string;
}

export interface TocChapterNode {
  section: ParsedSectionInfo;
  parts: HeadingParts;
  children: Array<{
    section: ParsedSectionInfo;
    parts: HeadingParts;
  }>;
}

export interface TocTreeSummary {
  chapters: TocChapterNode[];
  chapterCount: number;
  totalCount: number;
  hasSubsections: boolean;
}

// Match Chinese chapter prefixes ("一、", "十二、") or numeric list prefixes ("2.1 ", "3.1.2 ", "1. ").
// Require whitespace or punctuation/CJK boundary after decimals so metric titles like "2.5x 加速" stay intact.
const CJK_NUM_PREFIX_RE = /^([一二三四五六七八九十百]+[、.．])\s*(.+)$/;
const DECIMAL_PREFIX_RE = /^(\d+(?:\.\d+)+[.)、]?|\d+[.)、])(?:\s+|(?![A-Za-z0-9%+-]))(.+)$/;

export function splitHeadingPrefix(rawTitle: string): HeadingParts {
  const trimmed = rawTitle.trim();
  const cjk = CJK_NUM_PREFIX_RE.exec(trimmed);
  if (cjk) {
    return { prefix: cjk[1], label: cjk[2].trim() };
  }
  const dec = DECIMAL_PREFIX_RE.exec(trimmed);
  if (dec) {
    return { prefix: dec[1].replace(/[.)、]$/, ""), label: dec[2].trim() };
  }
  return { prefix: null, label: trimmed };
}

export function buildTocTree(sections: ParsedSectionInfo[]): TocTreeSummary {
  const chapters: TocChapterNode[] = [];
  let hasSubsections = false;

  for (const sec of sections) {
    const parts = splitHeadingPrefix(sec.title);
    const current = chapters[chapters.length - 1];
    if (sec.level === 2 || !current || current.section.level !== 2) {
      chapters.push({
        section: sec,
        parts,
        children: [],
      });
    } else {
      hasSubsections = true;
      current.children.push({
        section: sec,
        parts,
      });
    }
  }

  return {
    chapters,
    chapterCount: chapters.length,
    totalCount: sections.length,
    hasSubsections,
  };
}
