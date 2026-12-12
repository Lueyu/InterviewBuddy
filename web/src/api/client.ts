import { t } from '../i18n';
import { SeedApiError, type createWorkspaceApi } from './workspaceContext';

// InterviewBuddy API client — 后端 FastAPI (127.0.0.1:8000)
// 认证: X-Api-Token; 工作空间: X-Workspace (默认 personal)

import {
  localAccountScope,
  localFetch,
  localWorkspace,
  requiresLocalLogin,
  selectLocalWorkspace,
  switchLocalWorkspace,
  workspaceLogin,
} from './localTransport';
import type { SendFeedback } from './feedback';

export { requiresLocalLogin, workspaceLogin };
const registeredBuild = (import.meta as any).env?.VITE_REGISTERED;
type RegisteredAccess = {
  workspaceId: number;
  personalOwner: boolean;
  signal: AbortSignal;
  response: ReturnType<typeof createWorkspaceApi>['response'];
};

let registeredAccess: RegisteredAccess | undefined;
let hasRegisteredSession = false;

export function bindRegisteredNativeApi(access: RegisteredAccess) {
  hasRegisteredSession = true;
  registeredAccess = access;
  const release = () => {
    if (registeredAccess === access) registeredAccess = undefined;
    access.signal.removeEventListener('abort', release);
  };
  if (access.signal.aborted) release();
  else access.signal.addEventListener('abort', release, { once: true });
  return release;
}

export function hasOriginalBank() {
  if (hasRegisteredSession || registeredBuild) return registeredAccess?.personalOwner ?? false;
  return localWorkspace() !== 'linzhou';
}

export function workspaceStorageKey(key: string): string {
  const workspace = getWorkspace();
  if (hasRegisteredSession || registeredBuild) {
    return workspace === 'personal' ? key : `${key}:${workspace}`;
  }
  const acct = localAccountScope();
  if (acct && acct !== 'pat') {
    return `cp:u:${acct}:ws:${workspace}:${key}`;
  }
  return workspace === 'personal' ? key : `${key}:${workspace}`;
}

export function getWorkspace(): string {
  if (hasRegisteredSession || registeredBuild) return 'registered:' + (registeredAccess?.workspaceId ?? 'unbound');
  return localWorkspace();
}

export function getSessionNamespaceKey(): string {
  return `${localAccountScope() || 'anon'}:${getWorkspace()}`;
}

export function selectWorkspace(slug: string) {
  if (hasRegisteredSession || registeredBuild) return;
  selectLocalWorkspace(slug);
}

export function switchWorkspace(slug: string) {
  if (hasRegisteredSession || registeredBuild) return;
  switchLocalWorkspace(slug);
}

async function fetchNative(path: string, options: RequestInit = {}, access = registeredAccess) {
  if (hasRegisteredSession || registeredBuild) {
    if (!access) throw new ApiError(401, t('shell.sessionClosed'));
    try {
      return await access.response('/native' + path, options);
    } catch (error) {
      if (error instanceof SeedApiError) {
        const structured = parseStructuredErrorPayload(
          error.structured ? { error: error.structured, request_id: error.requestId } : null,
          error.status,
          error.message,
          error.code,
          error.requestId,
        );
        throw new ApiError(error.status, error.message, structured);
      }
      throw error;
    }
  }
  return localFetch(path, options);
}

export async function downloadNativeBlob(path: string, signal?: AbortSignal): Promise<Blob> {
  const access = registeredAccess;
  const res = await fetchNative(path, { signal }, access);
  if (!res.ok) throw await parseApiErrorResponse(res);
  const blob = await res.blob();
  access?.signal.throwIfAborted();
  return blob;
}

export function downloadWorkspaceExport(): Promise<Blob> {
  return downloadNativeBlob('/settings/export');
}

export interface ErrorAction {
  type: string;
  label: string;
}

export interface ValidationFieldError {
  field: string;
  type: string;
  message: string;
}

export interface StructuredError {
  code: string;
  category: string;
  title: string;
  message: string;
  hint: string;
  action: ErrorAction | null;
  retryable: boolean;
  retry_after: number | null;
  status: number;
  details: Record<string, unknown>;
  request_id: string | null;
}

export interface ApiErrorMeta {
  path?: string;
  method?: string;
  source?: string;
}

type ApiErrorListener = (error: StructuredError, meta?: ApiErrorMeta) => void;
const apiErrorListeners = new Set<ApiErrorListener>();

export function subscribeApiErrors(listener: ApiErrorListener): () => void {
  apiErrorListeners.add(listener);
  return () => {
    apiErrorListeners.delete(listener);
  };
}

export function emitApiError(error: StructuredError, meta?: ApiErrorMeta): void {
  if (!error || !error.code) return;
  // Skip routine unauthenticated probe 401s so login screens don't pollute error history
  if (error.status === 401 && error.code === 'UNAUTHORIZED') return;
  for (const listener of apiErrorListeners) {
    try {
      listener(error, meta);
    } catch {
      /* Listener isolation */
    }
  }
}

function parseStructuredErrorPayload(
  payload: unknown,
  status: number,
  fallbackMessage: string,
  fallbackCode?: string,
  fallbackRequestId?: string | null,
): StructuredError {
  const obj = payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : null;
  const rawErr = obj && obj.error && typeof obj.error === 'object' ? (obj.error as Record<string, unknown>) : null;
  const reqId =
    (typeof rawErr?.request_id === 'string' && rawErr.request_id) ||
    (typeof obj?.request_id === 'string' && obj.request_id) ||
    fallbackRequestId ||
    null;
  const code =
    (typeof rawErr?.code === 'string' && rawErr.code) ||
    (typeof obj?.code === 'string' && obj.code) ||
    (obj?.detail && typeof obj.detail === 'object' && typeof (obj.detail as Record<string, unknown>).code === 'string'
      ? ((obj.detail as Record<string, unknown>).code as string)
      : '') ||
    fallbackCode ||
    (status ? `HTTP_${status}` : 'CLIENT_ERROR');
  const message =
    (typeof rawErr?.message === 'string' && rawErr.message) ||
    (typeof obj?.message === 'string' && obj.message) ||
    (typeof obj?.detail === 'string' && obj.detail) ||
    (obj?.detail && typeof obj.detail === 'object' && typeof (obj.detail as Record<string, unknown>).message === 'string'
      ? ((obj.detail as Record<string, unknown>).message as string)
      : '') ||
    fallbackMessage;
  const rawAction =
    rawErr?.action && typeof rawErr.action === 'object'
      ? (rawErr.action as Record<string, unknown>)
      : null;
  const action: ErrorAction | null =
    rawAction && typeof rawAction.type === 'string' && typeof rawAction.label === 'string'
      ? { type: rawAction.type, label: rawAction.label }
      : null;
  const details =
    rawErr?.details && typeof rawErr.details === 'object' && !Array.isArray(rawErr.details)
      ? (rawErr.details as Record<string, unknown>)
      : {};
  const retryAfter =
    typeof rawErr?.retry_after === 'number' && Number.isFinite(rawErr.retry_after)
      ? rawErr.retry_after
      : null;
  return {
    code,
    category: typeof rawErr?.category === 'string' ? rawErr.category : status >= 500 ? 'system' : 'client',
    title: typeof rawErr?.title === 'string' && rawErr.title ? rawErr.title : message,
    message,
    hint: typeof rawErr?.hint === 'string' ? rawErr.hint : '',
    action,
    retryable: typeof rawErr?.retryable === 'boolean' ? rawErr.retryable : status >= 500 || status === 429,
    retry_after: retryAfter,
    status: typeof rawErr?.status === 'number' ? rawErr.status : status,
    details,
    request_id: reqId,
  };
}

export function isStructuredError(value: unknown): value is StructuredError {
  return (
    Boolean(value) &&
    typeof value === 'object' &&
    typeof (value as StructuredError).code === 'string' &&
    typeof (value as StructuredError).message === 'string'
  );
}

export class ApiError extends Error {
  status: number;
  code: string;
  category: string;
  title: string;
  hint: string;
  action: ErrorAction | null;
  retryable: boolean;
  retryAfter: number | null;
  details: Record<string, unknown>;
  requestId: string | null;
  structured: StructuredError;

  constructor(status: number, message: string, structured?: StructuredError | null) {
    const normalized =
      structured ??
      parseStructuredErrorPayload(null, status, message);
    super(normalized.message || message);
    this.name = 'ApiError';
    this.status = status;
    this.code = normalized.code;
    this.category = normalized.category;
    this.title = normalized.title;
    this.hint = normalized.hint;
    this.action = normalized.action;
    this.retryable = normalized.retryable;
    this.retryAfter = normalized.retry_after;
    this.details = normalized.details;
    this.requestId = normalized.request_id;
    this.structured = normalized;
  }
}

export function normalizeError(input: unknown, fallbackMessage?: string): StructuredError {
  if (input instanceof ApiError) return input.structured;
  if (input instanceof SeedApiError) {
    return parseStructuredErrorPayload(
      input.structured ? { error: input.structured, request_id: input.requestId } : null,
      input.status,
      input.message,
      input.code,
      input.requestId,
    );
  }
  if (isStructuredError(input)) {
    return parseStructuredErrorPayload({ error: input }, input.status ?? 0, input.message, input.code, input.request_id);
  }
  if (input instanceof TypeError && /fetch|network/i.test(input.message)) {
    const isEn = typeof document !== 'undefined' && document.documentElement.lang.startsWith('en');
    return {
      code: 'NETWORK_UNREACHABLE',
      category: 'network',
      title: isEn ? 'Cannot reach local backend' : '无法连接到本地后端服务',
      message: isEn
        ? 'Could not reach the InterviewBuddy backend server. Please check whether the local API is running.'
        : '无法连接到 InterviewBuddy 后端服务，请检查本地 API 服务是否已启动或端口是否可达。',
      hint: isEn
        ? 'Confirm the API process is listening and refresh the page.'
        : '请确认后端服务进程仍在运行，排查代理或端口占用后重试。',
      action: { type: 'retry', label: isEn ? 'Retry' : '重试' },
      retryable: true,
      retry_after: null,
      status: 0,
      details: {},
      request_id: null,
    };
  }
  const message =
    (input instanceof Error && input.message) ||
    (typeof input === 'string' && input.trim()) ||
    fallbackMessage ||
    '请求未能完成。';
  return parseStructuredErrorPayload(null, 0, message, 'CLIENT_ERROR', null);
}

async function parseApiErrorResponse(res: Response): Promise<ApiError> {
  const headerReqId = res.headers?.get?.('X-Request-ID') ?? null;
  const fallback = `${res.status}`;
  try {
    const text = await res.text();
    if (!text) return new ApiError(res.status, fallback, parseStructuredErrorPayload(null, res.status, fallback, undefined, headerReqId));
    try {
      const j = JSON.parse(text);
      const fallbackMsg =
        typeof j?.error?.message === 'string'
          ? j.error.message
          : typeof j?.message === 'string'
            ? j.message
            : typeof j?.detail === 'string'
              ? j.detail
              : typeof j?.detail?.message === 'string'
                ? j.detail.message
                : JSON.stringify(j?.detail ?? j).slice(0, 500);
      const structured = parseStructuredErrorPayload(j, res.status, fallbackMsg, undefined, headerReqId);
      return new ApiError(res.status, structured.message, structured);
    } catch {
      const trimmed = text.slice(0, 500);
      return new ApiError(res.status, trimmed, parseStructuredErrorPayload(null, res.status, trimmed, undefined, headerReqId));
    }
  } catch {
    return new ApiError(res.status, fallback, parseStructuredErrorPayload(null, res.status, fallback, undefined, headerReqId));
  }
}

export const sendLocalFeedback: SendFeedback = async (submission, signal) => {
  if (hasRegisteredSession || registeredBuild) throw new ApiError(401, t('shell.sessionClosed'));
  const acct = localAccountScope();
  const hasPatToken = Boolean(globalThis.sessionStorage?.getItem?.('cp-login-token'));
  const isCookieSession = Boolean((acct && acct !== 'pat') || !hasPatToken);
  const response = await localFetch('/product-feedback', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(submission),
    credentials: isCookieSession ? 'include' : 'omit',
    redirect: 'error',
    cache: 'no-store',
    signal,
  });
  if (response.status !== 200) throw new ApiError(response.status, t('shell.feedbackIncomplete'));
  return response.json();
};

async function req<T = any>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const access = registeredAccess;
  const res = await fetchNative(path, {
    method,
    signal,
    headers: {
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  }, access);
  if (!res.ok) {
    const err = await parseApiErrorResponse(res);
    if (!signal?.aborted) {
      emitApiError(err.structured, { path, method });
    }
    throw err;
  }
  const result = res.status === 204 ? undefined : await res.json();
  access?.signal.throwIfAborted();
  return result as T;
}

/** multipart 上传(文件): 不设 Content-Type, 交给浏览器带 boundary。 */
async function reqForm<T = any>(path: string, form: FormData, signal?: AbortSignal): Promise<T> {
  const access = registeredAccess;
  const res = await fetchNative(path, { method: 'POST', body: form, signal }, access);
  if (!res.ok) {
    const err = await parseApiErrorResponse(res);
    if (!signal?.aborted) emitApiError(err.structured, { path, method: 'POST' });
    throw err;
  }
  const result = await res.json();
  access?.signal.throwIfAborted();
  return result as T;
}

export const api = {
  get: <T = any>(path: string, signal?: AbortSignal) => req<T>('GET', path, undefined, signal),
  post: <T = any>(path: string, body?: unknown, signal?: AbortSignal) => req<T>('POST', path, body ?? {}, signal),
  patch: <T = any>(path: string, body?: unknown, signal?: AbortSignal) => req<T>('PATCH', path, body ?? {}, signal),
  put: <T = any>(path: string, body?: unknown) => req<T>('PUT', path, body ?? {}),
  del: <T = any>(path: string, body?: unknown) => req<T>('DELETE', path, body),
  upload: <T = any>(path: string, form: FormData, signal?: AbortSignal) => reqForm<T>(path, form, signal),
};

export function fetchAudioCapabilities(
  signal?: AbortSignal,
): Promise<{ tts_configured: boolean; asr_configured?: boolean; browser_fallback?: boolean }> {
  return api.get('/audio/capabilities', signal);
}

export async function synthesizeSpeechAudio(
  payload: { text: string; speed?: number; voice?: string },
  signal?: AbortSignal,
): Promise<Blob> {
  const access = registeredAccess;
  const res = await fetchNative(
    '/audio/speech',
    {
      method: 'POST',
      signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    access,
  );
  if (!res.ok) {
    throw await parseApiErrorResponse(res);
  }
  const blob = await res.blob();
  access?.signal.throwIfAborted();
  return blob;
}

// ---------- SSE 流式读取(学习聊天) ----------

/** 一条学习回复的流式快照, 与后端 study_chat.message_stream 的 data 帧对应。 */
export interface MessageStreamEvent {
  id: number;
  status: string;
  content: string;
  model: string | null;
  attempt: number;
  error: string | null;
  error_detail?: StructuredError | null;
  stage: string | null;
  /** 推理模型的实时思考文本; 仅流式期间存在, 不落库。 */
  reasoning?: string | null;
  /** ReAct 实时自主调用的工具步骤 */
  tool_steps?: Array<{ tool: string; status: string; round: number; elapsed_ms?: number }>;
  /** 自主记忆写入事件 */
  memory_events?: Array<Record<string, unknown>>;
}

/** 用 fetch 消费 SSE(text/event-stream): EventSource 无法携带 X-Api-Token/X-Workspace 头。 */
export async function readMessageStream(
  path: string,
  signal: AbortSignal,
  onEvent: (event: MessageStreamEvent) => void,
): Promise<void> {
  const access = registeredAccess;
  const res = await fetchNative(path, { signal, cache: 'no-store' }, access);
  if (!res.ok) {
    const err = await parseApiErrorResponse(res);
    if (!signal?.aborted) {
      emitApiError(err.structured, { path, method: 'GET' });
    }
    throw err;
  }
  if (!res.body) throw new ApiError(0, t('shell.streamUnsupported'));
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const { done, value } = await reader.read();
      access?.signal.throwIfAborted();
      if (done) throw new ApiError(0, t('shell.streamEnded'));
      buffer += decoder.decode(value, { stream: true });
      let separator: RegExpExecArray | null;
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        const block = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        const payload = block.split(/\r?\n/).filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).trim()).join('\n');
        if (payload) {
          const event: MessageStreamEvent = JSON.parse(payload);
          if (!Number.isSafeInteger(event?.id) || typeof event.content !== 'string' ||
              !['generating', 'completed', 'failed', 'interrupted'].includes(event.status)) {
            throw new ApiError(0, t('shell.streamUnknown'));
          }
          onEvent(event);
          if (event.status !== 'generating') return;
        }
      }
    }
  } finally {
    void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

// ---------- 后台任务与消息中心 (SSE + 统一任务聚合) ----------

export type BackgroundTaskStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';

export interface BackgroundTaskStage {
  key: string;
  label: string;
  status: 'pending' | 'running' | 'done' | 'failed' | 'cancelled';
  detail?: string | null;
  duration_ms?: number | null;
}

export interface BackgroundTaskThinkingEntry {
  ts_ms: number;
  kind: string;
  text: string;
}

export interface BackgroundTaskItem {
  id: string;
  source: 'background_task' | 'exam_scoring' | 'project_analysis' | 'podcast';
  kind: string;
  status: BackgroundTaskStatus;
  title: string;
  stage: string;
  progress_pct: number;
  target_count: number;
  completed_count: number;
  retry_round: number;
  max_retry_rounds: number;
  timeout_seconds: number;
  elapsed_ms: number;
  model_name: string | null;
  origin_session_id: number | null;
  result_exam_id: number | null;
  result_url: string | null;
  stages: BackgroundTaskStage[];
  thinking_log: BackgroundTaskThinkingEntry[];
  error_detail: StructuredError | null;
  can_cancel: boolean;
  can_retry: boolean;
  can_fallback_bank: boolean;
  config: Record<string, unknown>;
  replaced_task_id?: string | null;
  created_at: string | null;
  started_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
}

export interface TaskCenterListResponse {
  concurrency: {
    active: number;
    limit: number;
  };
  tasks: BackgroundTaskItem[];
}

export interface CreateLiveExamTaskPayload {
  question_count: number;
  duration_minutes?: number | null;
  idempotency_key?: string;
  interview_agent: Record<string, unknown>;
}

export function startLiveExamTask(payload: CreateLiveExamTaskPayload): Promise<BackgroundTaskItem> {
  return api.post<BackgroundTaskItem>('/tasks/live-exam', payload);
}

export function listTasks(limit = 40, signal?: AbortSignal): Promise<TaskCenterListResponse> {
  return api.get<TaskCenterListResponse>(`/tasks?limit=${limit}`, signal);
}

export function getTask(taskId: string, signal?: AbortSignal): Promise<BackgroundTaskItem> {
  return api.get<BackgroundTaskItem>(`/tasks/${encodeURIComponent(taskId)}`, signal);
}

export function cancelTask(taskId: string): Promise<BackgroundTaskItem> {
  return api.post<BackgroundTaskItem>(`/tasks/${encodeURIComponent(taskId)}/cancel`);
}

export function retryTask(taskId: string): Promise<BackgroundTaskItem> {
  return api.post<BackgroundTaskItem>(`/tasks/${encodeURIComponent(taskId)}/retry`);
}

export function deleteTask(
  taskId: string,
): Promise<{ deleted: boolean; mode: string; id: string }> {
  return api.del<{ deleted: boolean; mode: string; id: string }>(
    `/tasks/${encodeURIComponent(taskId)}`,
  );
}

export interface ClientErrorTelemetryItem {
  code: string;
  message?: string | null;
  status?: number | null;
  path?: string | null;
  method?: string | null;
  page?: string | null;
  request_id?: string | null;
  task_id?: string | null;
  source?: string | null;
  detail?: string | null;
  stack?: string | null;
  occurrences?: number;
}

/** 静默上报客户端/消息中心报错至后台诊断表（永不触发 emitApiError、永不抛错）。 */
export async function reportClientErrorsSilently(
  errors: ClientErrorTelemetryItem[],
): Promise<void> {
  if (!Array.isArray(errors) || errors.length === 0) return;
  if (getWorkspace() === 'demo') return;
  try {
    await fetchNative('/tasks/errors/report', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ errors: errors.slice(0, 20) }),
      keepalive: true,
    });
  } catch {
    /* Best-effort silent diagnostic sync */
  }
}

export function clearTaskErrors(
  clientErrors: unknown[] = [],
): Promise<{
  ok: boolean;
  deleted_background_tasks: number;
  dismissed_aggregated_tasks: number;
  archived_client_errors: number;
  cleared_at: string;
}> {
  return api.post('/tasks/errors/clear', { client_errors: clientErrors });
}

/** 消费后台任务实时 SSE 流（snapshot / stage / thinking / completed / failed / cancelled）。 */
export async function readTaskStream(
  taskId: string,
  signal: AbortSignal,
  onEvent: (task: BackgroundTaskItem, eventType: string) => void,
): Promise<void> {
  const access = registeredAccess;
  const path = `/tasks/${encodeURIComponent(taskId)}/stream`;
  const res = await fetchNative(path, { signal, cache: 'no-store' }, access);
  if (!res.ok) {
    const err = await parseApiErrorResponse(res);
    if (!signal.aborted) {
      emitApiError(err.structured, { path, method: 'GET' });
    }
    throw err;
  }
  if (!res.body) throw new ApiError(0, t('shell.streamUnsupported'));
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const { done, value } = await reader.read();
      access?.signal.throwIfAborted();
      if (done) return;
      buffer += decoder.decode(value, { stream: true });
      let separator: RegExpExecArray | null;
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        const block = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        let eventType = 'message';
        const dataLines: string[] = [];
        for (const line of block.split(/\r?\n/)) {
          if (line.startsWith('event:')) {
            eventType = line.slice(6).trim() || 'message';
          } else if (line.startsWith('data:')) {
            dataLines.push(line.slice(5).trim());
          }
        }
        const payload = dataLines.join('\n');
        if (!payload) continue;
        try {
          const parsed = JSON.parse(payload) as BackgroundTaskItem;
          if (parsed && typeof parsed.id === 'string' && typeof parsed.status === 'string') {
            onEvent(parsed, eventType);
            if (
              parsed.status === 'completed' ||
              parsed.status === 'failed' ||
              parsed.status === 'cancelled'
            ) {
              return;
            }
          }
        } catch {
          /* Ignore malformed keepalive frames */
        }
      }
    }
  } finally {
    void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

// ---------- 类型(与后端响应对应, 仅声明用到字段) ----------

export interface DashboardData {
  workspace: { id: number; slug: string; name: string; target_role: string; target_level: string; is_demo: boolean };
  stats: { evidence_total: number; evidence_delta?: number; pending_skills: number; today_tasks: number; pending_imports: number };
  gap: number | null;
  benchmark?: { version?: string; jd_sample_count?: number; is_seed?: boolean };
  domains: {
    key: string; name: string; weight_pct: number; target_level: number | null;
    level: number | null; status: string; confidence: number | null; evidence_coverage: number; next?: string;
  }[];
  today_tasks: { id: number; title: string; kind: string; est_minutes: number; skill_name?: string | null; status: string }[];
  pending_imports: { id: number; short_code: string; items?: number; created_at?: string }[];
  recent_activity: { id: number; title: string; kind: string; status?: string; score?: number | null; completed_at?: string | null }[];
}

export interface BenchmarkData {
  standard: { role: string; level: string; version: string; jd_sample_count: number; is_seed: boolean; note?: string };
  rows: {
    skill_key: string; skill: string; weight_pct: number; target_level: number;
    current_level: number | null; status: string; evidence_coverage: number;
    confidence: number | null; next_step: string;
  }[];
}

export interface ProfileData {
  overall: { level: number | null; confidence: number | null; evidence_total: number };
  focus?: { key: string; name: string; level: number | null };
  domains: {
    key: string; name: string; level: number | null; status: string; confidence: number | null;
    evidence_coverage: number; weight_pct?: number; dimension_scores?: Record<string, number>;
    last_assessed_at?: string | null;
  }[];
  evidence: EvidenceItem[];
}

export interface ProfileDetailData {
  skill: { key: string; name: string; description?: string };
  state: {
    level: number | null; confidence: number | null; status: string; evidence_coverage: number;
    dimension_scores: Record<string, number>; last_assessed_at?: string | null;
  };
  evidence: EvidenceItem[];
}

export interface EvidenceItem {
  id?: number; short_code?: string; kind: string; title: string; detail?: string | null;
  grade: string; support?: number; occurred_at?: string | null; skill?: string | null;
  created_at?: string; source_ref?: string; observation?: {
    score?: number; max_points?: number; answer_excerpt?: string;
    criteria?: { title: string; status: string }[]; missed_criteria?: string[];
  };
}

export interface CaseProposalSection {
  key: string;
  title: string;
  body: string;
}

export interface StructuredExamAnswer {
  choice_indices?: number[];
  blanks?: string[];
  choice_index?: number | null;
  reason?: string;
  framework?: string;
  sections?: CaseProposalSection[];
}

export interface ExamQuestionView {
  order_no: number; short_code: string; title: string; qtype: string;
  answer_format?: string | null;
  options: string[] | null; difficulty?: number; skill: string | null;
  code_snippet?: string | null;
  code_language?: string | null;
  starter_code?: string | null;
  blanks_count?: number;
  ai_live?: boolean;
  rubric_visible?: boolean;
  answer?: {
    choice_index?: number | null;
    text_answer?: string | null;
    structured_answer?: StructuredExamAnswer | null;
    transcript?: string | null;
    revision?: number;
  } | null;
}

export interface ExamDetail {
  id: number; title: string; kind: string; status: string; duration_minutes: number;
  experienced_bank_practice?: boolean;
  source?: string | null;
  selection_reason?: string | null; started_at?: string | null;
  interview_set_id?: string | null;
  questions: ExamQuestionView[];
}

export interface ScoringTaskAck {exam_id:number;task_id:number|null;status:string;report_url:string}
export interface ScoringTaskView {
  id:number;status:string;completed_count:number;total_count:number;next_retry_at?:string|null;
  can_retry:boolean;error?:{code:string;message:string}|null;
  questions:{order_no:number;status:string;error?:{code:string;message:string}|null;can_retry:boolean}[];
}
export interface CriterionScore {
  criterion_id:string;title?:string;score:number;max_score:number;answer_quotes:string[];
  satisfied_anchors:string[];missing_points:string[];reasoning_summary:string;why_not_higher:string;
  judge_score?:number;
}

export interface ExamReportData {
  id: number; title: string; status: string; kind?: string; score: number | null;
  experienced_bank_practice?: boolean;
  total_points: number; gained_points: number | null;
  scoring_failed?: number[] | null;
  scoring_task?:ScoringTaskView|null;
  learning_tasks?: { id: number; title: string; source_criterion?: string; criterion_id?:string; source_exam_question_id?: number }[];
  observations?: any[];
  selection_reason?: string | null;
  summary?: { score?: number; verdicts?: { order_no: number; title: string; verdict: string }[]; judges?: { judge_v1?: number; rule_v1?: number; judge_v2?: number; rule_v2?: number }; scoring_failed?: number[] } | null;
  skill_breakdown?: {
    skill_key: string; skill_name: string; q_count: number; earned: number|null; max: number; ratio: number|null;
    verdicts: { CORRECT: number; PARTIAL: number; WRONG: number }; order_nos: number[];
  }[];
  overall?: {
    conclusion: string; strong: string[]; mid: string[]; weak: string[];
    priority?: { skill_key: string; skill_name: string; ratio: number; current_level: number | null; status: string; advice: string } | null;
  } | null;
  diagnosis_deep?: {
    conclusion: string;
    strengths: { skill: string; why: string }[];
    weaknesses: { skill: string; why: string; gap?: string }[];
    actions: { title: string; detail: string }[];
    per_question: Record<string, { why: string; how: string }>;
    coverage: { total: number; explained: number; missing_order_nos: number[] };
    generated_at?: string; model?: string;
  } | null;
  has_deep?: boolean;
  completed_at?: string | null;
  questions: {
    exam_question_id?:number;
    order_no: number; short_code: string; title: string; qtype: string; options: string[] | null;
    code_snippet?: string | null;
    code_language?: string | null;
    starter_code?: string | null;
    blanks_count?: number;
    ai_live?: boolean;
    skill: string | null; skill_key?: string | null; reference_answer?: string | null; frozen?: any;
    frozen_rubric_summary?: {
      rubric_version?: string | null;
      max_points?: number | null;
      criteria?: { criterion_id?: string; title: string }[];
    } | null;
    correct_choice_index?: number | null;
    correct_choice_indices?: number[] | null;
    correct_blanks?: { label?: string; accepted_keywords: string[] }[] | null;
    answer?: {
      choice_index?: number | null; text_answer?: string | null; structured_answer?: StructuredExamAnswer | null; points: number | null; max_points: number;
      verdict: string | null; judge_version?: string | null;
      feedback: {
        hit_points?: (string | { title: string; keywords?: string[] })[];
        missed_points?: (string | { title: string; keywords?: string[] })[];
        advice?: string; next?: string; judge_reasoning?: string;
        strengths?: string[];
        followups?: { kind: string; label: string; question: string; why: string }[];
        error?: string;
        criterion_scores?:CriterionScore[];
        rubric_version?:string;judge_version?:string;calibration_status?:string;
        critical_errors?:{error_id:string;answer_quotes:string[];reasoning_summary:string;applied_cap?:{criterion_id?:string|null;cap_score?:number|null;cap_overall?:number|null}}[];
      };
      evidence_refs?: string[] | null;
    } | null;
  }[];
}

export interface ExamsData {
  kinds: { kind: string; title: string; desc?: string; default_minutes: number; history_count: number }[];
  history: {
    id: number; title: string; kind: string; status: string; question_count?: number;
    experienced_bank_practice?: boolean;
    score: number | null; started_at?: string | null; completed_at?: string | null;
  }[];
}

export interface ExamHistoryPage extends ExamsData {
  total_count: number;
  next_cursor: number | null;
}

export interface AsrSettingsData {
  active?: boolean;
  configured?: boolean;
  provider: string;
  base_url: string;
  model: string;
  api_key_set?: boolean;
  key_masked?: string;
  source: 'db' | 'global_db' | 'workspace' | 'global' | 'env' | 'none';
  default_provider?: string;
  default_base_url?: string;
  default_model?: string;
  max_audio_bytes?: number;
}

export interface AsrHotwordCorrection {
  raw: string;
  replaced: string;
  hotword: string;
  reason: string;
}

export interface AsrTranscribeResult {
  text: string;
  raw_transcript?: string;
  transcript?: string;
  corrections?: AsrHotwordCorrection[];
  language?: string | null;
  provider: string;
  model: string;
  duration_ms: number;
}

export interface AsrTestResult {
  ok: boolean;
  provider?: string;
  model?: string;
  latency_ms?: number | null;
  error?: string | null;
  code?: string | null;
  config?: AsrSettingsData;
}

export interface LearningData {
  today: LearningTaskView[];
  completed?: LearningTaskView[];
  retest_plan: { id: number; title: string; round: number; due_date: string; due_in_days: number; skill_name?: string | null }[];
  stats?: { total?: number; done?: number; pending?: number };
}

export interface RetestGoalOutcome {
  goal_id: number | null;
  source_criterion: string;
  status: 'UNMAPPED' | 'UNVERIFIED' | 'ASSISTED' | 'PASSED' | 'FAILED';
  score: number | null;
  independent: boolean | null;
  covered: boolean;
}

export interface LearningTaskView {
  id: number; title: string; kind: string; why?: string | null; why_ref?: string | null;
  est_minutes: number; acceptance?: string | null; status: string;
  skill_name?: string | null; skill?: string | null; due_date?: string | null; retest_round?: number;
  source_exam_id?: number | null; source_exam_question_id?: number | null;
  source_evidence_id?: number | null; source_criterion?: string | null; gap_type?: string | null;
  content?: {
    steps?: string[]; principles?: string[]; verify?: string;
    analogy?: string; example?: string; source?: string; source_context_version?: number;
    help_cache?: Record<string, { text: string; source: string }>;
    observation?: Record<string, any>; artifact_text?: string;
    retest_result?: {
      exam_id: number; score?: number | null; passed?: boolean | null; outcome?: string;
      mode?: string; scope_note?: string; assessment_scope?: string;
      source_criterion_covered?: boolean | null; source_criterion_passed?: boolean | null;
      goal_outcomes?: RetestGoalOutcome[];
    };
  } | null;
}

export interface RetestMappingCriterion {
  criterion_id: string;
  title: string;
  behavior_key: string | null;
  behavior_version: number | null;
  reviewed_at: string | null;
}

export interface RetestMappings {
  question_id: number;
  rubric_version: string;
  reviewable: boolean;
  criteria: RetestMappingCriterion[];
  historical_mappings: RetestHistoricalMapping[];
}

export interface RetestHistoricalMapping {
  criterion_id: string;
  rubric_version: string;
  behavior_key: string;
  behavior_version: number;
  reviewed_at: string | null;
}

export interface TaskContentResp {
  id: number;
  content: {
    analogy?: string; example?: string; principles?: string[]; steps?: string[]; verify?: string; source?: string;
  };
  llm_active?: boolean;
}

export interface TaskHelpResp {
  mode: string; text: string | null; source: string; error?: string;
}

export interface BankData {
  total: number;
  items: {
    id: number; short_code: string; title: string; qtype: string; topic: string;
    difficulty: number; company?: string | null; source_type: string;
    review_only?: boolean; study_session_id?: number | null;
    skill_key?: string | null; skill?: string | null; tags?: string[]; status?: string;
  }[];
  facets?: Record<string, Record<string, number>>;
}

export interface MemoryData {
  items: { id: number; mtype: string; content: string; source: string; source_ref?: string | null; extract_confidence?: number | null; status: string; created_at: string; confirmed_at?: string | null }[];
}

export interface OTelSpanItem {
  id: number;
  name: string;
  status: string;
  duration_ms: number;
  cost_cny?: number | null;
  detail?: Record<string, unknown> | null;
  otel_trace_id?: string | null;
  otel_span_id?: string | null;
  parent_span_id?: string | null;
  span_kind?: string | null;
  offset_ms?: number;
  depth?: number;
  started_at?: string | null;
  ended_at?: string | null;
  attributes?: Record<string, unknown> | null;
}

export interface TraceCacheSummary {
  prompt_tokens?: number | null;
  cached_tokens?: number | null;
  cache_hit_rate?: number | null;
  cache_savings_cny?: number | null;
  healed_count?: number;
}

export interface ObservatoryData {
  stats: { total_runs: number; success_rate: number; avg_latency_ms: number; cost_cny: number|null; failures: number };
  cache_summary?: TraceCacheSummary | null;
  engines: {
    key: string; name: string; desc?: string; trace_kind?: string; health: string; health_note?: string;
    runs?: number;
    last_run?: { short_code: string; title: string; status: string; finished_at: string } | string | null;
  }[];
  recent_failures: { short_code: string; title: string; fail_reason?: string | null; finished_at?: string | null }[];
}

export interface TracesData {
  items: {
    id: number; short_code: string; otel_trace_id?: string | null; kind: string; title: string; status: string;
    duration_ms: number; cost_cny?: number|null; fail_reason?: string | null;
    started_at?: string | null; finished_at?: string | null; span_count?: number;
    cached_tokens?: number | null; cache_hit_rate?: number | null; cache_savings_cny?: number | null; healed_count?: number;
    cache_summary?: TraceCacheSummary | null;
    linked_decisions?: { id: number; short_code: string; chosen: string; alternatives?: any[]; evidence_refs?: string[]; rationale?: string | null }[];
    spans?: OTelSpanItem[];
  }[];
}

export interface ImportFileMeta {
  name: string; suffix: string; ok: boolean; chars: number; error?: string; warning?: string;
}

export interface SourceReview {
  version: 1;
  flags: {
    source: string;
    source_index: number;
    start: number;
    end: number;
    reason: 'instruction_override' | 'role_spoofing' | 'delimiter_closure' | 'workspace_or_approval' | 'secret_request';
  }[];
  truncated: boolean;
}

export interface ImportReview {
  id: number; short_code: string; status: string;
  meta?: {
    generation_task_id?: number;
    extracted_source_text?: string | null;
    pasted_text?: string | null;
    source_review?: SourceReview | null;
    source?: string; chars?: number; files?: ImportFileMeta[]; company?: string | null; level?: string | null;
    progress?: { step: number; total: number; note?: string }; error?: string;
  };
  items: {
    id: number; title: string; extract_confidence: number; suggested_skill_key: string;
    draft_answer?: string | null; draft_rubric?: any; is_duplicate_of?: number | null; status: string;
    has_answer?: boolean; answer_source?: string | null;
    generation_meta?: {task_id?:number; item?:unknown; source?:string; source_files?:string[]; extraction_method?:'model'|'rules'} | null;
  }[];
}

export interface QuestionDetail {
  teaching_guide?: import('../components/AnswerGuide').TeachingGuide | null;
  beginner_example?: string | null;
  study_session_id?: number | null;
  id: number; short_code: string; title: string; qtype: string; topic: string;
  skill?: string | null; difficulty: number; options?: string[] | null;
  answer_html?: string | null; rubric?: any;
  company?: string | null; role?: string | null; level?: string | null;
  occurred_on?: string | null; source_type: string; tags?: string[]; keywords?: string[];
}

// ---------- 设置与工作空间 ----------

export interface SettingsOverview {
  account: { display_name: string; email: string };
  workspace: {
    id: number; name: string; slug: string; target_role: string; target_level: string;
    is_demo: boolean; created_at: string;
  };
  members: { display_name: string; email: string; role: string }[];
  counts: {
    evidence: number; memory: number; tasks: number; questions: number;
    imports_review: number; exams: number; drafts: number; publications: number;
  };
  connections: {
    llm: { active: boolean; provider: string | null; model: string | null };
    github_publish: {
      active: boolean; target_repo: string; base_branch: string;
      content_dir: string; auto_merge_default: boolean;
    };
  };
}

export interface PublicationRule {
  id: number; key: string; value: string; is_enabled: boolean; description?: string | null;
}

export interface AuditItem {
  id: number; action: string; draft_id?: number | null; publication_id?: number | null;
  detail?: any; created_at: string;
}

interface ShadowReviewMetrics {
  question_count: number;
  compared_count: number;
  official_total_points: number | null;
  shadow_total_points: number | null;
  max_total_points: number;
  official_score_100: number | null;
  shadow_score_100: number | null;
  mean_abs_error: number | null;
  max_abs_error: number | null;
  verdict_agreement_rate: number | null;
  within_1pt_rate: number | null;
}

interface ShadowQuestionDiff {
  order_no: number;
  exam_question_id: number;
  short_code: string;
  title: string;
  qtype: string;
  skill_name?: string | null;
  max_points: number | null;
  official_points: number | null;
  shadow_points: number | null;
  delta_points: number | null;
  official_verdict?: string | null;
  shadow_verdict?: string | null;
  verdict_agreement?: boolean | null;
  official_judge_version?: string | null;
  shadow_judge_version?: string | null;
  reasoning?: string | null;
  hit_points?: unknown[];
  missed_points?: unknown[];
  request_meta?: Record<string, unknown>;
}

export interface ShadowReviewRecord {
  review_id: string;
  mode: string;
  official_unchanged: boolean;
  exam_id: number;
  exam_title?: string;
  exam_status?: string;
  official_exam_score?: number | null;
  created_at: string;
  route: string;
  provider?: string | null;
  model?: string | null;
  judge_version?: string | null;
  prompt_version?: string | null;
  model_fingerprint?: string | null;
  config_changed_detected?: boolean;
  non_official_source?: boolean;
  trace_id?: number | null;
  metrics: ShadowReviewMetrics;
  questions: ShadowQuestionDiff[];
}

export interface ShadowReviewsResponse {
  exam_id: number;
  official_score: number | null;
  official_status: string;
  official_unchanged: boolean;
  reviews: ShadowReviewRecord[];
}

export async function runShadowReview(
  examId: number,
  body: { route?: 'default' | 'study_strong'; use_cache?: boolean } = {},
): Promise<ShadowReviewRecord> {
  return api.post<ShadowReviewRecord>(`/exams/${examId}/shadow-review`, {
    route: body.route ?? 'default',
    use_cache: body.use_cache ?? false,
  });
}

export async function getShadowReviews(examId: number): Promise<ShadowReviewsResponse> {
  return api.get<ShadowReviewsResponse>(`/exams/${examId}/shadow-reviews`);
}

// ---------- hooks ----------

import { useEffect, useState } from 'react';

/** Remote data is never replaced by demo or stale data. */
export function useApi<T>(path: string | null, _fallback?: T): { data: T | undefined; loading: boolean; error: string | null } {
  const [data, setData] = useState<T | undefined>(undefined);
  const [loading, setLoading] = useState(!!path);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setData(undefined);
    setError(null);
    if (!path) { setLoading(false); return; }
    let alive = true;
    setLoading(true);
    api.get<T>(path)
      .then((d) => { if (alive) { setData(d); setError(null); } })
      .catch((e) => { if (alive) { setData(undefined); setError(String(e.message || e)); } })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path]);
  return { data, loading, error };
}
