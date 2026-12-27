import { useState } from "react";
import { useLocale } from "../../i18n";
import { TactileButton } from "../kit/TactileControls";
import type { ImportStagingItem, ImportStagingState } from "./model";

export interface SessionInterviewChecklistBarProps {
  staging: ImportStagingState;
  busy?: boolean;
  hidePostImportActions?: boolean;
  onSelectQuestion: (index: number, item: ImportStagingItem) => void;
  onOpenCommitCard: () => void;
  onStartGrill?: () => void;
  onStartMock?: () => void;
}

function parseModeText(mode: string, english: boolean): string {
  if (mode === "vision") return english ? "Vision Direct" : "Vision 直读";
  if (mode === "ocr_fallback") return english ? "OCR Text Recognition" : "OCR 文字识别";
  if (mode === "doc_rich") return english ? "Rich Doc Parser" : "强解析 OCR";
  return english ? "Text Extract" : "文本抽题";
}

export function SessionInterviewChecklistBar({
  staging,
  busy = false,
  hidePostImportActions = false,
  onSelectQuestion,
  onOpenCommitCard,
  onStartGrill,
  onStartMock,
}: SessionInterviewChecklistBarProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const [collapsed, setCollapsed] = useState(false);

  const items = staging.items ?? [];
  if (!items.length) return null;

  const coveredCount = items.filter((it) => it.teach_status === "covered").length;
  const selectedCount = items.filter((it) => it.selected_to_save || it.saved_question_id).length;
  const savedCount = items.filter((it) => Boolean(it.saved_question_id)).length;
  const activeIndex = Math.max(0, Math.min(items.length - 1, staging.active_index ?? 0));
  const justImported = Boolean(
    (staging as ImportStagingState & { just_imported?: boolean }).just_imported,
  );
  const showQuickActions =
    !collapsed &&
    !hidePostImportActions &&
    !staging.committed_at &&
    (justImported || (coveredCount === 0 && (Boolean(onStartGrill) || Boolean(onStartMock))));

  return (
    <section
      className="cp-import-bar"
      data-import-checklist-bar="true"
      aria-label={label("面经精讲清单", "Interview question checklist")}
    >
      <div className="cp-import-bar-head">
        <div className="cp-import-bar-meta">
          <span className="cp-import-bar-tag">
            {label(`面经精讲清单 · ${items.length} 题`, `Interview Checklist · ${items.length}Q`)}
          </span>
          <strong className="cp-import-bar-source">{staging.source_label}</strong>
          <span className={`cp-import-mode-chip is-${staging.parse_mode}`}>
            {parseModeText(staging.parse_mode, english)}
          </span>
          <span className="cp-import-bar-progress cp-tabular">
            {savedCount > 0
              ? label(
                  `已讲 ${coveredCount} / ${items.length} · 已入库 ${savedCount} 题`,
                  `Covered ${coveredCount}/${items.length} · Saved ${savedCount}`,
                )
              : label(
                  `已讲 ${coveredCount} / ${items.length} · 待入库 ${selectedCount} 题`,
                  `Covered ${coveredCount}/${items.length} · Selected ${selectedCount}`,
                )}
          </span>
        </div>
        <div className="cp-import-bar-actions">
          <TactileButton
            variant="primary"
            size="sm"
            disabled={busy}
            onClick={onOpenCommitCard}
          >
            {savedCount > 0
              ? label(`查看入库状态 (${savedCount})`, `Saved (${savedCount})`)
              : label(`勾选入库 (${selectedCount})`, `Save to Bank (${selectedCount})`)}
          </TactileButton>
          <TactileButton
            variant="ghost"
            size="sm"
            onClick={() => setCollapsed((v) => !v)}
          >
            {collapsed ? label("展开清单", "Expand") : label("收起清单", "Collapse")}
          </TactileButton>
        </div>
      </div>

      {!collapsed && (
        <div className="cp-import-pills-row" role="list">
          {items.map((item, idx) => {
            const isTeaching = idx === activeIndex && !staging.committed_at;
            const isCovered = item.teach_status === "covered" || Boolean(item.saved_question_id);
            const isDup = Boolean(item.is_duplicate_of);
            const stateCls = isTeaching
              ? "is-teaching"
              : isCovered
                ? "is-covered"
                : isDup
                  ? "is-dup"
                  : "is-pending";
            const glyph = isTeaching ? "●" : isCovered ? "✓" : isDup ? "≈" : "○";
            const shortTitle =
              item.title.length > 22 ? `${item.title.slice(0, 22)}…` : item.title;

            return (
              <button
                key={item.item_id}
                type="button"
                role="listitem"
                disabled={busy}
                className={`cp-import-q-pill ${stateCls}`}
                data-question-order={item.order_no}
                title={item.title}
                onClick={() => onSelectQuestion(idx, item)}
              >
                <span className="cp-import-q-glyph" aria-hidden="true">
                  {glyph}
                </span>
                <span className="cp-tabular">
                  {item.order_no}. {shortTitle}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {showQuickActions && (
        <div
          className="cp-import-pills-row"
          data-testid="checklist-post-import-actions"
        >
          <TactileButton
            variant="primary"
            size="sm"
            disabled={busy}
            onClick={() => onSelectQuestion(0, items[0])}
          >
            {label("精讲第 1 题", "Explain Q1")}
          </TactileButton>
          {onStartGrill && (
            <TactileButton
              variant="secondary"
              size="sm"
              disabled={busy}
              onClick={onStartGrill}
            >
              {label("/grill 拷打", "/grill Probe")}
            </TactileButton>
          )}
          {onStartMock && (
            <TactileButton
              variant="secondary"
              size="sm"
              disabled={busy}
              onClick={onStartMock}
            >
              {label("模拟面试", "Mock Interview")}
            </TactileButton>
          )}
          <TactileButton
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={onOpenCommitCard}
          >
            {label("勾选入库", "Save to Bank")}
          </TactileButton>
        </div>
      )}
    </section>
  );
}
