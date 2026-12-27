import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { SkeletonCard } from "../kit/MotionFeedback";
import { useIsMobile } from "../mobile/useMobileViewport";
import { PolicyDecisionCard } from "./PolicyDecisionCard";
import { memoryTypeLabel, type ClientEffect, type ToolProposalBlock } from "./model";

interface DreamRetestDraft {
  title: string;
  target_skill?: string;
  question_stem: string;
  rubric_hint?: string;
  evidence_ref?: string;
}

interface DreamPodcastDraft {
  title: string;
  topic?: string;
  estimated_minutes?: number;
  script_text: string;
}

interface DreamProposedItem {
  kind?: string;
  action?: string;
  mtype?: string;
  task_kind?: string;
  due_date?: string;
  before_content?: string;
  title?: string;
  content?: string;
  reason?: string;
}

export interface DreamReportPayload {
  run_id: string;
  status: "completed" | "skipped" | "empty" | string;
  reason_code?: string | null;
  date_shanghai: string;
  tokens_used: number;
  nightly_token_budget: number;
  budget_exhausted: boolean;
  consolidated_count: number;
  contradictions_linked: number;
  agent_md_updated: boolean;
  agent_md_audit_id?: number | null;
  agent_md_undone?: boolean;
  agent_md_summary?: string;
  delivery_habits_updated: number;
  proposed_items?: DreamProposedItem[];
  draft_status?: string | null;
  pregenerated_retest_drafts?: DreamRetestDraft[];
  pregenerated_podcast_script?: DreamPodcastDraft | null;
  approval_mode?: "required" | "auto" | string;
  tool_invocation_id?: number | null;
  tool_proposal?: ToolProposalBlock | null;
}

export interface DreamStatusResponse {
  status?: string;
  report?: DreamReportPayload | null;
  config?: {
    enabled?: boolean;
    nightly_token_budget?: number;
    requires_byok?: boolean;
    has_byok?: boolean;
  };
}

export interface DreamReportCardProps {
  report?: DreamReportPayload | null;
  disabled?: boolean;
  onClientEffects?: (effects: ClientEffect[]) => void;
  onMutated?: () => void;
}

// Auto mode may already have applied part of the report. Only preview the bound batch.
function reviewBatch(proposal: ToolProposalBlock, english: boolean): ToolProposalBlock {
  const copy = (zh: string, en: string) => english ? en : zh;
  const items = proposal.arguments?.proposals;
  const retest = copy("复测任务", "Retest task");
  const memory = copy("记忆", "Memory");
  const diffs = Array.isArray(items) ? items.map((item: DreamProposedItem) => {
    const type = memoryTypeLabel(item.mtype || "", english) || memory;
    const content = item.content || item.title || "—";
    const expires = item.action === "expire_memory";
    const added = item.action === "create_memory" || item.action === "create_retest_task";
    const label = item.task_kind === "RETEST" ? [retest, item.due_date].filter(Boolean).join(" · ")
      : item.action === "merge_memory" ? type + copy(" · 去重", " · Merge")
      : expires ? type + copy(" · 到期", " · Expire") : type;
    return {
      label, before: added ? "" : expires ? content : item.before_content || "—",
      after: expires ? copy("标为过期", "Mark expired") : content,
    };
  }) : (proposal.diff_fields ?? []).map((field) => ({
    ...field,
    label: field.label.startsWith("RETEST") ? retest : memoryTypeLabel(field.label, english) || memory,
  }));
  const applied = proposal.result?.applied_count;
  const pending = proposal.status === "PENDING_APPROVAL";
  return {
    ...proposal, diff_fields: diffs,
    title: copy(`整理变更（${diffs.length} 项）`, `Changes (${diffs.length})`),
    summary: pending ? copy("批准后将一起应用以下变更。", "Approval applies all changes below.")
      : !proposal.undone && proposal.result?.ok === true && typeof applied === "number"
        ? copy(`已应用 ${applied} 项`, `Applied ${applied} changes`) : "",
  };
}

const CARD_STYLES = `
.ib-dream-card {
  --bg-elevated: var(--cp-bg-elevated, #ffffff);
  --text-primary: var(--cp-text-primary, #18181b);
  --text-secondary: var(--cp-text-secondary, #52525b);
  --border-subtle: var(--cp-border-default, rgba(24, 24, 27, 0.12));
  background: var(--bg-elevated);
  color: var(--text-primary);
  border: 1px solid var(--border-subtle);
  border-radius: var(--cp-radius-md, 12px);
  container: dream / inline-size;
  padding: clamp(10px, 2vw, 16px);
  font-size: var(--cp-reading-size, .875rem);
  line-height: 1.6;
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-width: 100%;
  box-sizing: border-box;
  overflow-wrap: anywhere;
}
.ib-dream-card--quiet {
  padding-block: 7px;
  gap: 5px;
}
.ib-dream-card--quiet .ib-dream-card__summary {
  flex: 1 1 10rem;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 3px 16px;
}
.ib-dream-card__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ib-dream-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.4;
  background: var(--cp-status-partial-bg, #fef3c7);
  color: var(--cp-status-partial-fg, #b45309);
  border: 1px solid var(--cp-status-partial-border, rgba(217, 119, 6, 0.35));
  white-space: nowrap;
}
.ib-dream-card__stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.ib-dream-card__stat {
  border: 1px solid var(--border-subtle);
  border-radius: 8px;
  padding: 8px 10px;
  min-width: 0;
}
.ib-dream-card__meter {
  width: 100%;
  height: 8px;
  border-radius: 999px;
  background: var(--cp-bg-subtle, rgba(24, 24, 27, 0.08));
  overflow: hidden;
}
.ib-dream-card__meter-fill {
  height: 100%;
  background: var(--cp-accent-solid, #4b46c8);
}
.ib-dream-card__section {
  border-top: 1px solid var(--border-subtle);
  padding-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ib-dream-card small {
  font-size: max(.75rem, .9em);
  color: var(--text-secondary);
}
.ib-dream-card .cp-pdc-diff__row {
  font-size: max(.8125rem, .93em);
  gap: 3px 10px;
  justify-content: start;
}
.ib-dream-card .cp-pdc-diff__new {
  flex: 1 1 16rem;
  min-width: 0;
}
.ib-dream-card .cp-pdc-diff__row + .cp-pdc-diff__row {
  border-top: 1px solid var(--border-subtle);
  padding-top: 5px;
}
.ib-dream-card .cp-pdc-diff__before {
  opacity: 1;
  color: var(--cp-text-secondary);
  text-decoration: none;
}
.ib-dream-card .cp-pdc-diff__vals {
  min-width: 0;
  flex: 1 1 20rem;
}
.ib-dream-card .cp-pdc-diff__vals > :is(del, ins) {
  flex: 1 1 10rem;
  min-width: 0;
}
@container dream (max-width: 30rem) {
  .ib-dream-card__stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 5px;
  }
  .ib-dream-card__stat {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 4px;
    padding: 4px 8px;
  }
  .ib-dream-card .cp-pdc-diff__new {
    flex-basis: 100%;
  }
  .ib-dream-card .cp-pdc-diff__vals {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: 2px 6px;
  }
  .ib-dream-card .cp-pdc-diff__before {
    grid-column: 1 / -1;
  }
}
`;

export function DreamReportCard({
  report: controlledReport,
  disabled = false,
  onClientEffects,
  onMutated,
}: DreamReportCardProps) {
  const english = useLocale() === "en";
  const englishRef = useRef(english);
  englishRef.current = english;
  const copy = (zh: string, en: string) => (english ? en : zh);

  const [fetchedReport, setFetchedReport] = useState<DreamReportPayload | null>(null);
  const [loading, setLoading] = useState(controlledReport === undefined);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [undone, setUndone] = useState(Boolean(controlledReport?.agent_md_undone));
  const compact = useIsMobile();
  const [expanded, setExpanded] = useState<boolean | null>(null);
  const showDrafts = expanded ?? !compact;
  const [localProposal, setLocalProposal] = useState<ToolProposalBlock | null>(null);

  useEffect(() => {
    if (controlledReport !== undefined) {
      setLoading(false);
      setUndone(Boolean(controlledReport?.agent_md_undone));
      setLocalProposal(null);
      return;
    }
    let alive = true;
    setLoading(true);
    api
      .get<DreamStatusResponse>("/memory/dream-reports/latest")
      .then((res) => {
        if (!alive) return;
        const r = res?.report ?? (res && (res as unknown as DreamReportPayload).run_id ? (res as unknown as DreamReportPayload) : null);
        setFetchedReport(r);
        setUndone(Boolean(r?.agent_md_undone));
      })
      .catch((err) => {
        if (alive) {
          setErrorMsg(
            normalizeError(err).message ||
              (englishRef.current ? "Failed to load Dream Report." : "加载梦境晨报失败。"),
          );
        }
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [controlledReport]);

  const activeReport = controlledReport !== undefined ? controlledReport : fetchedReport;
  const bound = activeReport?.tool_proposal;
  const selected = localProposal && localProposal.invocation_id === bound?.invocation_id ? localProposal : bound;
  const effectiveProposal = selected?.invocation_id && selected.revision &&
    (!activeReport?.tool_invocation_id || activeReport.tool_invocation_id === selected.invocation_id)
    ? reviewBatch(selected, english) : null;

  async function handleRunNow() {
    if (busy || disabled) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const next = await api.post<DreamReportPayload>("/memory/dream/run", { force: true });
      if (!next?.run_id || !["completed", "skipped", "empty"].includes(next.status)) {
        throw new Error(copy("未收到整理结果，请刷新后重试。", "No report was returned. Refresh and retry."));
      }
      if (controlledReport === undefined) {
        setFetchedReport(next);
        setExpanded(null);
        setUndone(Boolean(next.agent_md_undone));
        setLocalProposal(null);
      }
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("启动记忆整理失败。", "Failed to run Dreaming."));
    } finally {
      setBusy(false);
    }
  }

  async function handleUndoAgentMd(auditId: number) {
    if (busy || disabled || undone) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await api.post<{ ok?: boolean; client_effects?: ClientEffect[] }>(`/config-actions/audit/${auditId}/undo`, {});
      if (res?.ok !== true) {
        throw new Error(copy("未确认撤销成功，请刷新后重试。", "Undo was not confirmed. Refresh and retry."));
      }
      setUndone(true);
      if (Array.isArray(res?.client_effects) && res.client_effects.length > 0) {
        onClientEffects?.(res.client_effects);
      }
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("撤销失败。", "Undo failed."));
    } finally {
      setBusy(false);
    }
  }

  const budget = Math.max(1, Number(activeReport?.nightly_token_budget || 1_000_000));
  const used = Math.max(0, Number(activeReport?.tokens_used || 0));
  const pct = Math.min(100, (used / budget) * 100);
  const pending = effectiveProposal?.status === "PENDING_APPROVAL" ? effectiveProposal.diff_fields?.length || 0 : 0;
  const retestDrafts = activeReport?.pregenerated_retest_drafts || [];
  const podcast = activeReport?.pregenerated_podcast_script || null;

  const noChanges = activeReport?.status === "completed" && activeReport.consolidated_count === 0 &&
    activeReport.contradictions_linked === 0 && activeReport.delivery_habits_updated === 0 &&
    !activeReport.budget_exhausted && !activeReport.agent_md_updated &&
    !activeReport.tool_invocation_id && !activeReport.tool_proposal && !activeReport.proposed_items?.length &&
    !retestDrafts.length && !podcast;

  const skipLabel = (code?: string | null) => {
    switch (code) {
      case "BYOK_REQUIRED":
        return copy("请先配置自带模型 Key，本次整理仅使用你的模型额度。", "Configure your model key in Settings before running nightly review.");
      case "SPEND_FUSE_TRIPPED":
        return copy("今日全站费用已达上限，已跳过本次整理。", "The daily site spending limit was reached.");
      case "DAILY_BUDGET_EXHAUSTED":
        return copy("今日预算已用完，已跳过本次整理。", "The daily budget was exhausted.");
      case "DREAMING_DISABLED":
        return copy("当前账号未开启夜间整理。", "Nightly Dreaming is disabled for this account.");
      case "ALREADY_RAN_TODAY":
        return copy("今日已完成过一次夜间整理。", "Dreaming has already completed today.");
      case "NOT_IDLE_ENOUGH":
        return copy("尚未满足空闲条件，已跳过本次整理。", "The account has not been idle long enough.");
      case "DEMO_READ_ONLY":
        return copy("演示账号只读，无法整理记忆。", "Memory maintenance is unavailable for read-only demos.");
      default:
        return copy("本次整理已跳过，未提供具体原因。", "This run was skipped without a specific reason.");
    }
  };

  return (
    <section className={noChanges ? "ib-dream-card ib-dream-card--quiet" : "ib-dream-card"} aria-label={copy("梦境晨报", "Dream Morning Report")}>
      <style>{CARD_STYLES}</style>
      <header className="ib-dream-card__head">
        <div className="ib-dream-card__summary">
          <span>
            <strong>{copy("梦境晨报", "Dream Morning Report")}</strong>
            {activeReport?.date_shanghai ? <small> · {activeReport.date_shanghai}</small> : null}
          </span>
          {noChanges && (
            <small>
              {copy("无变更", "No memory changes")} · {used.toLocaleString("en-US")} / {budget.toLocaleString("en-US")} tokens
            </small>
          )}
        </div>
        <div className="ib-dream-card__head">
          {activeReport?.budget_exhausted ? (
            <span className="ib-dream-badge">{copy("预算已触顶", "Budget Exhausted")}</span>
          ) : null}
          <button type="button" className="cp-btn cp-btn--md cp-btn--secondary" disabled={disabled || busy || loading} onClick={() => void handleRunNow()}>
            {busy ? copy("整理中…", "Running…") : copy("立即整理", "Run Now")}
          </button>
        </div>
      </header>

      {loading ? <SkeletonCard lines={3} /> : null}
      {errorMsg ? <p role="alert">{errorMsg}</p> : null}

      {!loading && !errorMsg && (!activeReport || activeReport.status === "empty") ? (
        <small>{copy("暂无整理报告。", "There is no memory report yet.")}</small>
      ) : null}

      {activeReport && activeReport.status === "skipped" ? (
        <div className="ib-dream-card__section">
          <p>{skipLabel(activeReport.reason_code)}</p>
          {activeReport.reason_code === "BYOK_REQUIRED" ? (
            <Link to="/settings?tab=models">{copy("前往模型设置", "Configure models")}</Link>
          ) : null}
        </div>
      ) : null}

      {activeReport && activeReport.status === "completed" ? (
        <>
          {!noChanges && (
            <>
              <div className="ib-dream-card__stats">
                <div className="ib-dream-card__stat">
                  <small>{copy("合并与清理", "Maintenance")}</small>
                  <div><strong>{activeReport.consolidated_count}</strong></div>
                </div>
                <div className="ib-dream-card__stat">
                  <small>{copy("冲突关联", "Contradictions")}</small>
                  <div><strong>{activeReport.contradictions_linked}</strong></div>
                </div>
                <div className="ib-dream-card__stat">
                  <small>{copy("表达习惯", "Habits Updated")}</small>
                  <div><strong>{activeReport.delivery_habits_updated}</strong></div>
                </div>
                <div className="ib-dream-card__stat">
                  <small>{copy("待确认", "Pending")}</small>
                  <div><strong>{pending}</strong></div>
                </div>
              </div>

              <div className="ib-dream-card__section">
                <div className="ib-dream-card__head">
                  <small>{copy("本次用量 / 上限", "Tokens / Token Budget")}</small>
                  <small>
                    {used.toLocaleString("en-US")} / {budget.toLocaleString("en-US")} ({pct > 0 && pct < 1 ? "<1%" : `${Math.floor(pct)}%`})
                  </small>
                </div>
                <div className="ib-dream-card__meter" role="progressbar" aria-label={copy("本次用量 / 上限", "Tokens / Token budget")} aria-valuenow={Math.min(budget, used)} aria-valuemin={0} aria-valuemax={budget}>
                  <div className="ib-dream-card__meter-fill" style={{ width: `${pct}%` }} />
                </div>
              </div>
            </>
          )}

          {activeReport.tool_invocation_id && !effectiveProposal ? (
            <small role="status">{copy("无法核实审批状态，请刷新后再试。", "Could not verify the approval status. Refresh to retry.")}</small>
          ) : null}
          {activeReport.draft_status === "no_evidence" ? (
            <small>{copy("没有可用的项目或测评记录，本次未生成练习。", "No suitable project or assessment was available for practice.")}</small>
          ) : activeReport.draft_status === "invalid_reference" ? (
            <small>{copy("草稿引用的材料无法核实，已隐藏本次草稿。", "Drafts hidden because their sources could not be verified.")}</small>
          ) : activeReport.draft_status === "offline_recap" ? (
            <small>{copy("以下内容来自已有测评记录，未使用模型生成。", "Offline recap from existing assessment records.")}</small>
          ) : activeReport.draft_status === "unavailable" ? (
            <small>{copy("本次未能生成练习草稿。", "Practice drafts were unavailable.")}</small>
          ) : null}

          {activeReport.agent_md_updated ? (
            <div className="ib-dream-card__section">
              <div className="ib-dream-card__head">
                <span>
                  <strong>agent.md</strong> · {activeReport.agent_md_summary || copy("已更新对内讲解风格", "Updated internal coaching style")}
                </span>
                {activeReport.agent_md_audit_id && !undone ? (
                  <button
                    type="button"
                    className="cp-btn cp-btn--md cp-btn--secondary"
                    disabled={disabled || busy}
                    onClick={() => void handleUndoAgentMd(activeReport.agent_md_audit_id!)}
                  >
                    {copy("撤销", "Undo")}
                  </button>
                ) : null}
              </div>
              {undone ? <small>{copy("已撤销偏好更新。", "Preference update reverted.")}</small> : null}
            </div>
          ) : null}

          {(retestDrafts.length > 0 || podcast) ? (
            <div className="ib-dream-card__section">
              <div className="ib-dream-card__head">
                <strong>{copy("复习草稿", "Review drafts")} · {retestDrafts.length + Number(Boolean(podcast))}</strong>
                <button type="button" className="cp-btn cp-btn--md cp-btn--secondary" aria-expanded={showDrafts} onClick={() => setExpanded(!showDrafts)}>
                  {showDrafts ? copy("收起草稿", "Hide Drafts") : copy("展开草稿", "Show Drafts")}
                </button>
              </div>
              {showDrafts ? (
                <>
                  {retestDrafts.map((draft, idx) => (
                    <div key={`${draft.title}-${idx}`} style={{ padding: "6px 8px", borderRadius: "6px", border: "1px solid var(--border-subtle)" }}>
                      <div><strong>{draft.title}</strong> {draft.target_skill ? <small>· {draft.target_skill}</small> : null}</div>
                      <p style={{ margin: "4px 0 0" }}>{draft.question_stem}</p>
                    </div>
                  ))}
                  {podcast ? (
                    <div style={{ padding: "6px 8px", borderRadius: "6px", border: "1px solid var(--border-subtle)" }}>
                      <div><strong>{podcast.title}</strong>{podcast.estimated_minutes ? <small> · {podcast.estimated_minutes}m</small> : null}</div>
                      <p style={{ margin: "4px 0 0" }}>{podcast.script_text}</p>
                    </div>
                  ) : null}
                </>
              ) : null}
            </div>
          ) : null}

          {effectiveProposal ? (
            <div className="ib-dream-card__section">
              <PolicyDecisionCard
                key={`${effectiveProposal.invocation_id}:${effectiveProposal.revision}:${effectiveProposal.status}:${Boolean(effectiveProposal.undone)}:${english}`}
                proposal={effectiveProposal}
                disabled={disabled || busy || !effectiveProposal.diff_fields?.length}
                onClientEffects={onClientEffects}
                onUpdated={setLocalProposal}
                onMutated={onMutated}
              />
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
