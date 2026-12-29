import { useMemo } from "react";
import { stripDsmlMarkup } from "../kit/UnifiedProse";
import { presentReply, type Message } from "./model";
import { stripInlineVisualAnchors } from "./inlineVisualPlan";

export function formatReplySegment(
  rawSegment: string,
  message: Message,
  citations: Message["sources"] | undefined,
  english: boolean,
): string {
  return presentReply(
    stripDsmlMarkup(rawSegment.split(/(?:^|\n)```study-blocks\s*(?:\n|$)/, 1)[0]),
    citations,
    english,
    message,
  );
}

function format(message: Message, english: boolean) {
  const inventory = message.library_inventory;
  const citations = inventory
    ? message.sources?.filter(({ kind }) => kind !== "library_summary")
    : message.sources;
  const cleanedRaw = stripInlineVisualAnchors(
    message.content.split(/(?:^|\n)```study-blocks\s*(?:\n|$)/, 1)[0],
    message.status === "generating",
  );
  const text = formatReplySegment(cleanedRaw, message, citations, english);
  return { citations, text };
}

export function useReplyPresentation(history: Message[] | undefined, english: boolean) {
  // Stream events overlay one message, leaving the immutable session history
  // untouched. Keep the cache within this conversation and language.
  const saved = useMemo(() => history?.map(message =>
    message.role === "assistant" && message.status !== "generating"
      ? format(message, english) : undefined,
  ), [history, english]);

  return (message: Message, index: number) => saved?.[index] ?? format(message, english);
}
