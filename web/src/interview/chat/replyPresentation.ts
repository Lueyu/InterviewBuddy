import { useMemo } from "react";
import { stripDsmlMarkup } from "../kit/UnifiedProse";
import { presentReply, type Message } from "./model";

function format(message: Message, english: boolean) {
  const inventory = message.library_inventory;
  const citations = inventory
    ? message.sources?.filter(({ kind }) => kind !== "library_summary")
    : message.sources;
  const text = presentReply(stripDsmlMarkup(
    message.content.split(/(?:^|\n)```study-blocks\s*(?:\n|$)/, 1)[0],
  ), citations, english, message);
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
