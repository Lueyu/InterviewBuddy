import { useMemo, useState } from "react";
import { useCopy } from "./examState";

interface DiffLine {
  kind: "same" | "add" | "del";
  text: string;
  leftNo: number | null;
  rightNo: number | null;
}

function stripHtmlTags(raw: string): string {
  // Reference answers sometimes store lightweight HTML (<pre><code>...</code></pre>)
  if (!/<[a-z][\s\S]*>/i.test(raw)) return raw;
  return raw
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<\/(p|div|li|pre|code|h[1-6])>/gi, "\n")
    .replace(/<[^>]+>/g, "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .trim();
}

export function computeLineDiff(mineRaw: string, refRaw: string): DiffLine[] {
  const a = mineRaw.replace(/\r\n/g, "\n").split("\n");
  const b = stripHtmlTags(refRaw).replace(/\r\n/g, "\n").split("\n");
  const maxLines = 250;
  const aSlice = a.slice(0, maxLines);
  const bSlice = b.slice(0, maxLines);
  const m = aSlice.length;
  const n = bSlice.length;

  // Classic DP LCS on bounded line arrays
  const dp: number[][] = Array.from({ length: m + 1 }, () => new Array<number>(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      if (aSlice[i] === bSlice[j]) {
        dp[i][j] = dp[i + 1][j + 1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
  }

  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  let leftNo = 1;
  let rightNo = 1;
  while (i < m && j < n) {
    if (aSlice[i] === bSlice[j]) {
      out.push({ kind: "same", text: aSlice[i], leftNo: leftNo++, rightNo: rightNo++ });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      out.push({ kind: "del", text: aSlice[i], leftNo: leftNo++, rightNo: null });
      i++;
    } else {
      out.push({ kind: "add", text: bSlice[j], leftNo: null, rightNo: rightNo++ });
      j++;
    }
  }
  while (i < m) {
    out.push({ kind: "del", text: aSlice[i++], leftNo: leftNo++, rightNo: null });
  }
  while (j < n) {
    out.push({ kind: "add", text: bSlice[j++], leftNo: null, rightNo: rightNo++ });
  }
  return out;
}

export function CodeDiffView({
  myCode,
  referenceCode,
  language,
}: {
  myCode: string;
  referenceCode?: string | null;
  language?: string | null;
}) {
  const copy = useCopy();
  const [mode, setMode] = useState<"diff" | "side">("diff");
  const [onlyChanges, setOnlyChanges] = useState(false);

  const cleanRef = useMemo(
    () => (referenceCode ? stripHtmlTags(referenceCode) : ""),
    [referenceCode],
  );
  const diffLines = useMemo(
    () => (cleanRef ? computeLineDiff(myCode || "", cleanRef) : []),
    [myCode, cleanRef],
  );

  const stats = useMemo(() => {
    let added = 0;
    let removed = 0;
    for (const line of diffLines) {
      if (line.kind === "add") added += 1;
      else if (line.kind === "del") removed += 1;
    }
    return { added, removed };
  }, [diffLines]);

  const visibleDiffLines = useMemo(
    () => (onlyChanges ? diffLines.filter((line) => line.kind !== "same") : diffLines),
    [diffLines, onlyChanges],
  );

  return (
    <div className="cp-code-diff" data-testid="exam-code-diff-view">
      <div className="cp-code-diff-head">
        <div className="cp-code-diff-meta">
          <strong>{copy("代码对照", "Code comparison")}</strong>
          {language && <span className="cp-code-diff-lang">{language}</span>}
          <span className="cp-code-diff-honest" title={copy("遵循 ADR-0007，不运行用户代码，按评分细则静态评审", "Per ADR-0007, static rubric review without code execution")}>
            {copy("按评分标准检查 · 未运行代码", "Reviewed against criteria · Code was not run")}
          </span>
        </div>
        {cleanRef && (
          <div className="cp-code-diff-controls">
            <span className="cp-code-diff-stat cp-tabular">
              <span className="is-del">-{stats.removed}</span>{" "}
              <span className="is-add">+{stats.added}</span>
            </span>
            {mode === "diff" && (
              <button
                type="button"
                className={`cp-code-diff-tab${onlyChanges ? " is-active" : ""}`}
                data-testid="diff-only-changes-toggle"
                aria-pressed={onlyChanges}
                onClick={() => setOnlyChanges((cur) => !cur)}
              >
                {copy("仅看差异", "Changes only")}
              </button>
            )}
            <button
              type="button"
              className={`cp-code-diff-tab${mode === "diff" ? " is-active" : ""}`}
              onClick={() => setMode("diff")}
            >
              {copy("行级 Diff", "Unified diff")}
            </button>
            <button
              type="button"
              className={`cp-code-diff-tab${mode === "side" ? " is-active" : ""}`}
              onClick={() => setMode("side")}
            >
              {copy("双栏对照", "Side-by-side")}
            </button>
          </div>
        )}
      </div>

      {!cleanRef ? (
        <pre className="cp-code-diff-single">
          <code>{myCode || copy("（本题未提交代码）", "(No code submitted)")}</code>
        </pre>
      ) : mode === "side" ? (
        <div className="cp-code-diff-split">
          <div className="cp-code-diff-pane">
            <div className="cp-code-diff-pane-title">{copy("我的提交", "My submission")}</div>
            <pre>
              <code>{myCode || copy("（未提交代码）", "(No submission)")}</code>
            </pre>
          </div>
          <div className="cp-code-diff-pane">
            <div className="cp-code-diff-pane-title">{copy("参考实现", "Reference implementation")}</div>
            <pre>
              <code>{cleanRef}</code>
            </pre>
          </div>
        </div>
      ) : (
        <div className="cp-code-diff-unified" role="region" aria-label={copy("代码差异视图", "Code diff view")}>
          {visibleDiffLines.length === 0 ? (
            <div className="cp-diff-row is-same">
              <code className="cp-diff-code">
                {copy("与参考实现无行级差异。", "No line differences from reference.")}
              </code>
            </div>
          ) : (
            visibleDiffLines.map((line, idx) => (
              <div key={idx} className={`cp-diff-row is-${line.kind}`}>
                <span className="cp-diff-ln cp-tabular">{line.leftNo ?? ""}</span>
                <span className="cp-diff-ln cp-tabular">{line.rightNo ?? ""}</span>
                <span className="cp-diff-sig" aria-hidden="true">
                  {line.kind === "add" ? "+" : line.kind === "del" ? "-" : " "}
                </span>
                <code className="cp-diff-code">{line.text || " "}</code>
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}
