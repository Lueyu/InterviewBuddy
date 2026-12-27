import { useState } from "react";
import { runtimeApi, type ArchiveSessionsPayload } from "../../api/runtime";
import { useLocale } from "../../i18n";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import { queryKeys, storageQuotaQuery } from "../../query/keys";
import { notifyArchived } from "../chat/useConversation";
import { Icon } from "../kit/Icon";
import { ConfirmDialog, SkeletonRows } from "../kit/MotionFeedback";
import { TactileButton } from "../kit/TactileControls";

const CATEGORY_LABELS = [
  ["knowledge_documents", "资料文档", "Documents"],
  ["search_chunks", "索引分块与向量", "Search chunks and vectors"],
  ["study_messages", "对话原始消息", "Chat messages"],
  ["memories", "长期记忆", "Long-term memory"],
  ["podcasts", "播客讲稿与配置", "Podcast scripts and settings"],
  ["projects", "项目分析档案", "Project reports"],
] as const;

const KEEP_RECENT = 5;

function formatBytes(bytes: number): string {
  const safe = Math.max(0, Number(bytes) || 0);
  if (safe < 1024) return `${safe} B`;
  if (safe < 1024 * 1024) return `${(safe / 1024).toFixed(1)} KB`;
  return `${(safe / (1024 * 1024)).toFixed(2)} MB`;
}

export function StorageQuotaCard() {
  const en = useLocale() === "en";
  const text = (zh: string, english: string) => en ? english : zh;
  const client = useOptionalQueryClient();
  const query = useAppQuery(storageQuotaQuery());
  const quota = query.data;
  const [confirming, setConfirming] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [result, setResult] = useState<ArchiveSessionsPayload | null>(null);
  const [error, setError] = useState("");

  const archive = async () => {
    setConfirming(false);
    if (!quota || archiving) return;
    setArchiving(true);
    setError("");
    setResult(null);
    try {
      const res = await runtimeApi.archiveSessions(KEEP_RECENT);
      setResult(res);
      if (res.deleted_messages_count) notifyArchived(client);
      if (client && res.quota) client.setQueryData(queryKeys.storageQuota(), res.quota);
      else await query.refetch();
    } catch (err) {
      setError(err instanceof Error ? err.message : text("归档旧会话失败", "Could not archive chats."));
    } finally {
      setArchiving(false);
    }
  };

  const pct = Math.min(100, Math.max(0, quota?.usage_pct ?? 0));
  const limit = quota?.quota_bytes;
  const usage = quota ? formatBytes(quota.used_bytes) : "";
  return (
    <section className="ia-settings-card cp-storage-quota-card" data-testid="storage-quota-card">
      <header>
        <span className="ia-settings-icon" aria-hidden="true"><Icon name="memory" /></span>
        <div className="ia-settings-card-title">
          <h2>{text("存储配额与会话归档", "Storage and chat history")}</h2>
          <p>
            {!quota
              ? query.isPending ? text("按类别统计空间占用", "Workspace storage summary") : text("暂无配额数据", "Usage unavailable")
              : limit == null
                ? text(`已用 ${usage} · 不限配额`, `${usage} used · No limit`)
                : text(
                    `已用 ${usage} / ${formatBytes(limit)}（${pct}%）`,
                    `${usage} of ${formatBytes(limit)} used (${pct}%)`,
                  )}
          </p>
        </div>
        <TactileButton
          variant="secondary"
          data-testid="archive-older-chats"
          disabled={!quota || archiving}
          onClick={() => setConfirming(true)}
        >
          {archiving ? text("归档中…", "Archiving…") : text("归档旧会话…", "Archive older chats…")}
        </TactileButton>
      </header>

      {!quota && query.isPending ? (
        <SkeletonRows
          rows={2}
          compact
          label={text("正在读取存储占用…", "Checking usage…")}
        />
      ) : null}

      {quota && limit != null && (
        <div
          className="cp-storage-meter"
          role="progressbar"
          aria-label={text("存储使用进度", "Storage used")}
          aria-valuenow={pct}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div style={{
            width: `${pct}%`,
            background: quota.exceeded ? "var(--cp-status-gap-fg)"
              : pct >= 80 ? "var(--cp-status-partial-fg)" : "var(--cp-accent-solid)",
          }} />
        </div>
      )}

      {quota?.breakdown && (
        <dl className="cp-storage-breakdown">
          {CATEGORY_LABELS.map(([key, zh, english]) => (
            <div key={key}>
              <dt>{text(zh, english)}</dt>
              <dd>{formatBytes(quota.breakdown[key] ?? 0)}</dd>
            </div>
          ))}
        </dl>
      )}

      {result && (
        <p role="status">
          {result.archived_sessions_count === 0
            ? text("当前没有可归档的旧会话。", "No older chats to archive right now.")
            : text(
                `已归档 ${result.archived_sessions_count} 个旧会话，删除 ${result.deleted_messages_count} 条原始消息（${formatBytes(result.freed_bytes)}）。保留 ${result.preserved_memories_count} 条长期记忆和 ${result.preserved_summaries_count} 份会话摘要。`,
                `Archived ${result.archived_sessions_count} chats and removed ${result.deleted_messages_count} messages (${formatBytes(result.freed_bytes)}). Memories kept: ${result.preserved_memories_count}. Summaries kept: ${result.preserved_summaries_count}.`,
              )}
        </p>
      )}
      {quota?.exceeded && <p role="alert">{text(
        "存储已超额。可在资料库删除不再需要的文件，或归档旧会话。",
        "Over quota. Remove unused files from your library or archive older chats.",
      )}</p>}
      {error && <p role="alert">{error}</p>}
      {query.isError && <p role="alert">{text("无法读取存储占用，请刷新重试。", "Could not load storage usage. Refresh to retry.")}</p>}

      <ConfirmDialog
        open={confirming}
        danger
        title={text("归档旧会话并删除原文？", "Archive chats and delete original messages?")}
        description={text(
          `保留最近更新的 ${KEEP_RECENT} 个可见会话。更早的会话将保留摘要（可能含原文片段），删除原始消息，无法撤销。长期记忆不变。正在生成回复的会话会跳过。`,
          `Your ${KEEP_RECENT} most recently updated visible chats stay intact. Older chats keep summaries that may include excerpts. Their original messages are permanently deleted. Memories are kept. Chats generating replies are skipped.`,
        )}
        confirmLabel={text("确认归档并删除原文", "Archive and delete messages")}
        cancelLabel={text("取消", "Cancel")}
        closeLabel={text("关闭", "Close")}
        onCancel={() => setConfirming(false)}
        onConfirm={() => void archive()}
      />
    </section>
  );
}
