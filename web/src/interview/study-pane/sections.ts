import type { TeachingBlock } from "../teaching/teachingTypes";
import type { WalkthroughAnnotation, WalkthroughBlockSpec } from "./AnnotatedCodeBlock";

export interface ParsedSectionInfo {
  section_id: string;
  title: string;
  level: 2 | 3;
  start_line: number;
}

export interface SelfCheckSpec {
  title?: string;
  prompt: string;
  hint?: string;
  answer: string;
  key_points?: string[];
}

export type CurriculumSegment =
  | { kind: "heading"; section_id: string; level: 2 | 3; title: string }
  | { kind: "prose"; markdown: string; section_id: string | null }
  | { kind: "code-walkthrough"; spec: WalkthroughBlockSpec; section_id: string | null }
  | { kind: "mermaid"; code: string; section_id: string | null }
  | { kind: "teaching-block"; block: TeachingBlock; section_id: string | null }
  | { kind: "self-check"; spec: SelfCheckSpec; section_id: string | null };

const HEADING_RE = /^(#{2,3})\s+(.+?)\s*$/;
const EXPLICIT_ID_RE = /\s*\{#([A-Za-z0-9][A-Za-z0-9_.-]{0,79})\}\s*$/;
const FENCE_OPEN_RE = /^\s*(`{3,}|~{3,})\s*([^\s`~]*)(.*)$/;
const ASCII_SLUG_RE = /[^a-z0-9]+/g;

function makeSectionId(rawTitle: string, ordinal: number, seen: Set<string>): { id: string; title: string } {
  const explicit = EXPLICIT_ID_RE.exec(rawTitle);
  let secId: string;
  let cleanTitle: string;
  if (explicit) {
    secId = explicit[1].trim();
    cleanTitle = rawTitle.replace(EXPLICIT_ID_RE, "").trim();
  } else {
    cleanTitle = rawTitle.trim();
    const asciiSlug = cleanTitle
      .toLowerCase()
      .replace(ASCII_SLUG_RE, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 40);
    secId = asciiSlug ? `sec_${ordinal}_${asciiSlug}` : `sec_${ordinal}`;
  }
  let candidate = secId;
  let suffix = 2;
  while (seen.has(candidate)) {
    candidate = `${secId}_${suffix}`;
    suffix += 1;
  }
  seen.add(candidate);
  return { id: candidate, title: cleanTitle || `Section ${ordinal}` };
}

function parseSelfCheck(raw: string): SelfCheckSpec | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed) as Partial<SelfCheckSpec>;
      if (parsed && typeof parsed.prompt === "string" && typeof parsed.answer === "string") {
        return {
          title: typeof parsed.title === "string" ? parsed.title : undefined,
          prompt: parsed.prompt,
          hint: typeof parsed.hint === "string" ? parsed.hint : undefined,
          answer: parsed.answer,
          key_points: Array.isArray(parsed.key_points)
            ? parsed.key_points.filter((v): v is string => typeof v === "string")
            : undefined,
        };
      }
    } catch {
      /* fall through to plain text parser */
    }
  }
  const parts = trimmed.split(/\n---\n|\n(?:A|答|参考答案)[:：]\s*/);
  if (parts.length >= 2) {
    const prompt = parts[0].replace(/^(?:Q|问|题目)[:：]\s*/i, "").trim();
    const answer = parts.slice(1).join("\n").trim();
    if (prompt && answer) {
      return { prompt, answer };
    }
  }
  return null;
}

const VALID_TEACHING_TYPES = new Set([
  "analogy_card",
  "diagram",
  "table",
  "step_stepper",
  "demo",
  "interactive_lab",
  "code_block",
  "chart",
  "micro_check",
  "interview_playbook",
  "formula_breakdown",
  "mindmap",
  "coach_retake_card",
  "jd_battleground_card",
]);

function parseTeachingBlock(raw: string, fallbackId: string): TeachingBlock | null {
  try {
    const obj = JSON.parse(raw) as Record<string, unknown>;
    if (!obj || typeof obj !== "object") return null;
    if (typeof obj.type !== "string" || !VALID_TEACHING_TYPES.has(obj.type)) return null;
    if (typeof obj.id !== "string" || !obj.id.trim()) {
      obj.id = fallbackId;
    }
    if (typeof obj.title !== "string" || !obj.title.trim()) {
      obj.title = obj.type;
    }
    return obj as unknown as TeachingBlock;
  } catch {
    return null;
  }
}

const VALID_ANNOTATION_TONES = new Set(["accent", "pass", "warn", "risk"]);
const POSITIVE_LINE_RANGE_RE = /^L?(\d+)(?:\s*[-–~]\s*L?(\d+))?$/i;

function normalizeLineSpecString(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  const match = POSITIVE_LINE_RANGE_RE.exec(trimmed);
  if (!match) return "";
  const start = Number(match[1]);
  const end = match[2] ? Number(match[2]) : start;
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 1 || end < 1) {
    return "";
  }
  return trimmed;
}

export function normalizeWalkthroughAnnotations(raw: unknown): WalkthroughAnnotation[] {
  if (!Array.isArray(raw)) return [];
  const normalized: WalkthroughAnnotation[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const rec = item as Record<string, unknown>;

    let lines = "";
    if (typeof rec.lines === "string" && rec.lines.trim()) {
      lines = normalizeLineSpecString(rec.lines);
    } else if (typeof rec.lines === "number" && Number.isFinite(rec.lines) && Math.trunc(rec.lines) >= 1) {
      lines = `L${Math.trunc(rec.lines)}`;
    } else if (typeof rec.line === "number" && Number.isFinite(rec.line) && Math.trunc(rec.line) >= 1) {
      lines = `L${Math.trunc(rec.line)}`;
    } else if (typeof rec.line === "string" && rec.line.trim()) {
      const cleaned = normalizeLineSpecString(rec.line);
      lines = cleaned ? (/^L/i.test(cleaned) ? cleaned : `L${cleaned}`) : "";
    } else if (
      typeof rec.start_line === "number" &&
      Number.isFinite(rec.start_line) &&
      Math.trunc(rec.start_line) >= 1
    ) {
      const start = Math.trunc(rec.start_line);
      if (
        typeof rec.end_line === "number" &&
        Number.isFinite(rec.end_line) &&
        Math.trunc(rec.end_line) >= 1 &&
        Math.trunc(rec.end_line) !== start
      ) {
        const lo = Math.min(start, Math.trunc(rec.end_line));
        const hi = Math.max(start, Math.trunc(rec.end_line));
        lines = `L${lo}-L${hi}`;
      } else {
        lines = `L${start}`;
      }
    }

    const title =
      typeof rec.title === "string" && rec.title.trim()
        ? rec.title.trim()
        : typeof rec.label === "string" && rec.label.trim()
          ? rec.label.trim()
          : "";
    const body =
      typeof rec.body === "string" && rec.body.trim()
        ? rec.body.trim()
        : typeof rec.explanation === "string" && rec.explanation.trim()
          ? rec.explanation.trim()
          : typeof rec.text === "string" && rec.text.trim()
            ? rec.text.trim()
            : "";

    if (!lines && !title && !body) continue;

    const tone =
      typeof rec.tone === "string" && VALID_ANNOTATION_TONES.has(rec.tone)
        ? (rec.tone as WalkthroughAnnotation["tone"])
        : undefined;

    normalized.push({ lines, title, body, ...(tone ? { tone } : {}) });
  }
  return normalized;
}

function parseWalkthroughSpec(raw: string): WalkthroughBlockSpec | null {
  try {
    const obj = JSON.parse(raw) as Partial<WalkthroughBlockSpec>;
    if (!obj || typeof obj !== "object" || typeof obj.code !== "string") return null;
    return {
      title: typeof obj.title === "string" ? obj.title : undefined,
      language: typeof obj.language === "string" ? obj.language : undefined,
      code: obj.code,
      start_line: typeof obj.start_line === "number" ? obj.start_line : undefined,
      code_ref: obj.code_ref && typeof obj.code_ref.path === "string" ? obj.code_ref : undefined,
      annotations: normalizeWalkthroughAnnotations(obj.annotations),
    };
  } catch {
    return null;
  }
}

/**
 * Deterministic Markdown parser matching backend `sections.py` 1:1.
 * Extracts H2/H3 heading anchors (with `{#section_id}` support) and rich visual fenced blocks.
 */
export function parseCurriculumMarkdown(markdown: string): {
  sections: ParsedSectionInfo[];
  segments: CurriculumSegment[];
} {
  if (!markdown) return { sections: [], segments: [] };
  const lines = markdown.replace(/\r\n/g, "\n").split("\n");
  const sections: ParsedSectionInfo[] = [];
  const segments: CurriculumSegment[] = [];
  const seenIds = new Set<string>();
  let proseBuf: string[] = [];
  let currentSectionId: string | null = null;
  let headingOrdinal = 0;
  let blockSeq = 0;

  const flushProse = () => {
    const text = proseBuf.join("\n").trim();
    proseBuf = [];
    if (text) {
      segments.push({ kind: "prose", markdown: text, section_id: currentSectionId });
    }
  };

  let idx = 0;
  while (idx < lines.length) {
    const line = lines[idx];
    const fenceOpen = FENCE_OPEN_RE.exec(line);
    if (fenceOpen) {
      const marker = fenceOpen[1];
      const fenceChar = marker[0];
      const fenceLen = marker.length;
      const lang = (fenceOpen[2] || "").trim().toLowerCase();

      // Find matching closing fence
      const innerLines: string[] = [];
      let closeIdx = idx + 1;
      while (closeIdx < lines.length) {
        const candidate = lines[closeIdx];
        const closeMatch = candidate.match(/^\s*(`{3,}|~{3,})\s*$/);
        if (closeMatch && closeMatch[1][0] === fenceChar && closeMatch[1].length >= fenceLen) {
          break;
        }
        innerLines.push(candidate);
        closeIdx += 1;
      }

      const rawInner = innerLines.join("\n");
      const isSpecial =
        lang === "code-walkthrough" ||
        lang === "mermaid" ||
        lang === "teaching-block" ||
        lang === "self-check";

      if (isSpecial) {
        blockSeq += 1;
        if (lang === "mermaid" && rawInner.trim()) {
          flushProse();
          segments.push({ kind: "mermaid", code: rawInner, section_id: currentSectionId });
          idx = closeIdx + 1;
          continue;
        }
        if (lang === "code-walkthrough") {
          const spec = parseWalkthroughSpec(rawInner);
          if (spec) {
            flushProse();
            segments.push({ kind: "code-walkthrough", spec, section_id: currentSectionId });
            idx = closeIdx + 1;
            continue;
          }
        }
        if (lang === "teaching-block") {
          const block = parseTeachingBlock(rawInner, `cur-tb-${blockSeq}`);
          if (block) {
            flushProse();
            segments.push({ kind: "teaching-block", block, section_id: currentSectionId });
            idx = closeIdx + 1;
            continue;
          }
        }
        if (lang === "self-check") {
          const spec = parseSelfCheck(rawInner);
          if (spec) {
            flushProse();
            segments.push({ kind: "self-check", spec, section_id: currentSectionId });
            idx = closeIdx + 1;
            continue;
          }
        }
      }

      // Standard code fence or unparseable special fence -> keep verbatim in prose buffer
      proseBuf.push(line);
      for (let k = idx + 1; k <= Math.min(closeIdx, lines.length - 1); k += 1) {
        proseBuf.push(lines[k]);
      }
      idx = closeIdx + 1;
      continue;
    }

    const headingMatch = HEADING_RE.exec(line);
    if (headingMatch) {
      flushProse();
      headingOrdinal += 1;
      const level = headingMatch[1].length as 2 | 3;
      const { id, title } = makeSectionId(headingMatch[2], headingOrdinal, seenIds);
      currentSectionId = id;
      sections.push({ section_id: id, title, level, start_line: idx + 1 });
      segments.push({ kind: "heading", section_id: id, level, title });
      idx += 1;
      continue;
    }

    proseBuf.push(line);
    idx += 1;
  }

  flushProse();
  return { sections, segments };
}
