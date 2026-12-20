import { api } from './client';

interface RuntimeDeviceSummary {
  id: number;
  name: string;
  online: boolean;
  last_seen_at: string | null;
  capabilities: string[];
  repos: unknown[];
}

interface RuntimeSpendFuseStatus {
  tripped: boolean;
  spent_cny: number;
  daily_limit_cny: number | null;
  day: string;
  reason: string | null;
  degraded_features: string[];
}

export interface RuntimeCapabilitiesPayload {
  topology: 'cloud' | 'self_hosted';
  paired_devices: string[];
  online_devices: string[] | null;
  device_capabilities: string[];
  devices: RuntimeDeviceSummary[];
  spend_fuse_tripped: boolean;
  spend_fuse: RuntimeSpendFuseStatus | null;
  session_write_mode: 'normal' | 'readonly';
  web_search_enabled: boolean;
  has_ephemeral_code_upload: boolean;
  bound_project_id: number | null;
  server_exec_enabled: boolean;
  require_account: boolean;
  demo_readonly: boolean;
  demo_mode: boolean;
  object_store_backend: string;
  security_tier: string;
  dreaming_default_enabled: boolean;
  device_relay_repo_daily_limit: number | null;
  storage_quota_bytes: number | null;
  storage_used_bytes: number;
  storage_quota_exceeded: boolean;
  account_authenticated: boolean;
}

interface StorageQuotaBreakdown {
  knowledge_documents: number;
  search_chunks: number;
  study_messages: number;
  memories: number;
  podcasts: number;
  projects: number;
  [key: string]: number;
}

interface StorageQuotaGuidanceItem {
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
