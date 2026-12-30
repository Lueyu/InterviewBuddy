import { useMemo, useState } from "react";
import { Icon } from "../../kit/Icon";
import { InlineCodeText } from "../InlineCodeText";
import type { TableBlock } from "../teachingTypes";
import type { CopyFn } from "./DiagramAndCardRenderers";

/* -------------------------------------------------------------------------- */
/* 3. Structured Trade-off Table                                              */
/* -------------------------------------------------------------------------- */

const DIMENSION_COL0_RE =
  /维度|指标|方面|对比维度|对比项|特性|属性|阶段|场景|能力|评价项|维度项|dimension|metric|aspect|criterion|feature/i;
const OPTION_COL0_RE = /方案|策略|模型|框架|option|approach|candidate/i;
const PROJECT_COL_RE = /本项目|推荐|ours|recommended/i;
const VALID_BADGE_TONES = new Set(["pass", "partial", "gap", "accent", "neutral"]);
const MULTI_CLAUSE_RE = /[。；！!?\n]|，[^，]*，|,\s*[^,]+,\s*/;

export function isShortTableBadge(text: string): boolean {
  const clean = text.trim();
  if (!clean || clean.length > 16) return false;
  return !MULTI_CLAUSE_RE.test(clean);
}

export interface TablePresentation {
  isDimensionTable: boolean;
  highlightCol: number | null;
  inferredHighlightCol: boolean;
  recommendedRow: number | null;
  focusRow: number | null;
  isDenseCols: boolean;
}

interface NormalizedTableBadge {
  row: number;
  col: number;
  tone: string;
}

function normalizeTableBadges(raw: unknown): NormalizedTableBadge[] {
  if (Array.isArray(raw)) {
    const out: NormalizedTableBadge[] = [];
    for (const item of raw) {
      if (!item || typeof item !== "object") continue;
      const b = item as Record<string, unknown>;
      const row = b.row;
      const col = b.col;
      const tone = typeof b.tone === "string" ? b.tone.trim().toLowerCase() : "";
      if (
        typeof row === "number" &&
        typeof col === "number" &&
        Number.isInteger(row) &&
        Number.isInteger(col) &&
        row >= 0 &&
        col >= 0 &&
        VALID_BADGE_TONES.has(tone)
      ) {
        out.push({ row, col, tone });
      }
    }
    return out;
  }
  if (raw && typeof raw === "object") {
    const out: NormalizedTableBadge[] = [];
    for (const [key, val] of Object.entries(raw as Record<string, unknown>)) {
      const m = /^(\d+)\s*[,:]\s*(\d+)$/.exec(key.trim());
      const tone = typeof val === "string" ? val.trim().toLowerCase() : "";
      if (!m || !VALID_BADGE_TONES.has(tone)) continue;
      out.push({ row: Number(m[1]), col: Number(m[2]), tone });
    }
    return out;
  }
  return [];
}

export function resolveTablePresentation(block: TableBlock): TablePresentation {
  const columns = Array.isArray(block.columns) ? block.columns : [];
  const rows = Array.isArray(block.rows) ? block.rows : [];
  const badges = normalizeTableBadges(block.badges);
  const colCount = columns.length;
  const rowCount = rows.length;

  const explicitCol =
    typeof block.highlight_col === "number" &&
    Number.isInteger(block.highlight_col) &&
    block.highlight_col >= 0 &&
    block.highlight_col < colCount
      ? block.highlight_col
      : null;

  const col0 = String(columns[0] ?? "");
  const isDimensionTable =
    explicitCol !== null ||
    (colCount >= 3 && DIMENSION_COL0_RE.test(col0) && !OPTION_COL0_RE.test(col0));

  let highlightCol = explicitCol;
  let inferredHighlightCol = false;

  // Smart legacy compatibility: transposed tables generated before `highlight_col`
  // often tagged an entire option column with long `pass` badges to indicate the recommended column.
  if (highlightCol === null && isDimensionTable && rowCount >= 2 && colCount >= 3) {
    const passCountByCol = new Map<number, number>();
    const longPassByCol = new Map<number, number>();
    for (const b of badges) {
      if (b.tone !== "pass") continue;
      if (b.col < 1 || b.col >= colCount || b.row < 0 || b.row >= rowCount) continue;
      passCountByCol.set(b.col, (passCountByCol.get(b.col) ?? 0) + 1);
      const cellTxt = String(rows[b.row]?.[b.col] ?? "");
      if (!isShortTableBadge(cellTxt)) {
        longPassByCol.set(b.col, (longPassByCol.get(b.col) ?? 0) + 1);
      }
    }
    const minNeeded = Math.max(2, Math.ceil(rowCount * 0.6));
    const candidates = [...passCountByCol.entries()]
      .filter(([col, count]) => count >= minNeeded && (longPassByCol.get(col) ?? 0) >= 2)
      .map(([col]) => col);
    if (candidates.length === 1) {
      highlightCol = candidates[0];
      inferredHighlightCol = true;
    } else if (candidates.length > 1) {
      const preferred = candidates.find((c) => PROJECT_COL_RE.test(String(columns[c] ?? "")));
      if (preferred !== undefined) {
        highlightCol = preferred;
        inferredHighlightCol = true;
      }
    }
  }

  const validRow =
    typeof block.highlight_row === "number" &&
    Number.isInteger(block.highlight_row) &&
    block.highlight_row >= 0 &&
    block.highlight_row < rowCount
      ? block.highlight_row
      : null;

  const recommendedRow = isDimensionTable ? null : validRow;
  const focusRow = isDimensionTable ? validRow : null;

  let maxCellLen = 0;
  for (const r of rows) {
    if (!Array.isArray(r)) continue;
    for (const cell of r) {
      const len = String(cell ?? "").length;
      if (len > maxCellLen) maxCellLen = len;
    }
  }
  const isDenseCols = colCount >= 4 && (colCount >= 5 || maxCellLen >= 24);

  return {
    isDimensionTable,
    highlightCol,
    inferredHighlightCol,
    recommendedRow,
    focusRow,
    isDenseCols,
  };
}

export function TableView({ block, copy }: { block: TableBlock; copy: CopyFn }) {
  const columns = Array.isArray(block.columns) ? block.columns : [];
  const rows = Array.isArray(block.rows) ? block.rows : [];
  const colCount = columns.length;
  const badgeMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const b of normalizeTableBadges(block.badges)) {
      map.set(`${b.row}:${b.col}`, b.tone);
    }
    return map;
  }, [block.badges]);

  const pres = useMemo(() => resolveTablePresentation(block), [block]);
  const customLabel = (block.highlight_label ?? "").trim();
  const colRecLabel =
    customLabel ||
    (pres.highlightCol !== null && PROJECT_COL_RE.test(String(columns[pres.highlightCol] ?? ""))
      ? copy("推荐方案", "Recommended")
      : copy("推荐", "Rec"));
  const rowRecLabel = customLabel || copy("推荐", "Rec");

  return (
    <div className="cp-tb-table-wrap">
      {pres.isDenseCols || colCount >= 6 ? (
        <div className="cp-tb-table-scroll-hint" aria-hidden="true">
          {copy("← 首列固定 · 左右滑动对比全部列 →", "← Sticky 1st col · Scroll horizontally to compare →")}
        </div>
      ) : null}
      <div
        className={`cp-tb-table-scroll${pres.isDenseCols || colCount >= 6 ? " is-scrollable" : ""}`}
      >
        <table
          className="cp-tb-table"
          data-wide-table={colCount >= 6 ? "true" : undefined}
          data-many-cols={colCount >= 4 ? "true" : undefined}
          data-dense-cols={pres.isDenseCols ? "true" : undefined}
          data-highlight-col={pres.highlightCol !== null ? String(pres.highlightCol) : undefined}
        >
          <thead>
            <tr>
              {columns.map((col, idx) => {
                const isColRec = pres.highlightCol === idx;
                return (
                  <th
                    key={`${col}-${idx}`}
                    className={`${idx === 0 ? "is-first-col" : ""}${isColRec ? " is-col-highlight" : ""}`.trim() || undefined}
                  >
                    {isColRec ? (
                      <span className="cp-tb-col-rec-pill" data-testid="table-col-rec-pill">
                        {colRecLabel}
                      </span>
                    ) : null}
                    <span className="cp-tb-th-label">
                      <InlineCodeText text={col} />
                    </span>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, rIdx) => {
              const safeRow = Array.isArray(row) ? row : [];
              const isRecRow = pres.recommendedRow === rIdx;
              const isFocusRow = pres.focusRow === rIdx;
              const rowCls = isRecRow
                ? "is-highlight"
                : isFocusRow
                  ? "is-focus-row"
                  : undefined;
              return (
                <tr key={rIdx} className={rowCls}>
                  {safeRow.map((cell, cIdx) => {
                    const cellText = String(cell ?? "");
                    const rawTone = badgeMap.get(`${rIdx}:${cIdx}`);
                    const isColRec = pres.highlightCol === cIdx;
                    // Suppress redundant long `pass` cell tint when the whole column is already highlighted
                    const effectiveTone =
                      isColRec && rawTone === "pass" && !isShortTableBadge(cellText)
                        ? undefined
                        : rawTone;
                    const shortBadge = effectiveTone ? isShortTableBadge(cellText) : false;
                    const numeric = /^[\d.,+\-%<>=~\s]+(ms|s|MB|GB|KB|x|×|%|次|条)?$/i.test(
                      cellText.trim(),
                    );
                    const tdCls = [
                      numeric ? "cp-tabular" : "",
                      cIdx === 0 ? "is-first-col" : "",
                      isColRec ? "is-col-highlight" : "",
                    ]
                      .filter(Boolean)
                      .join(" ");
                    return (
                      <td key={cIdx} className={tdCls || undefined}>
                        {effectiveTone ? (
                          shortBadge ? (
                            <span className={`cp-tb-badge cp-tb-badge-${effectiveTone}`}>
                              <InlineCodeText text={cellText} />
                            </span>
                          ) : (
                            <div className={`cp-tb-cell-tone cp-tb-cell-tone-${effectiveTone}`}>
                              <InlineCodeText text={cellText} />
                            </div>
                          )
                        ) : (
                          <span>
                            <InlineCodeText text={cellText} />
                          </span>
                        )}
                        {isRecRow && cIdx === 0 ? (
                          <span className="cp-tb-rec-pill" data-testid="table-row-rec-pill">
                            {rowRecLabel}
                          </span>
                        ) : null}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {block.verdict ? (
        <div className="cp-tb-callout">
          <strong>{copy("决策备注：", "Verdict: ")}</strong>
          <span>
            <InlineCodeText text={block.verdict} />
          </span>
        </div>
      ) : null}
    </div>
  );
}

