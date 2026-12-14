import { useState } from "react";
import {
  runtimeApi,
  type ArchiveSessionsPayload,
  type StorageQuotaPayload,
} from "../../api/runtime";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import { queryKeys, storageQuotaQuery } from "../../query/keys";

const CATEGORY_LABELS: ReadonlyArray<{ key: string; label: string }> = [
  { key: "knowledge_documents", label: "资料文档" },
  { key: "search_chunks", label: "索引分块与向量" },
  { key: "study_messages", label: "对话原始消息" },
  { key: "memories", label: "长期记忆（永久）" },
  { key: "podcasts", label: "播客讲稿与配置" },
  { key: "projects", label: "项目分析档案" },
];

function formatBytes(bytes: number): string {
  const safe = Math.max(0, Number(bytes) || 0);
  if (safe < 1024) return `${safe} B`;
  if (safe < 1024 * 1024) return `${(safe / 1024).toFixed(1)} KB`;
  return `${(safe / (1024 * 1024)).toFixed(2)} MB`;
}

export function StorageQuotaCard() {
  const queryClient = useOptionalQueryClient();
  const quotaQuery = useAppQuery(storageQuotaQuery());
  const [quotaOverride, setQuotaOverride] = useState<StorageQuotaPayload | null>(null);
  const quota = quotaOverride ?? quotaQuery.data ?? null;
  const loading = quotaQuery.isPending && !quota;
  const [archiving, setArchiving] = useState(false);
  const [archiveResult, setArchiveResult] = useState<ArchiveSessionsPayload | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const error =
    actionError ??
    (quotaQuery.error
      ? quotaQuery.error instanceof Error
        ? quotaQuery.error.message
        : "无法获取账号存储配额"
      : null);

  const loadQuota = async () => {
    setActionError(null);
    setQuotaOverride(null);
    await quotaQuery.refetch();
  };

  const handleArchive = async () => {
    setArchiving(true);
    setActionError(null);
    try {
      const res = await runtimeApi.archiveSessions(2);
      setArchiveResult(res);
      if (res.quota) {
        if (queryClient) {
          queryClient.setQueryData(queryKeys.storageQuota(), res.quota);
          setQuotaOverride(null);
        } else {
          setQuotaOverride(res.quota);
        }
      } else {
        await loadQuota();
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "归档旧会话失败");
    } finally {
      setArchiving(false);
    }
  };

  const quotaMb = quota?.quota_bytes ? Math.round(quota.quota_bytes / (1024 * 1024)) : null;
  const pct = quota ? Math.min(100, Math.max(0, Math.round(quota.usage_pct || 0))) : 0;

  return (
    <section
      className="ia-settings-card cp-storage-quota-card"
      data-testid="storage-quota-card"
      style={{
        padding: "16px 18px",
        borderRadius: "12px",
        border: "1px solid var(--cp-border-default, rgba(148, 163, 184, 0.24))",
        background: "var(--cp-bg-surface, transparent)",
        display: "flex",
        flexDirection: "column",
        gap: "12px",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: "12px" }}>
        <div>
          <h3 style={{ margin: 0, fontSize: "15px", fontWeight: 700 }}>存储配额与会话归档</h3>
          <p style={{ margin: "4px 0 0", fontSize: "12px", opacity: 0.75 }}>
            {quota
              ? quotaMb !== null
                ? `当前已用 ${formatBytes(quota.used_bytes)} / ${quotaMb} MB（${pct}%）`
                : `本地模式不限配额 · 当前已用 ${formatBytes(quota.used_bytes)}`
              : loading
                ? "正在读取存储占用..."
                : "暂无配额数据"}
          </p>
        </div>
        <button
          type="button"
          className="ia-btn-secondary"
          disabled={loading || archiving}
          onClick={handleArchive}
        >
          {archiving ? "归档中..." : "归档旧会话原始消息"}
        </button>
      </div>

      {quota && quotaMb !== null && (
        <div
          aria-label="存储使用进度"
          style={{
            height: "8px",
            borderRadius: "999px",
            background: "rgba(148, 163, 184, 0.2)",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              width: `${pct}%`,
              height: "100%",
              background: quota.exceeded
                ? "var(--cp-danger, #ef4444)"
                : pct >= 80
                  ? "var(--cp-warning, #f59e0b)"
                  : "var(--cp-accent, #2563eb)",
              transition: "width 160ms ease",
            }}
          />
        </div>
      )}

      {quota?.breakdown && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))",
            gap: "8px",
            fontSize: "12px",
          }}
        >
          {CATEGORY_LABELS.map(({ key, label }) => (
            <div
              key={key}
              style={{
                display: "flex",
                justifyContent: "space-between",
                padding: "6px 10px",
                borderRadius: "8px",
                border: "1px solid var(--cp-border-subtle, rgba(148, 163, 184, 0.16))",
              }}
            >
              <span>{label}</span>
              <strong>{formatBytes(quota.breakdown[key] ?? 0)}</strong>
            </div>
          ))}
        </div>
      )}

      {archiveResult && (
        <div style={{ fontSize: "12px", color: "var(--cp-success, #16a34a)" }} role="status">
          已归档 {archiveResult.archived_sessions_count} 个旧会话（清理 {archiveResult.deleted_messages_count} 条原始消息，释放 {formatBytes(archiveResult.freed_bytes)}），已保留 {archiveResult.preserved_memories_count} 条长期记忆与 {archiveResult.preserved_summaries_count} 份会话摘要。
        </div>
      )}

      {quota?.exceeded && (
        <div style={{ fontSize: "12px", color: "var(--cp-danger, #ef4444)" }} role="alert">
          已达到 300 MB 配额上限，建议删除大文档、改用“本地资料集合”原地索引，或点击上方归档旧会话消息。
        </div>
      )}

      {error && (
        <div style={{ fontSize: "12px", color: "var(--cp-danger, #ef4444)" }} role="alert">
          {error}
        </div>
      )}
    </section>
  );
}
