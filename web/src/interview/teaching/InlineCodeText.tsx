import { Fragment } from "react";

/**
 * Pure React inline-code renderer (`...`) with zero raw HTML injection.
 * Converts markdown backtick spans inside structured visual cards into crisp code chips.
 */
export function InlineCodeText({ text }: { text: unknown }) {
  if (text == null || text === "") {
    return null;
  }
  const raw = String(text);
  if (!raw.includes("`")) {
    return <>{raw}</>;
  }

  const parts: Array<{ code: boolean; value: string }> = [];
  const re = /`([^`\n]+)`/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = re.exec(raw)) !== null) {
    if (match.index > lastIndex) {
      parts.push({ code: false, value: raw.slice(lastIndex, match.index) });
    }
    parts.push({ code: true, value: match[1] });
    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < raw.length) {
    parts.push({ code: false, value: raw.slice(lastIndex) });
  }

  if (parts.length === 0) {
    return <>{raw}</>;
  }

  return (
    <>
      {parts.map((part, idx) =>
        part.code ? (
          <code key={idx} className="cp-tb-inline-code">
            {part.value}
          </code>
        ) : (
          <Fragment key={idx}>{part.value}</Fragment>
        ),
      )}
    </>
  );
}
