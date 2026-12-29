import { useState } from "react";
import { api, normalizeError } from "../../api/client";
import { ProvenanceBadge, humanizeInlineTokens } from "../kit/EditorialProvenance";
import {
  formatShortMonthDay,
  type CleanupAutoResponse,
  type MemoryItemRecord,
  type TwinFactItem,
} from "./twinTypes";

interface TwinMemoryTabProps {
  memoryItems: MemoryItemRecord[];
  pendingCandidates: MemoryItemRecord[];
  autoNoiseCount: number;
  fallbackFacts: TwinFactItem[];
  explainDraft: string;
  onExplainDraftChange: (next: string) => void;
  onSaveExplainStyle: () => Promise<void>;
  savingExplainStyle?: boolean;
  lastAuditId: number | null;
  onUndoAgentMd: () => Promise<void>;
  undoingAgentMd?: boolean;
  examRubric: string[];
  isEn: boolean;
  isStrictMobile: boolean;
  onRefreshAll: () => Promise<void>;
}

const CORE_MTYPE_OPTIONS: ReadonlyArray<{ value: string; zh: string; en: string }> = [
  { value: "CareerGoal", zh: "求职目标", en: "Target Role" },
  { value: "ProjectDecision", zh: "核心项目", en: "Core Project" },
  { value: "Preference", zh: "讲解风格", en: "Coaching Style" },
  { value: "KnowledgeGapSignal", zh: "重点补强", en: "Focus Areas" },
  { value: "EpisodicNote", zh: "补充备忘", en: "Note" },
];

function labelForMemoryType(mtype: string | undefined, isEn: boolean): string {
  const norm = (mtype || "").trim();
  const hit = CORE_MTYPE_OPTIONS.find((opt) => opt.value === norm);
  if (hit) return isEn ? hit.en : hit.zh;
  if (norm === "ProjectUnderstanding" || norm === "ProjectIssue") {
    return isEn ? "Core Project" : "核心项目";
  }
  if (norm === "LearningPreference" || norm === "Feedback") {
    return isEn ? "Coaching Style" : "讲解风格";
  }
  if (norm === "LearningObservation") {
    return isEn ? "Focus Areas" : "重点补强";
  }
  return isEn ? "Profile Fact" : "核心事实";
}

function sanitizeCleanupReason(raw: string | undefined, isEn: boolean): string {
  const clean = (raw || "").replace(/AI_AUTO/gi, isEn ? "auto-saved" : "历史自动写入").trim();
  if (clean) return clean;
  return isEn ? "Auto-saved background note" : "历史自动提取条目";
}

export function TwinMemoryTab({
  memoryItems,
  pendingCandidates,
  autoNoiseCount,
  fallbackFacts,
  explainDraft,
  onExplainDraftChange,
  onSaveExplainStyle,
  savingExplainStyle = false,
  lastAuditId,
  onUndoAgentMd,
  undoingAgentMd = false,
  examRubric,
  isEn,
  isStrictMobile,
  onRefreshAll,
}: TwinMemoryTabProps) {
  const [cleanupBusy, setCleanupBusy] = useState(false);
  const [cleanupPreview, setCleanupPreview] = useState<CleanupAutoResponse | null>(null);
  const [cleanupStatus, setCleanupStatus] = useState<string | null>(null);
  const [cleanupError, setCleanupError] = useState<string | null>(null);

  const [candidateBusyId, setCandidateBusyId] = useState<number | null>(null);
  const [candidateError, setCandidateError] = useState<string | null>(null);

  const [addingFact, setAddingFact] = useState(false);
  const [newFactType, setNewFactType] = useState("CareerGoal");
  const [newFactContent, setNewFactContent] = useState("");
  const [factBusy, setFactBusy] = useState(false);
  const [factError, setFactError] = useState<string | null>(null);
  const [factStatus, setFactStatus] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<number | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const [editUsesTwinFallback, setEditUsesTwinFallback] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);

  // User-maintained core dossier rows: exclude auto-generated noise & pending candidates
  const coreMemoryRows: Array<{
    id: number;
    mtype?: string;
    content: string;
    source?: string;
    fromMemoryApi: boolean;
  }> = (() => {
    const activeFromMem = memoryItems.filter(
      (m) => m.status === "ACTIVE" && !m.is_auto_generated && !m.is_legacy_noise,
    );
    if (activeFromMem.length > 0) {
      return activeFromMem.map((m) => ({
        id: m.id,
        mtype: m.mtype,
        content: m.content,
        source: m.source,
        fromMemoryApi: true,
      }));
    }
    return fallbackFacts.map((f) => ({
      id: f.id,
      mtype: f.mtype,
      content: f.content,
      source: f.source || f.provenance,
      fromMemoryApi: false,
    }));
  })();

  async function handlePreviewCleanup() {
    if (cleanupBusy) return;
    setCleanupBusy(true);
    setCleanupError(null);
    setCleanupStatus(null);
    try {
      const res = await api.post<CleanupAutoResponse>("/memory/cleanup-auto", { dry_run: true });
      setCleanupPreview(res);
      if (res.matched_count === 0) {
        setCleanupStatus(
          isEn
            ? "No legacy auto-saved notes matched for cleanup."
            : "未检测到需要清理的历史自动写入记忆。",
        );
      }
    } catch (err) {
      setCleanupError(
        normalizeError(err).message ||
          (isEn ? "Failed to preview cleanup list." : "预览清理清单失败，请稍后重试。"),
      );
    } finally {
      setCleanupBusy(false);
    }
  }

  async function handleRunCleanup() {
    if (cleanupBusy) return;
    setCleanupBusy(true);
    setCleanupError(null);
    setCleanupStatus(null);
    try {
      const res = await api.post<CleanupAutoResponse>("/memory/cleanup-auto", { dry_run: false });
      setCleanupPreview(null);
      setCleanupStatus(
        isEn
          ? `Archived ${res.archived_count} legacy auto-saved notes. ${res.remaining_active_count} core dossier entries preserved.`
          : `已归档清理 ${res.archived_count} 条历史自动记忆，保留 ${res.remaining_active_count} 条有效核心记录。`,
      );
      await onRefreshAll();
    } catch (err) {
      setCleanupError(
        normalizeError(err).message ||
          (isEn ? "Archive cleanup failed. No items were changed." : "归档清理失败，请稍后重试。"),
      );
    } finally {
      setCleanupBusy(false);
    }
  }

  async function handleConfirmCandidate(id: number) {
    if (candidateBusyId !== null) return;
    setCandidateBusyId(id);
    setCandidateError(null);
    try {
      await api.post(`/memory/${id}/confirm`, {});
      await onRefreshAll();
    } catch (err) {
      setCandidateError(
        normalizeError(err).message ||
          (isEn ? "Failed to confirm candidate." : "确认入库失败，请稍后重试。"),
      );
    } finally {
      setCandidateBusyId(null);
    }
  }

  async function handleDismissCandidate(id: number) {
    if (candidateBusyId !== null) return;
    setCandidateBusyId(id);
    setCandidateError(null);
    try {
      await api.post(`/memory/${id}/dismiss`, {});
      await onRefreshAll();
    } catch (err) {
      setCandidateError(
        normalizeError(err).message ||
          (isEn ? "Failed to dismiss candidate." : "忽略候选失败，请稍后重试。"),
      );
    } finally {
      setCandidateBusyId(null);
    }
  }

  async function handleAddFact() {
    const trimmed = newFactContent.trim();
    if (trimmed.length < 2 || factBusy) return;
    setFactBusy(true);
    setFactError(null);
    setFactStatus(null);
    try {
      await api.post("/memory", {
        mtype: newFactType,
        content: trimmed,
        tier: "core",
      });
      setNewFactContent("");
      setAddingFact(false);
      setFactStatus(isEn ? "Core dossier entry saved." : "已新增核心档案条目。");
      await onRefreshAll();
    } catch (err) {
      setFactError(
        normalizeError(err).message ||
          (isEn ? "Failed to save entry." : "保存条目失败，请检查内容后重试。"),
      );
    } finally {
      setFactBusy(false);
    }
  }

  async function handleSaveEdit(id: number) {
    const trimmed = editDraft.trim();
    if (!trimmed || factBusy) return;
    setFactBusy(true);
    setFactError(null);
    setFactStatus(null);
    try {
      if (editUsesTwinFallback) {
        await api.post("/twin/facts/correct", {
          memory_id: id,
          corrected_content: trimmed,
        });
      } else {
        await api.patch(`/memory/${id}`, { content: trimmed });
      }
      setEditingId(null);
      setEditDraft("");
      setFactStatus(isEn ? "Entry updated." : "已更新核心档案条目。");
      await onRefreshAll();
    } catch (err) {
      setFactError(
        normalizeError(err).message ||
          (isEn ? "Failed to update entry." : "更新条目失败，请稍后重试。"),
      );
    } finally {
      setFactBusy(false);
    }
  }

  async function handleDeleteFact(id: number) {
    if (factBusy) return;
    setFactBusy(true);
    setFactError(null);
    setFactStatus(null);
    try {
      await api.del(`/memory/${id}`);
      setFactStatus(isEn ? "Entry archived." : "已移除该条目。");
      await onRefreshAll();
    } catch (err) {
      setFactError(
        normalizeError(err).message ||
          (isEn ? "Failed to delete entry." : "移除条目失败，请稍后重试。"),
      );
    } finally {
      setFactBusy(false);
    }
  }

  const hasNoiseToClean =
    autoNoiseCount > 0 || (cleanupPreview?.matched_count ?? 0) > 0;

  return (
    <div className="ib-v5-twin-stack" data-testid="twin-memory-tab">
      {/* Calm Focal Card: Legacy Auto-Saved Memory Hygiene */}
      <section
        className="ib-v5-focal-card ib-v5-hygiene-card"
        data-testid="twin-memory-hygiene-card"
        aria-label={isEn ? "Legacy Auto-Memory Hygiene" : "历史自动记忆体检"}
      >
        <div className="ib-v5-hygiene-row">
          <div className="ib-v5-hygiene-copy">
            <div className="ib-v5-hygiene-head">
              <h2 className="ib-v5-focal-title">
                {isEn ? "Legacy Auto-Memory Hygiene" : "历史自动记忆体检"}
              </h2>
              <span className="ib-v5-calm-tag is-verified">
                {isEn ? "Silent background writes OFF" : "已关闭后台静默写入"}
              </span>
            </div>
            <p className="ib-v5-hygiene-desc">
              {autoNoiseCount > 0
                ? isEn
                  ? `Found ${autoNoiseCount} fragmented notes extracted automatically in the past. Archiving cleans background noise while keeping your authored dossier and exam records intact.`
                  : `发现 ${autoNoiseCount} 条早期自动提取的零碎记忆。一键归档仅清理自动噪声，完整保留你手写的核心档案与考试记录。`
                : isEn
                  ? "Your memory store is clean. No legacy auto-extracted noise items were found."
                  : "当前记忆库干净整洁，未发现早期自动提取的噪声条目。"}
            </p>
          </div>
          <div className="ib-v5-hygiene-actions">
            <button
              type="button"
              className="ib-v5-btn"
              data-testid="memory-cleanup-preview-btn"
              disabled={cleanupBusy}
              onClick={() => void handlePreviewCleanup()}
            >
              {isEn ? "Preview List" : "预览清单"}
            </button>
            {hasNoiseToClean ? (
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--seal-soft"
                data-testid="memory-cleanup-run-btn"
                disabled={cleanupBusy}
                onClick={() => void handleRunCleanup()}
              >
                {cleanupBusy
                  ? isEn
                    ? "Cleaning…"
                    : "清理中…"
                  : isEn
                    ? "Archive & Clean"
                    : "一键归档清理"}
              </button>
            ) : null}
          </div>
        </div>

        {cleanupStatus ? (
          <p className="ib-v5-inline-status" role="status" data-testid="memory-cleanup-status">
            {cleanupStatus}
          </p>
        ) : null}
        {cleanupError ? (
          <p className="ib-v5-inline-error" role="alert" data-testid="memory-cleanup-error">
            {cleanupError}
          </p>
        ) : null}

        {cleanupPreview && cleanupPreview.preview_items.length > 0 ? (
          <div className="ib-v5-cleanup-preview" data-testid="memory-cleanup-preview-list">
            <div className="ib-v5-cleanup-preview-head">
              <span>
                {isEn
                  ? `${cleanupPreview.matched_count} items will be archived (${cleanupPreview.remaining_active_count} core items preserved):`
                  : `共匹配 ${cleanupPreview.matched_count} 条待归档条目（核心档案将保留 ${cleanupPreview.remaining_active_count} 条）：`}
              </span>
              <button
                type="button"
                className="ib-v5-quiet-link"
                onClick={() => setCleanupPreview(null)}
              >
                {isEn ? "Hide preview" : "收起清单"}
              </button>
            </div>
            <ul>
              {cleanupPreview.preview_items.map((item) => (
                <li key={item.id}>
                  <span>{humanizeInlineTokens(item.content, isEn)}</span>
                  <small>{sanitizeCleanupReason(item.reason, isEn)}</small>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </section>

      {/* Pending Candidate Confirmation Queue */}
      <section
        className="ib-v5-memory-section"
        data-testid="twin-memory-candidates"
        aria-label={isEn ? "Pending Your Confirmation" : "待你确认入库"}
      >
        <h3 className="ib-v5-section-serif">
          {isEn
            ? `Pending Your Confirmation (${pendingCandidates.length})`
            : `待你确认入库（${pendingCandidates.length}）`}
        </h3>
        {candidateError ? (
          <p className="ib-v5-inline-error" role="alert">
            {candidateError}
          </p>
        ) : null}
        {pendingCandidates.length === 0 ? (
          <p className="ib-v5-domains-sub">
            {isEn
              ? "No unconfirmed preferences or notes waiting in queue."
              : "当前暂无待确认的候选条目；系统不会在未经确认前自动写入偏好。"}
          </p>
        ) : (
          <div className="ib-v5-candidate-list">
            {pendingCandidates.map((cand) => {
              const dt = formatShortMonthDay(cand.created_at || cand.updated_at);
              const isBusy = candidateBusyId === cand.id;
              return (
                <article
                  key={cand.id}
                  className="ib-v5-candidate-card"
                  data-testid={`memory-candidate-${cand.id}`}
                >
                  <div className="ib-v5-candidate-copy">
                    <strong>{humanizeInlineTokens(cand.content, isEn)}</strong>
                    <span className="ib-v5-candidate-sub">
                      {isEn
                        ? `Extracted${dt ? ` on ${dt}` : ""} from coaching chat · Not injected into coach context until confirmed`
                        : `提取自${dt ? ` ${dt}` : ""} 伴学对话 · 确认前不会注入教练上下文`}
                    </span>
                  </div>
                  <div className="ib-v5-candidate-actions">
                    <button
                      type="button"
                      className="ib-v5-text-action is-confirm"
                      data-testid={`memory-confirm-${cand.id}`}
                      disabled={isBusy}
                      onClick={() => void handleConfirmCandidate(cand.id)}
                    >
                      {isEn ? "Save to Dossier" : "确认入库"}
                    </button>
                    <button
                      type="button"
                      className="ib-v5-text-action is-muted"
                      data-testid={`memory-dismiss-${cand.id}`}
                      disabled={isBusy}
                      onClick={() => void handleDismissCandidate(cand.id)}
                    >
                      {isEn ? "Dismiss" : "忽略"}
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      {/* Core Dossier (100% User-Controlled Open Manuscript Table) */}
      <section
        className="ib-v5-memory-section"
        data-testid="twin-core-dossier"
        aria-label={isEn ? "Core Dossier (User Maintained)" : "核心档案（你全权维护）"}
      >
        <div className="ib-v5-domains-head">
          <div>
            <h3 className="ib-v5-section-serif">
              {isEn ? "Core Dossier (User Maintained)" : "核心档案（你全权维护）"}
            </h3>
            <p className="ib-v5-domains-sub">
              {isEn
                ? "Anchored directly in every coaching turn and follow-up; never overwritten silently."
                : "每次对话与面经追问直接锚定以下事实，系统绝不静默覆盖"}
            </p>
          </div>
          <button
            type="button"
            className="ib-v5-btn ib-v5-btn--sm"
            data-testid="core-dossier-add-btn"
            onClick={() => {
              setAddingFact((v) => !v);
              setFactError(null);
            }}
          >
            {addingFact ? (isEn ? "Cancel" : "取消") : isEn ? "+ Add Entry" : "+ 新增条目"}
          </button>
        </div>

        {factStatus ? (
          <p className="ib-v5-inline-status" role="status">
            {factStatus}
          </p>
        ) : null}
        {factError ? (
          <p className="ib-v5-inline-error" role="alert">
            {factError}
          </p>
        ) : null}

        {addingFact ? (
          <div className="ib-v5-dossier-add-form" data-testid="core-dossier-add-form">
            <select
              className="ib-v5-select"
              aria-label={isEn ? "Entry category" : "条目类别"}
              value={newFactType}
              onChange={(e) => setNewFactType(e.target.value)}
            >
              {CORE_MTYPE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {isEn ? opt.en : opt.zh}
                </option>
              ))}
            </select>
            <input
              type="text"
              className="ib-v5-plugin-scope-input"
              data-testid="core-dossier-add-input"
              aria-label={isEn ? "New core fact" : "新增核心档案条目"}
              placeholder={
                isEn
                  ? "Enter a goal, fact or preference…"
                  : "输入目标、项目或讲解偏好…"
              }
              value={newFactContent}
              onChange={(e) => setNewFactContent(e.target.value)}
            />
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
              data-testid="core-dossier-add-submit"
              disabled={factBusy || newFactContent.trim().length < 2}
              onClick={() => void handleAddFact()}
            >
              {isEn ? "Save" : "保存条目"}
            </button>
          </div>
        ) : null}

        {coreMemoryRows.length === 0 ? (
          <p className="ib-v5-domains-sub">
            {isEn
              ? "No core dossier entries recorded yet — pin your target role and coaching preferences here."
              : "暂未收录核心档案条目，用于记录你的求职目标与讲解偏好。"}
          </p>
        ) : (
          <div className="ib-v5-dossier-table" role="list">
            {coreMemoryRows.map((row) => {
              const isEditing = editingId === row.id;
              const showProvenance =
                row.source === "code_ast" ||
                row.source === "repository_observation" ||
                row.source === "user_statement";
              return (
                <div
                  key={row.id}
                  role="listitem"
                  className="ib-v5-dossier-row"
                  data-testid={`core-dossier-row-${row.id}`}
                >
                  <span className="ib-v5-dossier-cat">
                    {labelForMemoryType(row.mtype, isEn)}
                  </span>
                  <div className="ib-v5-dossier-val">
                    {isEditing ? (
                      <div className="ib-v5-dossier-edit-inline">
                        <input
                          type="text"
                          className="ib-v5-plugin-scope-input"
                          data-testid={`core-fact-input-${row.id}`}
                          aria-label={isEn ? "Edit core fact" : "编辑核心档案条目"}
                          value={editDraft}
                          onChange={(e) => setEditDraft(e.target.value)}
                        />
                        <button
                          type="button"
                          className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
                          data-testid={`core-fact-save-${row.id}`}
                          disabled={factBusy || !editDraft.trim()}
                          onClick={() => void handleSaveEdit(row.id)}
                        >
                          {isEn ? "Save" : "保存"}
                        </button>
                        <button
                          type="button"
                          className="ib-v5-btn ib-v5-btn--sm"
                          onClick={() => {
                            setEditingId(null);
                            setEditDraft("");
                          }}
                        >
                          {isEn ? "Cancel" : "取消"}
                        </button>
                      </div>
                    ) : (
                      <div className="ib-v5-dossier-text-wrap">
                        {showProvenance ? <ProvenanceBadge source={row.source} /> : null}
                        <span>{humanizeInlineTokens(row.content, isEn)}</span>
                      </div>
                    )}
                  </div>
                  {!isEditing && (
                    <div className="ib-v5-dossier-actions">
                      {confirmDeleteId === row.id ? (
                        <>
                          <button
                            type="button"
                            className="ib-v5-text-action"
                            style={{ color: "var(--cp-status-gap-fg)" }}
                            data-testid={`core-fact-delete-confirm-${row.id}`}
                            disabled={factBusy}
                            onClick={() => {
                              setConfirmDeleteId(null);
                              void handleDeleteFact(row.id);
                            }}
                          >
                            {isEn ? "Confirm Delete" : "确认删除"}
                          </button>
                          <button
                            type="button"
                            className="ib-v5-text-action is-muted"
                            data-testid={`core-fact-delete-cancel-${row.id}`}
                            disabled={factBusy}
                            onClick={() => setConfirmDeleteId(null)}
                          >
                            {isEn ? "Cancel" : "取消"}
                          </button>
                        </>
                      ) : (
                        <>
                          <button
                            type="button"
                            className="ib-v5-text-action is-accent"
                            data-testid={`core-fact-edit-${row.id}`}
                            disabled={factBusy}
                            onClick={() => {
                              setConfirmDeleteId(null);
                              setEditingId(row.id);
                              setEditDraft(row.content);
                              setEditUsesTwinFallback(!row.fromMemoryApi);
                            }}
                          >
                            {isEn ? "Edit" : "编辑"}
                          </button>
                          <button
                            type="button"
                            className="ib-v5-text-action is-muted"
                            data-testid={`core-fact-delete-${row.id}`}
                            disabled={factBusy}
                            onClick={() => setConfirmDeleteId(row.id)}
                          >
                            {isEn ? "Delete" : "删除"}
                          </button>
                        </>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Collapsible Dual-Track Coaching & Rubric Preferences */}
      <details className="ib-v32-dossier-fold" data-testid="twin-agent-md-fold">
        <summary className="ib-v32-dossier-summary">
          <span>
            {isEn
              ? "Coaching style & exam rubric"
              : "讲解风格与考场标尺"}
          </span>
          <span aria-hidden="true">▾</span>
        </summary>
        <div className="ib-v32-dossier-body">
          <div className="ib-v5-card">
            <div className="ib-v5-section-sub">
              {isEn ? "Internal Explain Style (Editable)" : "对内讲解风格（可编辑）"}
            </div>
            <textarea
              value={explainDraft}
              onChange={(e) => onExplainDraftChange(e.target.value)}
              rows={isStrictMobile ? 4 : 3}
              className="cp-exam-textarea"
              aria-label={isEn ? "Internal explain style" : "对内讲解风格"}
            />
            <div className="ib-v5-hub-toolbar">
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--sm"
                data-testid="twin-save-explain-style-btn"
                disabled={savingExplainStyle || undoingAgentMd}
                onClick={() => void onSaveExplainStyle()}
              >
                {savingExplainStyle
                  ? isEn
                    ? "Saving…"
                    : "保存中…"
                  : isEn
                    ? "Save Explain Style"
                    : "保存对内讲解风格"}
              </button>
              {lastAuditId ? (
                <button
                  type="button"
                  className="ib-v5-btn ib-v5-btn--sm"
                  data-testid="twin-undo-agent-md-btn"
                  disabled={undoingAgentMd || savingExplainStyle}
                  onClick={() => void onUndoAgentMd()}
                >
                  {undoingAgentMd
                    ? isEn
                      ? "Undoing…"
                      : "撤销中…"
                    : isEn
                      ? "Undo"
                      : "撤销上次修改"}
                </button>
              ) : null}
            </div>
            <div className="ib-v5-section-sub" style={{ marginTop: 12 }}>
              {isEn ? "External Exam Rubric (Locked to Benchmark)" : "对外考场标尺（按目标岗位锁定）"}
            </div>
            <ul className="ib-v5-hairline-list">
              {examRubric.length === 0 ? (
                <li className="ib-v5-hairline-row">
                  <span>{isEn ? "Default target role rubric active." : "已按目标岗位默认标尺锁定。"}</span>
                </li>
              ) : (
                examRubric.map((line, i) => (
                  <li key={i} className="ib-v5-hairline-row">
                    <span>{humanizeInlineTokens(line, isEn)}</span>
                  </li>
                ))
              )}
            </ul>
          </div>
        </div>
      </details>
    </div>
  );
}
