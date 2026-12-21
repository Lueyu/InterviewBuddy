import { api } from "./client";

interface PairedDeviceRepo {
  alias: string;
  repo_url?: string;
  commit_sha?: string;
}

type EdgePolicyMode = "ask" | "workspace" | "global" | string;
type EdgeTransportKind = "wss" | "offline" | string;

export interface PairedDeviceItem {
  id: number;
  workspace_id?: number;
  account_id?: number | null;
  name: string;
  token_prefix?: string;
  scopes: string[];
  capabilities: string[];
  repos: PairedDeviceRepo[];
  byok_sync_consented: boolean;
  online: boolean;
  transport?: EdgeTransportKind;
  rtt_ms?: number | null;
  policy_mode?: EdgePolicyMode | null;
  authorized_roots?: string[];
  plugins_count?: number;
  last_seen_at: string | null;
  revoked_at: string | null;
  created_at?: string | null;
  queued_tasks_count: number;
}

export function isLiveDevice(device: PairedDeviceItem): boolean {
  return !device.revoked_at && device.online && device.transport === "wss";
}

export function deviceLatency(device: PairedDeviceItem | null | undefined): string {
  const ms = device?.rtt_ms;
  return device && isLiveDevice(device) && ms != null && Number.isFinite(ms) && ms > 0 ? ` · ${ms}ms` : "";
}

export interface DevicesListResponse {
  items: PairedDeviceItem[];
  total_count: number;
  online_count: number;
  queued_tasks_count: number;
}

export interface StartPairingResponse {
  pairing_code: string;
  expires_at?: string;
  expires_in_seconds: number;
  byok_sync_consented: boolean;
  scopes?: string[];
  server_url?: string;
  cli_command: string;
  cli_command_powershell?: string;
  cli_command_posix?: string;
  cli_command_npx?: string;
  cli_command_uvx?: string;
  cli_reconnect_command?: string;
  wake_uri?: string;
  registry_published?: boolean;
}

export type AskApprovalDecision = "allow_once" | "deny";

type AskApprovalLifecycleStatus =
  | "pending"
  | "approved_by_user"
  | "delivered"
  | "acked"
  | "executed"
  | "denied"
  | "delivery_failed"
  | "outcome_unknown"
  | "expired"
  | "expired_on_disconnect";

export interface PendingAskApprovalItem {
  approval_id: string;
  workspace_id?: number;
  device_id: number;
  device_name: string;
  action_kind: string;
  target_summary: string;
  scope_key?: string;
  request_id?: string | null;
  connection_epoch?: number;
  status: AskApprovalLifecycleStatus | string;
  lifecycle_state?: AskApprovalLifecycleStatus | string;
  decision?: AskApprovalDecision | null;
  executed?: boolean;
  replay_allowed?: boolean;
  delivery_error?: string | null;
  created_at?: string;
  expires_at?: string;
  user_decided_at?: string | null;
  delivered_at?: string | null;
  acked_at?: string | null;
  executed_at?: string | null;
}

export interface PendingApprovalsListResponse {
  items: PendingAskApprovalItem[];
  total_count: number;
}

export interface DecideApprovalResponse {
  ok: boolean;
  approval_id: string;
  status: AskApprovalLifecycleStatus | string;
  lifecycle_state?: AskApprovalLifecycleStatus | string;
  decision: AskApprovalDecision;
  device_id?: number;
  connection_epoch?: number;
  executed?: boolean;
  replay_allowed?: boolean;
  delivery_error?: string | null;
}

interface TierCLocalPluginToolSchema {
  name: string;
  description?: string;
  input_schema?: Record<string, unknown>;
}

type PluginApprovalTier = "workspace" | "ask";

export interface TierCLocalPluginItem {
  plugin_id: string;
  name: string;
  version?: string;
  description?: string;
  local_enabled?: boolean;
  cloud_enabled?: boolean;
  enabled: boolean;
  workspace_scope: string;
  approval_tier: PluginApprovalTier;
  tools: TierCLocalPluginToolSchema[];
}

export interface DevicePluginsListResponse {
  device_id: number;
  online: boolean;
  total_count: number;
  items: TierCLocalPluginItem[];
}



export const DEVICES_CHANGED_EVENT = "interview-devices-changed";
export const EDGE_PAIRING_DRAWER_OPEN_EVENT = "interview-edge-pairing-open";
export const EDGE_WAKE_URI = "interviewbuddy://reconnect";
export const EDGE_RECONNECT_COMMAND = "interviewbuddy up";

export function triggerLocalDaemonWake(uri: string = EDGE_WAKE_URI): boolean {
  if (typeof window === "undefined") return false;
  const trimmed = (uri || "").trim();
  if (!/^interviewbuddy:\/\/(reconnect|status)\/?$/i.test(trimmed)) {
    return false;
  }
  try {
    if (typeof document !== "undefined" && typeof document.createElement === "function" && document.body?.appendChild) {
      const link = document.createElement("a");
      link.href = trimmed;
      link.style.display = "none";
      document.body.appendChild(link);
      link.click();
      link.remove();
      return true;
    }
    if (window.location && typeof window.location.assign === "function") {
      window.location.assign(trimmed);
      return true;
    }
  } catch {
    return false;
  }
  return false;
}

export function notifyDevicesChanged(): void {
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new Event(DEVICES_CHANGED_EVENT));
  }
}

export function openEdgePairingDrawer(): void {
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new Event(EDGE_PAIRING_DRAWER_OPEN_EVENT));
  }
}

export function buildVerifiedPairingCommands(
  pairing: StartPairingResponse,
  fallbackOrigin = "https://interview-buddy.com",
): { powershell: string; posix: string; npx?: string; uvx?: string } {
  const origin = (pairing.server_url || fallbackOrigin).replace(/\/+$/, "");
  const code = pairing.pairing_code;
  const ps =
    pairing.cli_command_powershell ||
    `irm ${origin}/install.ps1 | iex; if ($?) { $IbBin = if ($env:IB_BIN_DIR) { $env:IB_BIN_DIR } else { Join-Path $HOME '.local\\bin' }; $IbExe = Join-Path $IbBin 'interviewbuddy.cmd'; Set-Alias -Name interviewbuddy -Value $IbExe; interviewbuddy pair ${code} --server ${origin}; if ($LASTEXITCODE -eq 0) { interviewbuddy daemon start } }`;
  const posix =
    pairing.cli_command_posix ||
    `curl -fsSL ${origin}/install.sh | sh && "\${IB_BIN_DIR:-$HOME/.local/bin}"/interviewbuddy pair ${code} --server ${origin} && "\${IB_BIN_DIR:-$HOME/.local/bin}"/interviewbuddy daemon start`;
  const result: { powershell: string; posix: string; npx?: string; uvx?: string } = { powershell: ps, posix };
  if (pairing.registry_published && pairing.cli_command_npx) {
    result.npx = pairing.cli_command_npx;
  }
  if (pairing.registry_published && pairing.cli_command_uvx) {
    result.uvx = pairing.cli_command_uvx;
  }
  return result;
}

export const devicesApi = {
  list: (signal?: AbortSignal) => api.get<DevicesListResponse>("/devices", signal),
  startPairing: () =>
    api.post<StartPairingResponse>("/devices/pair/start", {
      byok_sync_consented: false,
    }),
  revoke: (deviceId: number) => api.post<PairedDeviceItem>(`/devices/${deviceId}/revoke`),
  listPendingApprovals: (signal?: AbortSignal) =>
    api.get<PendingApprovalsListResponse>("/devices/approvals/pending", signal),
  decideApproval: (approvalId: string, decision: AskApprovalDecision) =>
    api.post<DecideApprovalResponse>(
      `/devices/approvals/${encodeURIComponent(approvalId)}/decide`,
      { decision },
    ),
  listPlugins: (deviceId: number, signal?: AbortSignal) =>
    api.get<DevicePluginsListResponse>(`/devices/${deviceId}/plugins`, signal),
};
