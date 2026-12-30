import { t } from '../i18n';
import {
  createStreamAccumulator,
  reduceStreamWireFrame,
  type StreamWireAccumulator,
} from '../interview/chat/streamPartsReducer';

// InterviewBuddy API client — 后端 FastAPI (127.0.0.1:8000)
// 认证: X-Api-Token; 工作空间: X-Workspace (默认 personal)

import {
  localAccountScope,
  localFetch,
  localWorkspace,
  requiresLocalLogin,
  selectLocalWorkspace,
  switchLocalWorkspace,
} from './localTransport';
import type { SendFeedback } from './feedback';
import type { TeachingBlock } from '../interview/teaching/teachingTypes';

export { requiresLocalLogin };

export function workspaceStorageKey(key: string): string {
  const workspace = getWorkspace();
  const acct = localAccountScope();
  if (acct && acct !== 'pat') {
    return `cp:u:${acct}:ws:${workspace}:${key}`;
  }
  return workspace === 'personal' ? key : `${key}:${workspace}`;
}

export function getWorkspace(): string {
  return localWorkspace();
}

export function getSessionNamespaceKey(): string {
  return `${localAccountScope() || 'anon'}:${getWorkspace()}`;
}

export function selectWorkspace(slug: string) {
  selectLocalWorkspace(slug);
}

export function switchWorkspace(slug: string) {
  switchLocalWorkspace(slug);
}

export async function downloadNativeBlob(path: string, signal?: AbortSignal): Promise<Blob> {
  const res = await localFetch(path, { signal });
  if (!res.ok) throw await parseApiErrorResponse(res);
  return res.blob();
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

function emitApiError(error: StructuredError, meta?: ApiErrorMeta): void {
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

function isStructuredError(value: unknown): value is StructuredError {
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

async function req<T = any>(method: string, path: string, body?: unknown, signal?: AbortSignal, approvalTool?: string): Promise<T> {
  const res = await localFetch(path, {
    method,
    signal,
    headers: {
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  }, approvalTool);
  if (!res.ok) {
    const err = await parseApiErrorResponse(res);
    if (!signal?.aborted) {
      emitApiError(err.structured, { path, method });
    }
    throw err;
  }
  const result = res.status === 204 ? undefined : await res.json();
  return result as T;
}

/** multipart 上传(文件): 不设 Content-Type, 交给浏览器带 boundary。 */
async function reqForm<T = any>(path: string, form: FormData, signal?: AbortSignal): Promise<T> {
  const res = await localFetch(path, { method: 'POST', body: form, signal });
  if (!res.ok) {
    const err = await parseApiErrorResponse(res);
    if (!signal?.aborted) emitApiError(err.structured, { path, method: 'POST' });
    throw err;
  }
  return (await res.json()) as T;
}

export const api = {
  get: <T = any>(path: string, signal?: AbortSignal) => req<T>('GET', path, undefined, signal),
  post: <T = any>(path: string, body?: unknown, signal?: AbortSignal, approvalTool?: string) =>
    req<T>('POST', path, body ?? {}, signal, approvalTool),
  patch: <T = any>(path: string, body?: unknown, signal?: AbortSignal) => req<T>('PATCH', path, body ?? {}, signal),
  put: <T = any>(path: string, body?: unknown) => req<T>('PUT', path, body ?? {}),
  del: <T = any>(path: string, body?: unknown) => req<T>('DELETE', path, body),
  upload: <T = any>(path: string, form: FormData, signal?: AbortSignal) => reqForm<T>(path, form, signal),
};

export function fetchAudioCapabilities(
  signal?: AbortSignal,
): Promise<{
  tts_configured: boolean;
  asr_configured?: boolean;
  browser_fallback?: boolean;
  tts_streaming?: boolean;
  tts_pcm_streaming?: boolean;
}> {
  return api.get('/audio/capabilities', signal);
}

export interface SpeechAudioStreamHandle {
  format: 'pcm' | 'mp3';
  sampleRate: number;
  response: Response;
  stream: ReadableStream<Uint8Array> | null;
}

export async function openSpeechAudioStream(
  payload: {
    text: string;
    speed?: number;
    voice?: string;
    stream?: boolean;
    response_format?: 'mp3' | 'pcm';
  },
  signal?: AbortSignal,
): Promise<SpeechAudioStreamHandle> {
  const res = await localFetch(
    '/audio/speech',
    {
      method: 'POST',
      signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ stream: true, ...payload }),
    },
  );
  if (!res.ok) {
    throw await parseApiErrorResponse(res);
  }
  const formatHeader = (res.headers.get('x-audio-format') || '').trim().toLowerCase();
  const contentType = (res.headers.get('content-type') || '').trim().toLowerCase();
  const isPcm = formatHeader === 'pcm' || contentType.includes('audio/pcm');
  let parsedRate = Number.parseInt(res.headers.get('x-audio-sample-rate') || '', 10);
  if (!Number.isFinite(parsedRate) || parsedRate < 8000) {
    const rateMatch = contentType.match(/(?:^|[;\s])rate\s*=\s*(\d{4,6})(?:$|[;\s])/i);
    if (rateMatch) parsedRate = Number.parseInt(rateMatch[1], 10);
  }
  const sampleRate = Number.isFinite(parsedRate) && parsedRate >= 8000 ? parsedRate : 24000;
  return {
    format: isPcm ? 'pcm' : 'mp3',
    sampleRate,
    response: res,
    stream: res.body ?? null,
  };
}

export async function synthesizeSpeechAudio(
  payload: { text: string; speed?: number; voice?: string; stream?: boolean; response_format?: 'mp3' | 'pcm' },
  signal?: AbortSignal,
): Promise<Blob> {
  const res = await localFetch(
    '/audio/speech',
    {
      method: 'POST',
      signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  );
  if (!res.ok) {
    throw await parseApiErrorResponse(res);
  }
  return res.blob();
}

// ---------- SSE 流式读取(学习聊天) ----------

/** 工具入参结构化键值芯片（Observation 抽屉 Input 区）。 */
interface ToolInputField {
  k: string;
  v: string;
}

/** 工具脱敏结构化观察摘要（Observation 抽屉 Observation 区）。 */
interface ToolObservationPreview {
  items?: string[];
  code_excerpt?: string;
  recovery_hint?: string;
  total_bytes?: number;
  has_full_output?: boolean;
}

/** Plan C 思考部件。 */
export interface MessageThoughtPart {
  id: string;
  kind: 'thought';
  round: number;
  parent_id?: string | null;
  status: 'streaming' | 'done' | string;
  title?: string;
  text: string;
  elapsed_ms?: number | null;
}

/** Plan C 工具调用与观察部件。 */
export interface MessageToolPart {
  id: string;
  kind: 'tool';
  round: number;
  batch_id?: string | null;
  parent_id?: string | null;
  tool: string;
  tool_call_id?: string;
  title_zh?: string;
  title_en?: string;
  args_summary?: string;
  input_fields?: ToolInputField[];
  status: 'running' | 'done' | 'error' | 'pending_approval' | string;
  elapsed_ms?: number | null;
  result_summary?: string;
  observation_preview?: ToolObservationPreview | null;
  error_code?: string | null;
  recovery_kind?: 'device_offline' | 'authorize_folder' | string | null;
  has_full_output?: boolean;
}

export type PlanStepStatus = 'pending' | 'in_progress' | 'completed' | 'skipped' | 'blocked';

export interface PlanStepItem {
  id: string;
  title: string;
  status: PlanStepStatus | string;
  note?: string | null;
}

export interface PlanCounts {
  total: number;
  completed: number;
  in_progress: number;
  pending: number;
  skipped: number;
  blocked: number;
}

/** Plan-as-a-Tool 结构化执行计划部件（单活体更新）。 */
export interface MessagePlanPart {
  id: string;
  kind: 'plan';
  round: number;
  status: 'pending' | 'in_progress' | 'completed' | 'blocked' | string;
  explanation?: string | null;
  steps: PlanStepItem[];
  counts?: PlanCounts;
}

/** Plan C 文本正文部件（单尾段落库时使用 ref:'content' + 可选切片 [start, end) 零冗余指针）。 */
export interface MessageTextPart {
  id: string;
  kind: 'text';
  round: number;
  status: 'streaming' | 'done' | string;
  text?: string;
  ref?: 'content';
  start?: number;
  end?: number;
}

/** Plan C 随文内联视觉教学卡片部件（流式携带完整 block，落库仅存 block_id 引用）。 */
export interface MessageVisualPart {
  id: string;
  kind: 'visual';
  round: number;
  status: 'done' | string;
  block_id: string;
  block_type?: string;
  tool_call_id?: string;
  block?: TeachingBlock;
}

export type MessagePart =
  | MessageThoughtPart
  | MessageToolPart
  | MessageTextPart
  | MessagePlanPart
  | MessageVisualPart;
export type ProcessTimelineItem = MessageThoughtPart | MessageToolPart;

export interface ProcessMeta {
  version?: number;
  total_ms?: number;
  thinking_ms?: number;
  tool_count?: number;
  thought_count?: number;
  step_count?: number;
  error_count?: number;
  has_thought?: boolean;
  has_plan?: boolean;
}

export interface ToolCallOutputDetail {
  tool_call_id: string;
  tool: string;
  title_zh: string;
  title_en: string;
  status: string;
  elapsed_ms?: number | null;
  truncated: boolean;
  summary: string;
  items: string[];
  code_excerpt?: string | null;
  text_excerpt?: string | null;
  recovery_hint?: string | null;
  total_bytes: number;
  error_code?: string | null;
  raw_json?: string | null;
}

/** 一条学习回复的流式帧（已由 readMessageStream 归约为统一事件视图）。 */
export interface MessageStreamEvent {
  type?: 'snapshot' | 'part_start' | 'part_delta' | 'part_update' | 'meta' | 'done';
  seq?: number;
  id: number;
  status: string;
  content: string;
  model: string | null;
  attempt: number;
  error: string | null;
  error_detail?: StructuredError | null;
  stage: string | null;
  /** 推理模型的实时思考文本。 */
  reasoning?: string | null;
  /** ReAct 实时自主调用的工具步骤（同时兼容 elapsed_ms 与 duration_ms）。 */
  tool_steps?: Array<{
    tool: string;
    status: string;
    round: number;
    elapsed_ms?: number | null;
    duration_ms?: number | null;
    args_summary?: string;
    result_summary?: string;
  }>;
  /** Plan C 规范有序部件流（thought / tool / plan / text / visual）。 */
  parts?: MessagePart[];
  /** Plan C 部件汇总元信息。 */
  parts_meta?: ProcessMeta | null;
  /** 随流或终态产出的视觉教学卡片列表。 */
  blocks?: TeachingBlock[];
  /** 兼容旧版过程时间线视图。 */
  process_timeline?: ProcessTimelineItem[];
  /** 兼容旧版过程元信息。 */
  process_meta?: ProcessMeta | null;
  /** 自主记忆写入事件 */
  memory_events?: Array<Record<string, unknown>>;
  /** 流式工具完成时可即时生效的原地 UI 效应（如当前会话右侧打开精读讲义/高亮章节）。 */
  client_effects?: Array<Record<string, unknown>>;
}

export function fetchToolCallOutput(
  sessionId: number,
  messageId: number,
  toolCallId: string,
): Promise<ToolCallOutputDetail> {
  return api.get<ToolCallOutputDetail>(
    `/study/sessions/${sessionId}/messages/${messageId}/tool-calls/${encodeURIComponent(toolCallId)}/output`,
  );
}

/** 用 fetch 消费 SSE(text/event-stream): 支持 Plan C 增量帧与断线 last_event_id 续传。 */
export async function readMessageStream(
  path: string,
  signal: AbortSignal,
  onEvent: (event: MessageStreamEvent) => void,
  options?: { lastEventId?: number; initialState?: Partial<StreamWireAccumulator> },
): Promise<void> {
  let accumulator: StreamWireAccumulator | null = options?.initialState
    ? createStreamAccumulator(options.initialState)
    : null;
  const canSendResume = Boolean(options?.lastEventId && options.lastEventId > 0 && accumulator !== null);
  const effectivePath = canSendResume
    ? `${path}${path.includes('?') ? '&' : '?'}last_event_id=${options!.lastEventId}`
    : path;
  const headers: Record<string, string> = {};
  if (canSendResume) {
    headers['Last-Event-ID'] = String(options!.lastEventId);
  }
  const res = await localFetch(effectivePath, { signal, cache: 'no-store', headers });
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
  const onAbort = () => {
    void reader.cancel().catch(() => {});
  };
  if (signal.aborted) {
    onAbort();
    signal.throwIfAborted();
  }
  signal.addEventListener?.('abort', onAbort, { once: true });
  try {
    for (;;) {
      const { done, value } = await reader.read();
      signal.throwIfAborted();
      if (done) throw new ApiError(0, t('shell.streamEnded'));
      buffer += decoder.decode(value, { stream: true });
      let separator: RegExpExecArray | null;
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        const block = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        const payload = block.split(/\r?\n/).filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).trim()).join('\n');
        if (payload) {
          const raw = JSON.parse(payload) as Record<string, unknown>;
          const frameType = typeof raw?.type === 'string' ? raw.type : 'snapshot';
          const isDeltaFrame =
            frameType === 'part_start' ||
            frameType === 'part_delta' ||
            frameType === 'part_update' ||
            frameType === 'meta';
          if (!Number.isSafeInteger(raw?.id)) {
            throw new ApiError(0, t('shell.streamUnknown'));
          }
          if (
            !isDeltaFrame &&
            (typeof raw.content !== 'string' ||
              !['generating', 'completed', 'failed', 'interrupted'].includes(String(raw.status)))
          ) {
            throw new ApiError(0, t('shell.streamUnknown'));
          }
          const reduced = reduceStreamWireFrame(accumulator, raw);
          accumulator = reduced.next;
          onEvent(reduced.event);
          if (reduced.event.status !== 'generating') return;
        }
      }
    }
  } finally {
    signal.removeEventListener?.('abort', onAbort);
    void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

// ---------- 后台任务与消息中心 (SSE + 统一任务聚合) ----------

type BackgroundTaskStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';

interface BackgroundTaskStage {
  key: string;
  label: string;
  status: 'pending' | 'running' | 'done' | 'failed' | 'cancelled';
  detail?: string | null;
  duration_ms?: number | null;
}

interface BackgroundTaskThinkingEntry {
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
  try {
    await localFetch('/tasks/errors/report', {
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
  const path = `/tasks/${encodeURIComponent(taskId)}/stream`;
  const res = await localFetch(path, { signal, cache: 'no-store' });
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
      signal.throwIfAborted();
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





export type {
  AsrHotwordCorrection,
  AsrTranscribeResult,
  BankData,
  ExamDetail,
  ExamHistoryPage,
  ExamQuestionView,
  ExamReportData,
  ExamsData,
  ImportReview,
  QuestionDetail,
  SettingsOverview,
  ShadowReviewRecord,
  ShadowReviewsResponse,
  StructuredExamAnswer,
  TracesData,
} from './clientTypes';

import type { ShadowReviewRecord, ShadowReviewsResponse } from './clientTypes';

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
