import { useState } from "react";
import { BookOpen, ChevronDown } from "lucide-react";
import { useLocale } from "../../i18n";
import { stripDsmlMarkup, UnifiedProse } from "../kit/UnifiedProse";
import { CitationSourceItem } from "./CitationSourceItem";
import { stripInlineVisualAnchors } from "./inlineVisualPlan";
import type { ChatSource, Message } from "./model";

export interface InlineReferenceCardProps {
  message: Message;
  isDeveloper?: boolean;
  defaultOpen?: boolean;
}

function cleanMessageProse(content: string): string {
  const beforeFence = content.split(/(?:^|\n)```study-blocks\s*(?:\n|$)/, 1)[0];
  return stripInlineVisualAnchors(stripDsmlMarkup(beforeFence)).trim();
}

const QUESTION_REF_SOURCE_KINDS = new Set([
  "question",
  "library_question",
  "bank_question",
  "rubric",
  "reference",
  "knowledge_doc",
  "library_note",
  "teaching_guide",
]);

export function isQuestionLinkedReply(message: Message, pairedUser?: Message): boolean {
  if (message.status !== "completed") return false;
  if (message.agent_question_id || message.question_id) return true;
  if (message.exam_review) return true;
  if (pairedUser?.agent_question_id || pairedUser?.question_id) return true;
  const hasRefSources = Boolean(
    message.sources?.some((s) => QUESTION_REF_SOURCE_KINDS.has(String(s.kind || "").toLowerCase())),
  );
  if (hasRefSources) return true;
  if (pairedUser && /题目：|参考解析|评分要点|评分标准/i.test(pairedUser.content)) {
    return true;
  }
  return false;
}

export function InlineReferenceCard({
  message,
  isDeveloper = false,
  defaultOpen = false,
}: InlineReferenceCardProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const [expanded, setExpanded] = useState(defaultOpen);

  const sources: ChatSource[] = (message.sources ?? []).filter(
    (s) => s.kind !== "library_summary" && s.kind !== "user_memory",
  );
  const prose = cleanMessageProse(message.content);
  const rubricSources = sources.filter((s) => Boolean(s.text));

  if (!prose && sources.length === 0) return null;

  return (
    <section
      className={`cp-inline-ref-card${expanded ? " is-open" : ""}`}
      data-testid="inline-reference-card"
      data-message-id={message.id}
    >
      <button
        type="button"
        className="cp-inline-ref-toggle"
        data-testid={`inline-reference-toggle-${message.id}`}
        aria-expanded={expanded}
        onClick={() => setExpanded((cur) => !cur)}
      >
        <span className="cp-inline-ref-toggle-left">
          <BookOpen size={14} aria-hidden="true" />
          <span>{label("参考解析与评分要点", "Reference Explanation & Rubric Points")}</span>
          {sources.length > 0 && (
            <small className="cp-inline-ref-count cp-tabular">
              {label(`${sources.length} 条依据`, `${sources.length} refs`)}
            </small>
          )}
        </span>
        <ChevronDown
          size={14}
          className={`cp-inline-ref-caret${expanded ? " is-open" : ""}`}
          aria-hidden="true"
        />
      </button>

      {expanded && (
        <div className="cp-inline-ref-body" data-testid={`inline-reference-body-${message.id}`}>
          {rubricSources.length > 0 ? (
            <ul className="cp-inline-ref-sources">
              {rubricSources.map((source, idx) => (
                <li key={`${source.kind}:${source.id}:${idx}`} className="cp-inline-ref-source-item">
                  <CitationSourceItem source={source} isDeveloper={isDeveloper} />
                </li>
              ))}
            </ul>
          ) : prose ? (
            <div className="cp-inline-ref-prose">
              <UnifiedProse text={prose} allowLinks={false} />
            </div>
          ) : null}

          {rubricSources.length > 0 && prose && (
            <details className="cp-inline-ref-full-answer">
              <summary>{label("展开本轮完整作答解析", "Show full turn explanation")}</summary>
              <UnifiedProse text={prose} allowLinks={false} />
            </details>
          )}
        </div>
      )}
    </section>
  );
}

