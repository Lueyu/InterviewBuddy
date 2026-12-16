import { api, ApiError } from './client';

export interface RuntimeCapabilitiesPayload {
  topology: 'cloud' | 'self_hosted';
  storage_quota_bytes: number | null;
  object_store_backend: string;
  security_tier: string;
  daily_spend_fuse_cny: number | null;
  require_account: boolean;
  demo_readonly: boolean;
  dreaming_default_enabled: boolean;
  device_relay_repo_daily_limit: number | null;
  web_search_enabled: boolean;
  spend_fuse_tripped: boolean;
  spend_fuse_reason?: string | null;
  spent_cny?: number;
  paired_device_ids: number[];
  sandbox_execution_supported: boolean;
  device_execution_available: boolean;
}

export interface StorageQuotaBreakdown {
  knowledge_documents: number;
  search_chunks: number;
  study_messages: number;
  memories: number;
  podcasts: number;
  projects: number;
  [key: string]: number;
}

export interface StorageQuotaGuidanceItem {
  action: string;
  title: string;
  description: string;
  ui_navigate: string;
}

export interface StorageQuotaPayload {
  workspace_id: number;
  quota_bytes: number | null;
  used_bytes: number;
  remaining_bytes: number | null;
  usage_pct: number;
  exceeded: boolean;
  breakdown: StorageQuotaBreakdown;
  guidance: StorageQuotaGuidanceItem[];
}

export interface ArchiveSessionsPayload {
  archived_sessions_count: number;
  deleted_messages_count: number;
  freed_bytes: number;
  preserved_memories_count: number;
  preserved_summaries_count: number;
  quota?: StorageQuotaPayload;
}

export function isQuotaExceededError(err: unknown): boolean {
  return err instanceof ApiError && err.code === 'STORAGE_QUOTA_EXCEEDED';
}

export const runtimeApi = {
  capabilities: (signal?: AbortSignal) =>
    api.get<RuntimeCapabilitiesPayload>('/runtime/capabilities', signal),
  storageQuota: (signal?: AbortSignal) =>
    api.get<StorageQuotaPayload>('/runtime/storage-quota', signal),
  archiveSessions: (keepRecentSessions: number) =>
    api.post<ArchiveSessionsPayload>('/runtime/storage-quota/archive-sessions', {
      keep_recent_sessions: keepRecentSessions,
      keep_recent_messages_per_session: 0,
    }),
};
