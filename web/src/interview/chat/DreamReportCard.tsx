import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { PolicyDecisionCard } from "./PolicyDecisionCard";
import type { ClientEffect, ToolProposalBlock } from "./model";

export interface DreamRetestDraft {
  title: string;
  target_skill?: string;
  question_stem: string;
  rubric_hint?: string;
  evidence_ref?: string;
}

export interface DreamPodcastDraft {
  title: string;
  topic?: string;
  estimated_minutes?: number;
  script_text: string;
}

export interface DreamProposedItem {
  kind?: string;
  action?: string;
  mtype?: string;
  task_kind?: string;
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

function formatBudgetLabel(budget: number): string {
  if (budget === 1_000_000) return "1M (1,000,000)";
  return budget.toLocaleString("en-US");
}

function buildFallbackProposal(report: DreamReportPayload, english: boolean): ToolProposalBlock | null {
  if (report.tool_proposal) return report.tool_proposal;
  if (!report.tool_invocation_id) return null;
  const items = report.proposed_items || [];
  return {
    invocation_id: report.tool_invocation_id,
    tool_name: "dreaming_batch_apply",
    side_effect_level: "PROPOSAL_WRITE",
    idempotency_key: `dream-${report.run_id}`,
    status: "PENDING_APPROVAL",
    risk_tier: "T2",
    title: english ? `Approve Dreaming Batch (${items.length})` : `确认昨夜 Dreaming 批量提案（${items.length} 项）`,
    summary: english ? "Review memory updates and RETEST tasks before committing." : "请确认将要写入的记忆更新与明日复测任务。",
    diff_fields: items.slice(0, 6).map((p) => ({
      label: String(p.mtype || p.task_kind || p.action || "item"),
      before: "—",
      after: String(p.content || p.title || p.reason || ""),
    })),
    revision: 1,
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
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-width: 100%;
  box-sizing: border-box;
  overflow-wrap: anywhere;
}
.ib-dream-card__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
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
  transition: width 180ms ease;
}
.ib-dream-card__section {
  border-top: 1px solid var(--border-subtle);
  padding-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
@media (max-width: 480px) {
  .ib-dream-card {
    padding: 12px;
  }
  .ib-dream-card__stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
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
  const copy = (zh: string, en: string) => (english ? en : zh);

  const [fetchedReport, setFetchedReport] = useState<DreamReportPayload | null>(null);
  const [loading, setLoading] = useState(controlledReport === undefined);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [undone, setUndone] = useState(Boolean(controlledReport?.agent_md_undone));
  const [undoMsg, setUndoMsg] = useState<string | null>(null);
  const [showDrafts, setShowDrafts] = useState(true);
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
        if (alive) setErrorMsg(normalizeError(err).message || copy("加载梦境晨报失败。", "Failed to load Dream Report."));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [controlledReport]);

  const activeReport = controlledReport !== undefined ? controlledReport : fetchedReport;
  const effectiveProposal = localProposal ?? (activeReport ? buildFallbackProposal(activeReport, english) : null);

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
        setUndone(Boolean(next.agent_md_undone));
        setUndoMsg(null);
        setLocalProposal(null);
      }
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("触发 Dreaming 失败。", "Failed to run Dreaming."));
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
      setUndone(true);
      setUndoMsg(copy("已撤销 agent.md 沟通偏好更新。", "Reverted agent.md update."));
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
  const pct = Math.min(100, Math.round((used / budget) * 100));
  const proposedItems = activeReport?.proposed_items || [];
  const retestDrafts = activeReport?.pregenerated_retest_drafts || [];
  const podcast = activeReport?.pregenerated_podcast_script || null;

  const skipLabel = (code?: string | null) => {
    switch (code) {
      case "BYOK_REQUIRED":
        return copy("云端夜间 Dreaming 须先配置自带模型 Key（BYOK），不消耗平台共享额度。", "Cloud Dreaming requires your own BYOK key before running.");
      case "SPEND_FUSE_TRIPPED":
        return copy("今日全站费用已达上限，已跳过本次整理。", "The daily site spending limit was reached.");
      case "DAILY_BUDGET_EXHAUSTED":
        return copy("今日预算已用完，已跳过本次整理。", "The daily budget was exhausted.");
      case "DREAMING_DISABLED":
        return copy("当前账号未开启夜间 Dreaming。", "Nightly Dreaming is disabled for this account.");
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
    <section className="ib-dream-card" aria-label={copy("梦境晨报", "Dream Morning Report")}>
      <style>{CARD_STYLES}</style>
      <header className="ib-dream-card__head">
        <div>
          <strong>{copy("梦境晨报", "Dream Morning Report")}</strong>
          {activeReport?.date_shanghai ? <small> · {activeReport.date_shanghai}</small> : null}
        </div>
        <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
          {activeReport?.budget_exhausted ? (
            <span className="ib-dream-badge">{copy("预算已触顶", "Budget Exhausted")}</span>
          ) : null}
          <button type="button" className="cp-btn cp-btn--md cp-btn--secondary" disabled={disabled || busy || loading} onClick={() => void handleRunNow()}>
            {busy ? copy("整理中…", "Running…") : copy("立即整理", "Run Now")}
          </button>
        </div>
      </header>

      {loading ? <p>{copy("正在读取最近一次梦境晨报…", "Loading latest Dream Report…")}</p> : null}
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
          <div className="ib-dream-card__stats">
            <div className="ib-dream-card__stat">
              <small>{copy("合并/衰减", "Consolidated")}</small>
              <div><strong>{activeReport.consolidated_count}</strong></div>
            </div>
            <div className="ib-dream-card__stat">
              <small>{copy("冲突关联", "Contradictions")}</small>
              <div><strong>{activeReport.contradictions_linked}</strong></div>
            </div>
            <div className="ib-dream-card__stat">
              <small>{copy("表达病灶", "Habits Updated")}</small>
              <div><strong>{activeReport.delivery_habits_updated}</strong></div>
            </div>
            <div className="ib-dream-card__stat">
              <small>{copy("待批提案", "Proposed Items")}</small>
              <div><strong>{proposedItems.length}</strong></div>
            </div>
          </div>

          <div className="ib-dream-card__section">
            <div style={{ display: "flex", justifyContent: "space-between", gap: "8px", flexWrap: "wrap" }}>
              <small>{copy("每晚 Token 预算", "Nightly Token Budget")}</small>
              <small>
                {used.toLocaleString("en-US")} / {formatBudgetLabel(budget)} ({pct}%)
              </small>
            </div>
            <div className="ib-dream-card__meter" role="progressbar" aria-label={copy("每晚 Token 预算", "Nightly token budget")} aria-valuenow={Math.min(budget, used)} aria-valuemin={0} aria-valuemax={budget}>
              <div className="ib-dream-card__meter-fill" style={{ width: `${pct}%` }} />
            </div>
          </div>

          {activeReport.agent_md_updated ? (
            <div className="ib-dream-card__section">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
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
              {undoMsg ? <small>{undoMsg}</small> : null}
            </div>
          ) : null}

          {(retestDrafts.length > 0 || podcast) ? (
            <div className="ib-dream-card__section">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <strong>{copy("预生成明日复测与播客草稿", "Pre-generated Retest & Podcast Drafts")}</strong>
                <button type="button" className="cp-btn cp-btn--md cp-btn--secondary" aria-expanded={showDrafts} onClick={() => setShowDrafts((v) => !v)}>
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
                proposal={effectiveProposal}
                disabled={disabled}
                onClientEffects={onClientEffects}
                onUpdated={(next) => {
                  setLocalProposal(next);
                  onMutated?.();
                }}
                onMutated={onMutated}
              />
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
