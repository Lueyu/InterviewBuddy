import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { useLocale } from "../../i18n";
import { humanizeInternalEnum } from "../kit/EditorialProvenance";
import { TactileButton } from "../kit/TactileControls";
import { errorText, type ImportStagingState } from "./model";

const SKILL_KEY_LABELS: Record<string, [string, string]> = {
  agent: ["Agent 架构", "Agent Architecture"],
  tools: ["工具调用与 MCP", "Tool Use & MCP"],
  memory: ["记忆与上下文", "Memory & Context"],
  rag: ["RAG 与检索", "RAG & Retrieval"],
  eval: ["评测与可观测", "Eval & Observability"],
  backend: ["后端与系统设计", "Backend Systems"],
  reliability: ["稳定性与安全", "Reliability & Safety"],
  deploy: ["工程部署与运维", "Deployment & Ops"],
  harness: ["Agent 编排与控制", "Agent Harness"],
  ctx: ["上下文工程", "Context Engineering"],
  prompt: ["提示词工程", "Prompt Engineering"],
  coding: ["代码实现", "Coding"],
  system_design: ["系统设计", "System Design"],
};

export function formatSuggestedSkillLabel(raw: string | null | undefined, english: boolean): string {
  const clean = (raw || "").trim();
  if (!clean) return "";
  const hit = SKILL_KEY_LABELS[clean.toLowerCase()];
  if (hit) return english ? hit[1] : hit[0];
  const humanized = humanizeInternalEnum(clean, english);
  if (humanized !== clean) return humanized;
  return clean
    .replace(/[_-]+/g, " ")
    .replace(/\b[a-z]/g, (ch) => ch.toUpperCase());
}

export interface InChatBankCommitCardProps {
  sessionId: number;
  staging: ImportStagingState;
  onUpdated: (next: ImportStagingState) => void;
  onStartExam?: (topic?: string) => void;
  onDismiss?: () => void;
}

export function InChatBankCommitCard({
  sessionId,
  staging,
  onUpdated,
  onStartExam,
  onDismiss,
}: InChatBankCommitCardProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);

  const items = staging.items ?? [];
  const [selectedIds, setSelectedIds] = useState<Set<number>>(
    () => new Set(items.filter((it) => it.selected_to_save && !it.saved_question_id).map((it) => it.item_id)),
  );
  const [titleEdits, setTitleEdits] = useState<Record<number, string>>({});
  const [editingId, setEditingId] = useState<number | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setSelectedIds(
      new Set(
        (staging.items ?? [])
          .filter((it) => it.selected_to_save && !it.saved_question_id)
          .map((it) => it.item_id),
      ),
    );
  }, [staging.import_id, staging.items]);

  const draftItems = items.filter((it) => !it.saved_question_id);
  const committedSummary = staging.committed_summary;
  const selectedCount = selectedIds.size;

  function toggleItem(itemId: number) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(itemId)) next.delete(itemId);
      else next.add(itemId);
      return next;
    });
  }

  function selectAllNew() {
    setSelectedIds(new Set(draftItems.filter((it) => !it.is_duplicate_of).map((it) => it.item_id)));
  }

  function skipDuplicates() {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      for (const it of draftItems) {
        if (it.is_duplicate_of) next.delete(it.item_id);
      }
      return next;
    });
  }

  async function handleCommit() {
    if (submitting || selectedCount === 0) return;
    setSubmitting(true);
    setError("");
    try {
      const editsPayload: Record<number, { title: string }> = {};
      for (const [idStr, editedTitle] of Object.entries(titleEdits)) {
        const numId = Number(idStr);
        const trimmed = editedTitle.trim();
        if (selectedIds.has(numId) && trimmed.length >= 4) {
          editsPayload[numId] = { title: trimmed };
        }
      }
      const res = await api.post<{ staging: ImportStagingState }>(
        `/study/sessions/${sessionId}/import-staging/commit`,
        {
          item_ids: Array.from(selectedIds),
          edits: Object.keys(editsPayload).length ? editsPayload : undefined,
        },
      );
      if (res?.staging) {
        onUpdated(res.staging);
      }
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <section
      className="cp-commit-card"
      data-inchat-commit-card="true"
      aria-label={label("面经聊天内入库确认", "In-chat question bank commit")}
    >
      <header className="cp-commit-card-head">
        <div className="cp-commit-card-title-group">
          <span className="cp-import-bar-tag">{label("面经入库确认", "Bank Commit")}</span>
          <h4>
            {label(
              `${staging.source_label}（共 ${items.length} 题 · 已选 ${selectedCount} 题）`,
              `${staging.source_label} (${selectedCount} of ${items.length} selected)`,
            )}
          </h4>
        </div>
        {draftItems.length > 0 && (
          <div className="cp-commit-card-batch">
            <TactileButton variant="ghost" size="sm" disabled={submitting} onClick={selectAllNew}>
              {label("全选新题", "Select new")}
            </TactileButton>
            <TactileButton variant="ghost" size="sm" disabled={submitting} onClick={skipDuplicates}>
              {label("跳过重复", "Skip dupes")}
            </TactileButton>
          </div>
        )}
      </header>

      {staging.source_review?.flagged && (
        <p className="cp-commit-review-warn" role="status">
          {label(
            "安全提示：导入原文中检出疑似指令字样，已降权为被动资料，请核对题干后再确认入库。",
            "Security notice: prompt-like patterns detected in source text; treated as untrusted data. Please verify titles before committing.",
          )}
        </p>
      )}

      {error && (
        <p role="alert" className="cp-commit-error">
          {error}
        </p>
      )}

      <ul className="cp-commit-list">
        {items.map((it) => {
          const isSaved = Boolean(it.saved_question_id);
          const isChecked = isSaved || selectedIds.has(it.item_id);
          const isDup = Boolean(it.is_duplicate_of);
          const currentTitle = titleEdits[it.item_id] ?? it.title;
          const isEditing = editingId === it.item_id;

          return (
            <li
              key={it.item_id}
              className={`cp-commit-row${isChecked ? " is-checked" : ""}${isSaved ? " is-saved" : ""}${isDup ? " is-dup" : ""}`}
              data-commit-item-id={it.item_id}
            >
              <label className="cp-commit-check-wrap">
                <input
                  type="checkbox"
                  checked={isChecked}
                  disabled={isSaved || submitting}
                  onChange={() => toggleItem(it.item_id)}
                  aria-label={label(`勾选第 ${it.order_no} 题入库`, `Select question ${it.order_no}`)}
                />
              </label>

              <div className="cp-commit-row-body">
                {isEditing && !isSaved ? (
                  <input
                    type="text"
                    className="cp-commit-title-input"
                    value={currentTitle}
                    autoFocus
                    onChange={(e) =>
                      setTitleEdits((prev) => ({ ...prev, [it.item_id]: e.target.value }))
                    }
                    onBlur={() => setEditingId(null)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") setEditingId(null);
                    }}
                  />
                ) : (
                  <button
                    type="button"
                    className="cp-commit-title-btn"
                    disabled={isSaved}
                    title={label("点击原位微调题干", "Click to edit title inline")}
                    onClick={() => setEditingId(it.item_id)}
                  >
                    <span className="cp-tabular">{it.order_no}.</span> {currentTitle}
                  </button>
                )}
                <small className="cp-commit-row-hint">
                  {isSaved
                    ? label(
                        it.saved_short_code ? `已正式入库 ${it.saved_short_code}` : "已正式入库",
                        it.saved_short_code ? `Committed ${it.saved_short_code}` : "Committed",
                      )
                    : isDup
                      ? label(
                          "检测到题库已有相似题，默认跳过（勾选可合并）",
                          "Duplicate detected in bank; skipped by default",
                        )
                      : label(
                          "点击题干可原位微调 · 入库后自动结合讲解补齐答案与 Rubric",
                          "Click title to edit · Answer & rubric filled from this chat after commit",
                        )}
                </small>
              </div>

              <div className="cp-commit-row-badges">
                {it.suggested_skill_key && (
                  <span className="cp-mem-tier-chip is-long">
                    {formatSuggestedSkillLabel(it.suggested_skill_key, english)}
                  </span>
                )}
                <span
                  className={`cp-commit-status-chip ${
                    isSaved ? "is-pass" : isDup ? "is-warn" : it.teach_status === "covered" ? "is-pass" : "is-neutral"
                  }`}
                >
                  {isSaved
                    ? label("已入库", "Saved")
                    : isDup
                      ? label("重复题", "Duplicate")
                      : it.teach_status === "covered"
                        ? label("已讲透", "Covered")
                        : label("新题", "New")}
                </span>
              </div>
            </li>
          );
        })}
      </ul>

      {draftItems.length > 0 && (
        <footer className="cp-commit-card-foot">
          <span className="cp-commit-foot-note">
            {label(
              "直接入库为正式私有题，无需跳转资料库。",
              "Commits directly as private questions right inside chat.",
            )}
          </span>
          <div className="cp-commit-foot-actions">
            {onDismiss && (
              <TactileButton variant="ghost" size="sm" disabled={submitting} onClick={onDismiss}>
                {label("稍后再选", "Later")}
              </TactileButton>
            )}
            <TactileButton
              variant="primary"
              size="sm"
              disabled={submitting || selectedCount === 0}
              onClick={() => void handleCommit()}
            >
              {submitting
                ? label("入库中…", "Committing…")
                : label(`确认入库 ${selectedCount} 题`, `Commit ${selectedCount} question(s)`)}
            </TactileButton>
          </div>
        </footer>
      )}

      {committedSummary && committedSummary.committed_count > 0 && (
        <div className="cp-commit-receipt" data-commit-receipt="true" role="status">
          <div className="cp-commit-receipt-copy">
            <strong>
              {label(
                `✓ 已入库 ${committedSummary.committed_count} 题至正式私有题库（跳过 ${committedSummary.skipped_count} 题）`,
                `✓ Committed ${committedSummary.committed_count} question(s) to private bank (${committedSummary.skipped_count} skipped)`,
              )}
            </strong>
            <small>
              {label(
                "后台正结合刚才的聊天讲解补齐标准答案与评分细则 · 无需离开当前对话",
                "Background enrichment is filling reference answers & rubrics from this chat.",
              )}
            </small>
          </div>
          <div className="cp-commit-receipt-actions">
            {onStartExam && (
              <TactileButton
                variant="primary"
                size="sm"
                onClick={() => onStartExam(staging.source_label)}
              >
                {label(`用这 ${committedSummary.committed_count} 题立刻模考`, "Practice now")}
              </TactileButton>
            )}
            <Link to="/library/questions" className="cp-commit-library-link">
              {label("在题库查看", "Open Bank")}
            </Link>
          </div>
        </div>
      )}
    </section>
  );
}
