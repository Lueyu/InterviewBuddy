import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Pin } from "lucide-react";
import { ConfirmDialog } from "../kit/MotionFeedback";
import { api } from "../../api/client";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../../components/WorkspaceLogin";
import { DreamReportCard } from "../chat/DreamReportCard";
import { usePackCapabilities } from "../packCapabilities";
import { useIsMobile } from "../mobile/useMobileViewport";
import {
  ButtonLink,
  dateText,
  matches,
  QueryState,
  reveal,
  Search,
  useAction,
  useRead,
} from "./ui";

export type LongTermMemoryItem = {
  id: number;
  mtype: string;
  content: string;
  tier?: "core" | "long_term" | "short_term" | string;
  slot_key?: string | null;
  importance?: number;
  source?: string;
  source_ref?: string | null;
  status?: string;
  revision?: number;
  freshness?: string | null;
  high_value_group?: "capability" | "project" | "profile" | "focus" | "noise" | string;
  is_legacy_noise?: boolean;
  noise_reason?: string | null;
  supersedes_id?: number | null;
  superseded_preview?: string | null;
  created_at?: string;
  updated_at?: string;
};

export type MemoryListPayload = {
  items: LongTermMemoryItem[];
  legacy_noise_count?: number;
  core_budget?: { used_tokens: number; limit_tokens: number };
};

type CategoryKey = "all" | "capability" | "core" | "career" | "project" | "preference";

const CATEGORIES: { id: CategoryKey; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "capability", label: "能力与短板" },
  { id: "core", label: "核心置顶" },
  { id: "career", label: "求职目标" },
  { id: "project", label: "项目认知" },
  { id: "preference", label: "学习偏好" },
];

const CREATABLE_MTYPES: { value: string; label: string; defaultTier: "core" | "long_term" }[] = [
  { value: "Identity", label: "身份背景（核心置顶）", defaultTier: "core" },
  { value: "StandingRule", label: "长期原则（核心置顶）", defaultTier: "core" },
  { value: "CareerGoal", label: "求职目标", defaultTier: "long_term" },
  { value: "ProjectDecision", label: "项目认知", defaultTier: "long_term" },
  { value: "LearningPreference", label: "学习偏好", defaultTier: "long_term" },
  { value: "Preference", label: "通用偏好", defaultTier: "long_term" },
  { value: "EpisodicNote", label: "长期备忘", defaultTier: "long_term" },
];

const SYSTEM_PROTECTED_TYPES = new Set([
  "LearningObservation",
  "ProjectUnderstanding",
  "ProjectIssue",
  "TaskCompletion",
  "BankReviewFeedback",
]);

const CAPABILITY_MTYPES = new Set(["KnowledgeGapSignal", "Feedback", "LearningObservation"]);
const PROJECT_MTYPES = new Set(["ProjectUnderstanding", "ProjectDecision", "ProjectIssue"]);
const PREFERENCE_MTYPES = new Set([
  "Preference",
  "LearningPreference",
  "LearningObservation",
  "KnowledgeGapSignal",
  "Feedback",
  "EpisodicNote",
]);

function resolveMemoryTier(item: LongTermMemoryItem): "core" | "long_term" | "short_term" {
  if (item.tier === "core" || item.tier === "long_term" || item.tier === "short_term") {
    return item.tier;
  }
  if (item.mtype === "Identity" || item.mtype === "StandingRule") return "core";
  if (item.mtype === "WorkingFocus") return "short_term";
  return "long_term";
}

function isDurableMemory(item: LongTermMemoryItem): boolean {
  if (!item) return false;
  const status = (item.status ?? "ACTIVE").toUpperCase();
  if (status === "DISMISSED" || status === "SUPERSEDED") return false;
  if (item.mtype === "WorkingFocus") return false;
  const tier = resolveMemoryTier(item);
  return tier === "core" || tier === "long_term";
}

function mtypeLabel(mtype: string): string {
  switch (mtype) {
    case "Identity":
      return "身份底线";
    case "StandingRule":
      return "长期原则";
    case "CareerGoal":
      return "求职目标";
    case "ProjectUnderstanding":
    case "ProjectDecision":
    case "ProjectIssue":
      return "项目认知";
    case "LearningPreference":
    case "Preference":
      return "学习偏好";
    case "LearningObservation":
    case "KnowledgeGapSignal":
      return "能力观察";
    case "Feedback":
      return "复盘反馈";
    case "EpisodicNote":
      return "长期备忘";
    default:
      return "其他记忆";
  }
}

function sourceLabel(source?: string): string {
  const norm = (source ?? "").trim().toLowerCase();
  if (["user", "user_statement", "manual"].includes(norm)) return "手动维护";
  if (norm === "confirmed") return "本人确认";
  if (norm === "rule_extract") return "规则提取";
  if (norm === "chat_auto") return "对话提取";
  if (norm === "system") return "系统记录";
  if (norm === "repository_observation") return "项目扫描";
  if (norm === "ai_auto" || norm === "extracted" || norm === "ai_draft") return "AI 提炼";
  if (norm === "independent_score") return "评测沉淀";
  return "个人记忆";
}

function matchesCategory(item: LongTermMemoryItem, category: CategoryKey): boolean {
  if (category === "all") return true;
  if (category === "capability") {
    return item.high_value_group === "capability" || CAPABILITY_MTYPES.has(item.mtype);
  }
  const tier = resolveMemoryTier(item);
  if (category === "core") {
    return tier === "core" || item.mtype === "Identity" || item.mtype === "StandingRule";
  }
  if (category === "career") return item.mtype === "CareerGoal";
  if (category === "project") return PROJECT_MTYPES.has(item.mtype);
  if (category === "preference") return PREFERENCE_MTYPES.has(item.mtype);
  return true;
}

type PendingMemoryProposal = {
  invocation_id: number;
  tool_name: string;
  status: string;
  title?: string;
  summary?: string;
  preview_fields?: Array<{ label?: string; value?: string }>;
  arguments?: Record<string, unknown>;
  revision?: number;
};

type MemoryWrite = { item?: LongTermMemoryItem; action?: string };

function requireActive(write: MemoryWrite) {
  if (!write?.item?.id || write.item.status !== "ACTIVE") {
    throw new Error("未确认记忆已保存，请核对内容后重试。");
  }
  return write.item;
}

function tooShort(text: string) {
  return Array.from(text.trim()).length < 4;
}

export type MemoryHubTab = "memories" | "dreaming";

export default function LongTermMemorySection({
  initialTab = "memories",
}: { initialTab?: MemoryHubTab } = {}) {
  const isMobile = useIsMobile();
  const wsSession = useWorkspaceSession();
  const demoReadonly = Boolean(wsSession.demoReadonly);
  const canInspectPrompt = canInspectPromptDiagnostics(wsSession);
  const caps = usePackCapabilities();
  const [searchParams, setSearchParams] = useSearchParams();
  const urlTab = searchParams.get("tab");
  const resolvedTab: MemoryHubTab = urlTab === "dreaming" ? "dreaming" : initialTab;
  const [activeTab, setActiveTab] = useState<MemoryHubTab>(resolvedTab);
  const [pendingProposals, setPendingProposals] = useState<PendingMemoryProposal[]>([]);
  const [proposalBusyId, setProposalBusyId] = useState<number | null>(null);

  useEffect(() => {
    setActiveTab(resolvedTab);
  }, [resolvedTab]);

  useEffect(() => {
    if (demoReadonly || activeTab !== "memories") return;
    let cancelled = false;
    api
      .get<{ items?: PendingMemoryProposal[] }>("/tool-invocations?status=PENDING_APPROVAL&limit=20")
      .then((res) => {
        if (cancelled) return;
        const rows = (res?.items ?? []).filter(
          (inv) =>
            inv &&
            inv.tool_name === "propose_resource_change" &&
            (inv.arguments?.kind === "memory" || String(inv.title || "").includes("记忆")),
        );
        setPendingProposals(rows);
      })
      .catch(() => {
        /* non-blocking: ignore if workspace has no pending proposals endpoint access */
      });
    return () => {
      cancelled = true;
    };
  }, [activeTab, demoReadonly]);

  function selectMemoryTab(next: MemoryHubTab) {
    setActiveTab(next);
    const updated = new URLSearchParams(searchParams);
    if (next === "memories") updated.delete("tab");
    else updated.set("tab", next);
    setSearchParams(updated, { replace: true });
  }

  const resource = useRead<MemoryListPayload>("/memory");
  const action = useAction();

  const [category, setCategory] = useState<CategoryKey>("all");
  const [query, setQuery] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const [newMtype, setNewMtype] = useState("CareerGoal");
  const [newTier, setNewTier] = useState<"core" | "long_term">("long_term");
  const [newContent, setNewContent] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const [notice, setNotice] = useState("");
  const [deleting, setDeleting] = useState<LongTermMemoryItem | null>(null);

  const durableItems = useMemo(() => {
    const raw = resource.data?.items ?? [];
    return raw
      .filter((it) => isDurableMemory(it) && !it.is_legacy_noise)
      .sort((a, b) => {
        const aCore = resolveMemoryTier(a) === "core" ? 1 : 0;
        const bCore = resolveMemoryTier(b) === "core" ? 1 : 0;
        if (aCore !== bCore) return bCore - aCore;
        return b.id - a.id;
      });
  }, [resource.data]);

  const legacyNoiseItems = useMemo(() => {
    const raw = resource.data?.items ?? [];
    return raw.filter((it) => Boolean(it.is_legacy_noise) && (it.status ?? "ACTIVE").toUpperCase() !== "DISMISSED" && (it.status ?? "ACTIVE").toUpperCase() !== "SUPERSEDED");
  }, [resource.data]);

  function handleArchiveLegacyNoise() {
    if (legacyNoiseItems.length === 0) return;
    setNotice("");
    void action.run(async () => {
      const ids = legacyNoiseItems.map((it) => it.id);
      const res = await api.post<{ archived_count: number }>("/memory/cleanup-noise", { ids });
      if (!Number.isInteger(res?.archived_count)) throw new Error("未收到归档结果，请刷新后核对。");
      setNotice(`已归档 ${res.archived_count} 条历史记录。`);
      resource.reload();
    });
  }

  const filteredItems = useMemo(
    () =>
      durableItems.filter(
        (item) =>
          matchesCategory(item, category) &&
          matches(query, item.content, mtypeLabel(item.mtype), item.mtype),
      ),
    [durableItems, category, query],
  );

  const coreCount = useMemo(
    () => durableItems.filter((item) => resolveMemoryTier(item) === "core").length,
    [durableItems],
  );

  const coreBudget = resource.data?.core_budget;

  function handleCreateSubmit(event: React.FormEvent) {
    event.preventDefault();
    const content = newContent.trim();
    if (tooShort(content)) return;
    setNotice("");
    void action.run(async () => {
      const result = await api.post<MemoryWrite>("/memory", {
        content,
        mtype: newMtype,
        tier: newTier,
      });
      requireActive(result);
      setNewContent("");
      setShowCreate(false);
      setNotice(result.action === "noop" ? "已有相同的记忆，无需重复添加。" : "记忆已保存。");
      resource.reload();
    });
  }

  function handleSaveEdit(item: LongTermMemoryItem) {
    const trimmed = editDraft.trim();
    if (tooShort(trimmed)) return;
    setNotice("");
    void action.run(async () => {
      const payload: Record<string, unknown> = { content: trimmed };
      if (item.revision != null) payload.expected_revision = item.revision;
      if (SYSTEM_PROTECTED_TYPES.has(item.mtype)) {
        const correction = await api.post<{ id: number; superseded: number; status: string }>(
          `/memory/${item.id}/correct`, payload,
        );
        if (!correction?.id || correction.superseded !== item.id || correction.status !== "ACTIVE") {
          throw new Error("未确认纠正结果，请刷新后核对。");
        }
      } else {
        const result = await api.patch<MemoryWrite>(`/memory/${item.id}`, payload);
        requireActive(result);
      }
      setEditingId(null);
      setEditDraft("");
      setNotice("记忆内容已保存。");
      resource.reload();
    });
  }

  function handleToggleCore(item: LongTermMemoryItem) {
    const nextTier = resolveMemoryTier(item) === "core" ? "long_term" : "core";
    setNotice("");
    void action.run(async () => {
      const result = await api.patch<MemoryWrite>(`/memory/${item.id}`, {
        tier: nextTier, expected_revision: item.revision,
      });
      const saved = requireActive(result);
      if (saved.id !== item.id || saved.tier !== nextTier) throw new Error("未确认置顶状态，请刷新后核对。");
      setNotice(nextTier === "core" ? "已设为核心置顶。" : "已取消核心置顶，转为长期记忆。");
      resource.reload();
    });
  }

  function handleDecideProposal(proposal: PendingMemoryProposal, decision: "approve" | "reject") {
    if (proposalBusyId != null) return;
    setProposalBusyId(proposal.invocation_id);
    setNotice("");
    void action
      .run(async () => {
        if (decision === "approve") {
          await api.post(`/tool-invocations/${proposal.invocation_id}/approve`, {
            expected_revision: proposal.revision,
            channel: "web",
          });
          setNotice("已确认并应用该条记忆更新。");
        } else {
          await api.post(`/tool-invocations/${proposal.invocation_id}/reject`, {
            expected_revision: proposal.revision,
            reason: "用户在记忆中心忽略该建议",
          });
          setNotice("已忽略该条记忆更新建议，原有记忆保持不变。");
        }
        setPendingProposals((prev) => prev.filter((p) => p.invocation_id !== proposal.invocation_id));
        resource.reload();
      })
      .finally(() => setProposalBusyId(null));
  }

  function handleDelete(item: LongTermMemoryItem) {
    setNotice("");
    void action.run(async () => {
      const result = await api.del<{ id: number; status: string }>(`/memory/${item.id}`);
      if (result?.id !== item.id || result.status !== "DISMISSED") throw new Error("未确认删除结果，请刷新后核对。");
      if (editingId === item.id) {
        setEditingId(null);
        setEditDraft("");
      }
      setNotice("已移除该条记忆。");
      resource.reload();
    });
  }

  return (
    <>
      <ConfirmDialog
        open={deleting !== null}
        title="删除这条记忆？"
        description={deleting?.content.slice(0, 120)}
        confirmLabel="删除记忆"
        danger
        onCancel={() => setDeleting(null)}
        onConfirm={() => {
          if (deleting) handleDelete(deleting);
          setDeleting(null);
        }}
      />
      <div className="cp-subhub-head" data-testid="memory-hub-header">
        <div className="cp-subhub-head-left">
          <h1>记忆</h1>
          <div className="cp-materials-tabs" role="tablist" aria-label="记忆子视图切换">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "memories"}
              data-testid="memory-tab-list"
              className={`cp-segment-tab${activeTab === "memories" ? " is-active" : ""}`}
              onClick={() => selectMemoryTab("memories")}
            >
              <span>长期记忆</span>
              <small className="cp-tabular">{durableItems.length}</small>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "dreaming"}
              data-testid="memory-tab-dreaming"
              className={`cp-segment-tab${activeTab === "dreaming" ? " is-active" : ""}`}
              onClick={() => selectMemoryTab("dreaming")}
            >
              <span>{caps.isConsulting ? "薄弱点定期复盘" : "夜间整理 · Dreaming"}</span>
            </button>
          </div>
        </div>
        <div className="cp-subhub-head-right">
          {activeTab === "dreaming" ? (
            <ButtonLink to="/settings">整理设置</ButtonLink>
          ) : (
            <>
              {isMobile && (
                <span className="cp-ltm-budget-pill" role="note">
                  {coreBudget && coreBudget.limit_tokens > 0
                    ? `核心置顶 · 已用 ${Math.min(100, Math.round((coreBudget.used_tokens / coreBudget.limit_tokens) * 100))}%`
                    : `核心置顶 · ${coreCount} 条`}
                </span>
              )}
              <button
                type="button"
                className="ial-button ial-primary"
                data-testid="ltm-add-toggle"
                onClick={() => {
                  setShowCreate((open) => !open);
                  setNotice("");
                }}
              >
                + 新增记忆
              </button>
            </>
          )}
        </div>
      </div>

      {activeTab === "dreaming" ? (
        <div className="cp-dreaming-pane" data-testid="memory-dreaming-pane">
          <DreamReportCard
            onMutated={() => {
              setNotice("");
              resource.reload();
            }}
          />
        </div>
      ) : (
      <>
      {pendingProposals.length > 0 && !demoReadonly && (
        <section
          className="cp-ltm-proposals"
          data-testid="ltm-pending-proposals"
          aria-label="待确认记忆更新建议"
          style={{
            marginBottom: 14,
            padding: "12px 14px",
            borderRadius: 12,
            border: "1px solid var(--cp-status-partial-border, rgba(122,78,20,0.24))",
            background: "var(--cp-status-partial-bg, #f6ecd8)",
            display: "flex",
            flexDirection: "column",
            gap: 10,
          }}
        >
          <strong style={{ fontSize: 13, color: "var(--cp-status-partial-fg, #7a4e14)" }}>
            待确认记忆更新（{pendingProposals.length} 条 · 不会自动覆盖原记忆）
          </strong>
          {pendingProposals.map((prop) => {
            const busy = proposalBusyId === prop.invocation_id;
            const suggested =
              typeof prop.arguments?.content === "string"
                ? prop.arguments.content
                : typeof prop.summary === "string"
                  ? prop.summary
                  : "";
            return (
              <div
                key={prop.invocation_id}
                data-testid={`ltm-proposal-${prop.invocation_id}`}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 12,
                  flexWrap: "wrap",
                  padding: "10px 12px",
                  borderRadius: 9,
                  background: "var(--cp-bg-elevated, #fffefa)",
                  border: "1px solid var(--cp-border-default, #ddd7c8)",
                }}
              >
                <div style={{ flex: "1 1 260px", minWidth: 0 }}>
                  <div style={{ fontSize: 13, fontWeight: 600, color: "var(--cp-text-primary)" }}>
                    {prop.title || "建议更新过时记忆"}
                  </div>
                  {suggested ? (
                    <div style={{ fontSize: 12, color: "var(--cp-text-secondary)", marginTop: 3, lineHeight: 1.5 }}>
                      {suggested}
                    </div>
                  ) : null}
                </div>
                <div style={{ display: "inline-flex", gap: 8, flexShrink: 0 }}>
                  <button
                    type="button"
                    className="ial-button"
                    data-testid={`ltm-proposal-reject-${prop.invocation_id}`}
                    disabled={busy}
                    onClick={() => handleDecideProposal(prop, "reject")}
                  >
                    忽略
                  </button>
                  <button
                    type="button"
                    className="ial-button ial-primary"
                    data-testid={`ltm-proposal-approve-${prop.invocation_id}`}
                    disabled={busy}
                    onClick={() => handleDecideProposal(prop, "approve")}
                  >
                    {busy ? "处理中…" : "更新记忆"}
                  </button>
                </div>
              </div>
            );
          })}
        </section>
      )}
      {(!isMobile || canInspectPrompt || legacyNoiseItems.length > 0) && (
      <div className="cp-ltm-banner-meta">
        {!isMobile && (
          <span className="cp-ltm-budget-pill" role="note">
            {coreBudget && coreBudget.limit_tokens > 0
              ? `优先引用置顶 · ${coreCount} 条（已用 ${Math.min(100, Math.round((coreBudget.used_tokens / coreBudget.limit_tokens) * 100))}%）`
              : `优先引用置顶 · ${coreCount} 条`}
          </span>
        )}
        {canInspectPrompt && <ButtonLink to="/chat?memory=1">查看 Prompt 透视</ButtonLink>}
        {legacyNoiseItems.length > 0 && (
          <details className="cp-ltm-noise-banner" data-testid="ltm-noise-cleanup-banner">
            <summary>可归档 {legacyNoiseItems.length} 条</summary>
            <p>这些记录已从对话检索中排除。归档前可先核对内容。</p>
            <ul className="cp-ltm-noise-list">
              {legacyNoiseItems.map((item) => (
                <li key={item.id} className="cp-ltm-noise-row">
                  <span className="cp-ltm-type-badge">{mtypeLabel(item.mtype)}</span>
                  <span>{item.content}</span>
                  {item.noise_reason && <small>{item.noise_reason === "policy_override_rejected" ? "含有不应写入记忆的指令" : item.noise_reason}</small>}
                </li>
              ))}
            </ul>
            <button
              type="button"
              className="ial-button ial-primary"
              data-testid="ltm-archive-noise-btn"
              disabled={action.busy}
              onClick={handleArchiveLegacyNoise}
            >
              {`归档全部 ${legacyNoiseItems.length} 条`}
            </button>
          </details>
        )}
      </div>
      )}

      <section className="ial-panel">
        <div className="cp-ltm-filter-row">
          <div className="cp-ltm-filters" role="group" aria-label="长期记忆分类筛选">
            {CATEGORIES.map((cat) => {
              const count = durableItems.filter((item) => matchesCategory(item, cat.id)).length;
              const active = category === cat.id;
              return (
                <button
                  key={cat.id}
                  type="button"
                  aria-pressed={active}
                  data-testid={`ltm-filter-${cat.id}`}
                  className={`cp-filter-pill${active ? " is-active" : ""}`}
                  onClick={() => setCategory(cat.id)}
                >
                  <span>{cat.label}</span>
                  <small className="cp-tabular">{count}</small>
                </button>
              );
            })}
          </div>
          <span className="ial-spacer" />
          <Search value={query} onChange={setQuery} placeholder="搜索记忆内容" />
        </div>

        {showCreate && (
          <form className="ial-form ial-inset cp-ltm-create-form" ref={reveal} onSubmit={handleCreateSubmit}>
            <h3>新增长期记忆</h3>
            <div className="ial-fields">
              <label>
                记忆类别
                <select
                  aria-label="记忆类别"
                  value={newMtype}
                  onChange={(event) => {
                    const nextType = event.target.value;
                    setNewMtype(nextType);
                    const preset = CREATABLE_MTYPES.find((opt) => opt.value === nextType);
                    if (preset) setNewTier(preset.defaultTier);
                  }}
                >
                  {CREATABLE_MTYPES.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="cp-ltm-checkbox-field">
                <span>记忆层级</span>
                <span className="cp-ltm-checkbox-row">
                  <input
                    type="checkbox"
                    aria-label="设为核心置顶"
                    checked={newTier === "core"}
                    onChange={(event) => setNewTier(event.target.checked ? "core" : "long_term")}
                  />
                  <span className="cp-ltm-pin-inline">
                    <Pin size={12} aria-hidden="true" />
                    <span>设为核心置顶（在上下文预算内优先使用）</span>
                  </span>
                </span>
              </label>
            </div>
            <label>
              记忆内容
              <textarea
                aria-label="记忆内容"
                required
                minLength={4}
                maxLength={2000}
                rows={3}
                value={newContent}
                disabled={action.busy}
                onChange={(event) => setNewContent(event.target.value)}
                placeholder="例如：4 年后端与 LLM 工程经验，目标冲刺 AI Agent 平台 P6，回答偏爱先讲架构权衡再给指标。"
              />
              {newContent && tooShort(newContent) && <small>请填写至少四个字的具体内容。</small>}
            </label>
            <div className="ial-actions">
              <button
                type="submit"
                className="ial-button ial-primary"
                disabled={action.busy || tooShort(newContent)}
              >
                保存记忆
              </button>
              <button
                type="button"
                className="ial-button"
                disabled={action.busy}
                onClick={() => setShowCreate(false)}
              >
                取消
              </button>
            </div>
          </form>
        )}

        <QueryState error={action.error} errorDetail={action.errorDetail} />
        {notice && (
          <p className="cp-status-toast" role="status">
            {notice}
          </p>
        )}
        <QueryState
          {...resource}
          retry={resource.reload}
          empty={
            resource.data && !filteredItems.length
              ? query || category !== "all"
                ? "当前筛选条件下暂无长期记忆。"
                : "暂无长期记忆，可在聊天中自然沉淀或手动添加。"
              : undefined
          }
        />

        {filteredItems.length > 0 && (
          <ul className="cp-ltm-list">
            {filteredItems.map((item) => {
              const isCore = resolveMemoryTier(item) === "core";
              const isEditing = editingId === item.id;
              return (
                <li
                  key={item.id}
                  className={`cp-ltm-card${isCore ? " is-core" : ""}`}
                  data-testid={`ltm-card-${item.id}`}
                >
                  <div className="cp-ltm-card-head">
                    <div className="cp-ltm-badges">
                      <span className={`cp-ltm-tier-badge${isCore ? " is-core" : ""}`}>
                        {isCore ? (
                          <>
                            <Pin size={11} aria-hidden="true" />
                            <span>核心置顶</span>
                          </>
                        ) : (
                          "长期记忆"
                        )}
                      </span>
                      <span className="cp-ltm-type-badge">{mtypeLabel(item.mtype)}</span>
                      <span className="cp-ltm-source-badge">{sourceLabel(item.source)}</span>
                    </div>
                    {item.updated_at || item.created_at ? (
                      <small className="cp-tabular">
                        {dateText(item.updated_at ?? item.created_at)}
                      </small>
                    ) : null}
                  </div>

                  {isEditing ? (
                    <form
                      className="cp-ltm-inline-edit"
                      onSubmit={(event) => {
                        event.preventDefault();
                        handleSaveEdit(item);
                      }}
                    >
                      <textarea
                        aria-label="编辑记忆内容"
                        disabled={action.busy}
                        rows={3}
                        minLength={4}
                        maxLength={2000}
                        required
                        value={editDraft}
                        onChange={(event) => setEditDraft(event.target.value)}
                      />
                      {tooShort(editDraft) && <small>请填写至少四个字的具体内容。</small>}
                      <div className="ial-actions">
                        <button
                          type="submit"
                          className="ial-button ial-primary"
                          disabled={action.busy || tooShort(editDraft)}
                        >
                          保存修改
                        </button>
                        <button
                          type="button"
                          className="ial-button"
                          disabled={action.busy}
                          onClick={() => {
                            setEditingId(null);
                            setEditDraft("");
                          }}
                        >
                          取消
                        </button>
                      </div>
                    </form>
                  ) : (
                    <>
                      <p className="cp-ltm-content">{item.content}</p>
                      {item.superseded_preview && (
                        <div className="cp-ltm-supersede-trail" data-testid={`ltm-supersede-${item.id}`}>
                          <span className="cp-ltm-supersede-badge">已更新演进</span>
                          <small>{`替代旧记录：${item.superseded_preview}`}</small>
                        </div>
                      )}
                      <div className="cp-ltm-card-actions">
                        <button
                          type="button"
                          className="ial-button"
                          disabled={action.busy}
                          onClick={() => {
                            setEditingId(item.id);
                            setEditDraft(item.content);
                            setNotice("");
                          }}
                        >
                          编辑
                        </button>
                        <button
                          type="button"
                          className={`ial-button${isCore ? " cp-ltm-pin-active" : ""}`}
                          disabled={action.busy}
                          data-testid={`ltm-pin-${item.id}`}
                          onClick={() => handleToggleCore(item)}
                        >
                          {isCore ? (
                            "取消置顶"
                          ) : (
                            <span className="cp-ltm-pin-inline">
                              <Pin size={12} aria-hidden="true" />
                              <span>核心置顶</span>
                            </span>
                          )}
                        </button>
                        <button
                          type="button"
                          className="ial-button cp-button-danger-ghost"
                          disabled={action.busy}
                          data-testid={`ltm-delete-${item.id}`}
                          onClick={() => setDeleting(item)}
                        >
                          删除
                        </button>
                      </div>
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>
      </>
      )}
    </>
  );
}
