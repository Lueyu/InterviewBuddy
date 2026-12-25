import { useState } from "react";
import type { StudyQuoteMeta } from "./model";

interface UserStudyQuoteCardProps {
  quote: StudyQuoteMeta;
  english: boolean;
  onJump?: (quote: StudyQuoteMeta) => void;
}

export function UserStudyQuoteCard({ quote, english, onJump }: UserStudyQuoteCardProps) {
  const excerpt = (quote.selected_excerpt || "").trim();
  const [expanded, setExpanded] = useState(false);

  if (!excerpt) return null;

  const copy = (zh: string, en: string) => (english ? en : zh);
  const tagLabel =
    quote.action === "explain_with_live_source"
      ? copy("引用源码", "Quoted source")
      : quote.action === "ask_diagram_node"
        ? copy("引用图示", "Quoted diagram")
        : copy("引用精讲", "Quoted lesson");

  const codeLoc = quote.code_ref?.path
    ? `${quote.code_ref.path}${quote.code_ref.symbol ? ` · ${quote.code_ref.symbol}` : ""}${quote.code_ref.start_line ? `:${quote.code_ref.start_line}` : ""}`
    : null;
  const locationText = codeLoc || quote.section_title || quote.note_title || null;
  const isLong = excerpt.length > 140 || excerpt.split(/\r?\n/).length > 3;
  const canJump = Boolean(onJump && quote.note_id);

  return (
    <div
      className="cp-user-study-quote"
      data-testid="user-message-study-quote"
      data-quote-action={quote.action ?? "ask_excerpt"}
    >
      <div className="cp-user-study-quote__head">
        <div className="cp-user-study-quote__meta">
          <span className="cp-user-study-quote__tag">{tagLabel}</span>
          {locationText ? (
            <span
              className={`cp-user-study-quote__loc${codeLoc ? " is-code" : ""}`}
              title={locationText}
            >
              {locationText}
            </span>
          ) : null}
        </div>
        {canJump ? (
          <button
            type="button"
            className="cp-user-study-quote__jump"
            data-testid="user-study-quote-jump"
            onClick={() => onJump?.(quote)}
          >
            {copy("定位原文", "Jump")}
          </button>
        ) : null}
      </div>
      <blockquote
        className={`cp-user-study-quote__body${isLong && !expanded ? " is-clamped" : ""}`}
      >
        {excerpt}
      </blockquote>
      {isLong ? (
        <button
          type="button"
          className="cp-user-study-quote__toggle"
          data-testid="user-study-quote-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          {expanded ? copy("收起引用", "Collapse") : copy("展开全文", "Show full quote")}
        </button>
      ) : null}
    </div>
  );
}
