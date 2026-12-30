import { createRequestId } from "../../lib/requestId";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useNavigate } from "react-router-dom";
import {
  ApiError, api, cancelTask, clearTaskErrors, deleteTask,
  getWorkspace,
  listTasks,
  normalizeError,
  readTaskStream,
  reportClientErrorsSilently,
  retryTask,
  startLiveExamTask,
  subscribeApiErrors,
  workspaceStorageKey,
  type ApiErrorMeta,
  type BackgroundTaskItem,
  type CreateLiveExamTaskPayload,
  type StructuredError,
} from "../../api/client";
import { invalidateExamState } from "../../query/client";
import { attemptRouteStatuses, examHref } from "../exam/examState";
import { createErrorTelemetrySync } from "./errorTelemetrySync";

export type TaskCenterTab = "all" | "active" | "errors";

export interface WorkspaceErrorRecord {
  id: string;
  timestamp: string;
  unread: boolean;
  path?: string;
  method?: string;
  taskId?: string;
  error: StructuredError;
}

export interface ChatTaskBinding {
  sessionKey: string;
  compact: boolean;
  handoffNotice: boolean;
}

export interface TaskCenterContextValue {
  tasks: BackgroundTaskItem[];
  concurrency: { active: number; limit: number };
  errors: WorkspaceErrorRecord[];
  activeCount: number;
  unreadErrorCount: number;
  loading: boolean;
  drawerOpen: boolean;
  drawerTab: TaskCenterTab;
  selectedTaskId: string | null;
  selectedTask: BackgroundTaskItem | null;
  errorModalError: StructuredError | null;
  chatTaskBindings: Record<string, ChatTaskBinding>;
  bindTaskToChat: (taskId: string, sessionId?: number) => void;
  setTaskCompactInChat: (
    taskId: string,
    compact: boolean,
    options?: { sessionId?: number; handoffNotice?: boolean },
  ) => void;
  rebindUnscopedTasks: (newSessionId: number) => void;
  openDrawer: (tab?: TaskCenterTab, taskId?: string | null) => void;
  closeDrawer: () => void;
  setDrawerTab: (tab: TaskCenterTab) => void;
  selectTask: (taskId: string | null) => void;
  refresh: () => Promise<void>;
  trackTask: (task: Partial<BackgroundTaskItem> & { id: string; kind: string }) => void;
  launchLiveExamTask: (payload: CreateLiveExamTaskPayload) => Promise<BackgroundTaskItem>;
  cancelTaskById: (taskId: string) => Promise<BackgroundTaskItem | null>;
  retryTaskById: (taskId: string) => Promise<BackgroundTaskItem | null>;
  dismissTaskById: (taskId: string) => Promise<boolean>;
  dismissErrorRecord: (errorId: string) => void;
  fallbackToAuditedBank: (task: BackgroundTaskItem) => Promise<number | null>;
  reportError: (error: StructuredError, meta?: ApiErrorMeta & { taskId?: string }) => void;
  clearErrors: () => Promise<void>;
  markAllRead: () => void;
  openErrorDetail: (error: StructuredError) => void;
  closeErrorDetail: () => void;
}

const MAX_ERROR_RECORDS = 50;

function readStoredErrors(key: string): WorkspaceErrorRecord[] {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (item): item is WorkspaceErrorRecord =>
          Boolean(item) &&
          typeof item === "object" &&
          typeof item.id === "string" &&
          Boolean(item.error) &&
          typeof item.error.code === "string",
      )
      .slice(0, MAX_ERROR_RECORDS);
  } catch {
    return [];
  }
}

function writeStoredErrors(key: string, items: WorkspaceErrorRecord[]): void {
  try {
    localStorage.setItem(key, JSON.stringify(items.slice(0, MAX_ERROR_RECORDS)));
  } catch {
    /* Storage optional in private mode / tests */
  }
}

function isActiveStatus(status: string): boolean {
  return status === "queued" || status === "running";
}

function upsertTask(list: BackgroundTaskItem[], next: BackgroundTaskItem): BackgroundTaskItem[] {
  const idx = list.findIndex((item) => item.id === next.id);
  const merged = idx >= 0 ? list.map((item, i) => (i === idx ? next : item)) : [next, ...list];
  const active = merged.filter((t) => isActiveStatus(t.status));
  const inactive = merged.filter((t) => !isActiveStatus(t.status));
  return [...active, ...inactive];
}

function normalizeTrackedTask(
  task: Partial<BackgroundTaskItem> & { id: string; kind: string },
): BackgroundTaskItem {
  const now = new Date().toISOString();
  const status = task.status ?? "queued";
  const active = isActiveStatus(status);
  return {
    id: task.id,
    source: task.source ?? "background_task",
    kind: task.kind,
    status,
    title:
      task.title ??
      (task.kind === "import_interview_notes" ? "面经智能导入与筛选" : "后台任务"),
    stage: task.stage ?? status,
    progress_pct: typeof task.progress_pct === "number" ? task.progress_pct : active ? 5 : 100,
    target_count: typeof task.target_count === "number" ? task.target_count : 0,
    completed_count: typeof task.completed_count === "number" ? task.completed_count : 0,
    retry_round: typeof task.retry_round === "number" ? task.retry_round : 0,
    max_retry_rounds: typeof task.max_retry_rounds === "number" ? task.max_retry_rounds : 1,
    timeout_seconds: typeof task.timeout_seconds === "number" ? task.timeout_seconds : 180,
    elapsed_ms: typeof task.elapsed_ms === "number" ? task.elapsed_ms : 0,
    model_name: task.model_name ?? null,
    origin_session_id: task.origin_session_id ?? null,
    result_exam_id: task.result_exam_id ?? null,
    result_url: task.result_url ?? null,
    stages: Array.isArray(task.stages) ? task.stages : [],
    thinking_log: Array.isArray(task.thinking_log) ? task.thinking_log : [],
    error_detail: task.error_detail ?? null,
    can_cancel: typeof task.can_cancel === "boolean" ? task.can_cancel : active,
    can_retry: typeof task.can_retry === "boolean" ? task.can_retry : false,
    can_fallback_bank: typeof task.can_fallback_bank === "boolean" ? task.can_fallback_bank : false,
    config: task.config && typeof task.config === "object" ? task.config : {},
    replaced_task_id: task.replaced_task_id ?? null,
    created_at: task.created_at ?? now,
    started_at: task.started_at ?? null,
    updated_at: task.updated_at ?? now,
    finished_at: task.finished_at ?? null,
  };
}

const FALLBACK_CONTEXT: TaskCenterContextValue = {
  tasks: [],
  concurrency: { active: 0, limit: 3 },
  errors: [],
  activeCount: 0,
  unreadErrorCount: 0,
  loading: false,
  drawerOpen: false,
  drawerTab: "all",
  selectedTaskId: null,
  selectedTask: null,
  errorModalError: null,
  chatTaskBindings: {},
  bindTaskToChat: () => {},
  setTaskCompactInChat: () => {},
  rebindUnscopedTasks: () => {},
  openDrawer: () => {},
  closeDrawer: () => {},
  setDrawerTab: () => {},
  selectTask: () => {},
  refresh: async () => {},
  trackTask: () => {},
  launchLiveExamTask: (payload) => startLiveExamTask(payload),
  cancelTaskById: async (taskId) => cancelTask(taskId),
  retryTaskById: async (taskId) => retryTask(taskId),
  dismissTaskById: async () => false,
  dismissErrorRecord: () => {},
  fallbackToAuditedBank: async () => null,
  reportError: () => {},
  clearErrors: async () => {},
  markAllRead: () => {},
  openErrorDetail: () => {},
  closeErrorDetail: () => {},
};

const TaskCenterContext = createContext<TaskCenterContextValue | null>(null);

export function TaskCenterProvider({ children }: { children: ReactNode }) {
  const workspace = getWorkspace();
  const errorStorageKey = workspaceStorageKey("cp-error-history");
  const navigate = useNavigate();

  const [tasks, setTasks] = useState<BackgroundTaskItem[]>([]);
  const [concurrency, setConcurrency] = useState<{ active: number; limit: number }>({
    active: 0,
    limit: 3,
  });
  const [errors, setErrors] = useState<WorkspaceErrorRecord[]>(() =>
    readStoredErrors(errorStorageKey),
  );
  const [loading, setLoading] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerTab, setDrawerTab] = useState<TaskCenterTab>("all");
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [errorModalError, setErrorModalError] = useState<StructuredError | null>(null);
  const [chatTaskBindings, setChatTaskBindings] = useState<Record<string, ChatTaskBinding>>({});
  const [sseReconnectTick, setSseReconnectTick] = useState(0);

  const streamsRef = useRef<Map<string, AbortController>>(new Map());
  const reconnectTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  const refreshRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const recordedTaskErrorsRef = useRef<Set<string>>(new Set());
  const cancelInFlightRef = useRef<Map<string, Promise<BackgroundTaskItem | null>>>(new Map());
  const telemetrySyncRef = useRef(createErrorTelemetrySync(reportClientErrorsSilently));

  const clearReconnectTimers = useCallback(() => {
    for (const timer of reconnectTimersRef.current.values()) {
      clearTimeout(timer);
    }
    reconnectTimersRef.current.clear();
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const sync = telemetrySyncRef.current;
    const handlePageHide = () => sync.flushNow();
    const handleWindowError = (event: ErrorEvent) => {
      const msg = String(event.message || event.error?.message || "").trim();
      if (!msg || /ResizeObserver loop/i.test(msg)) return;
      sync.enqueue({
        code: "FRONTEND_RUNTIME_ERROR",
        message: msg,
        page: typeof window !== "undefined" ? window.location.pathname : undefined,
        source: "window_error",
        detail: event.filename ? `${event.filename}:${event.lineno}:${event.colno}` : undefined,
        stack: typeof event.error?.stack === "string" ? event.error.stack : undefined,
      });
    };
    const handleUnhandledRejection = (event: PromiseRejectionEvent) => {
      const reason = event.reason;
      if (reason && typeof reason === "object" && (reason as { name?: string }).name === "AbortError") {
        return;
      }
      const msg =
        reason instanceof Error
          ? reason.message
          : typeof reason === "string"
            ? reason
            : "";
      if (!msg.trim()) return;
      sync.enqueue({
        code: "FRONTEND_UNHANDLED_REJECTION",
        message: msg,
        page: typeof window !== "undefined" ? window.location.pathname : undefined,
        source: "unhandledrejection",
        stack: reason instanceof Error ? reason.stack : undefined,
      });
    };
    const streams = streamsRef.current;
    if (typeof window !== "undefined") {
      window.addEventListener("pagehide", handlePageHide);
      window.addEventListener("error", handleWindowError);
      window.addEventListener("unhandledrejection", handleUnhandledRejection);
    }
    return () => {
      mountedRef.current = false;
      sync.flushNow();
      if (typeof window !== "undefined") {
        window.removeEventListener("pagehide", handlePageHide);
        window.removeEventListener("error", handleWindowError);
        window.removeEventListener("unhandledrejection", handleUnhandledRejection);
      }
      for (const controller of streams.values()) {
        controller.abort();
      }
      streams.clear();
      clearReconnectTimers();
    };
  }, [clearReconnectTimers]);

  // Reload error history when workspace changes
  useEffect(() => {
    setErrors(readStoredErrors(errorStorageKey));
    setTasks([]);
    setConcurrency({ active: 0, limit: 3 });
    setSelectedTaskId(null);
    setChatTaskBindings({});
    recordedTaskErrorsRef.current.clear();
    cancelInFlightRef.current.clear();
    telemetrySyncRef.current.flushNow();
    telemetrySyncRef.current.reset();
    for (const controller of streamsRef.current.values()) {
      controller.abort();
    }
    streamsRef.current.clear();
    clearReconnectTimers();
  }, [workspace, errorStorageKey, clearReconnectTimers]);

  const reportError = useCallback(
    (error: StructuredError, meta?: ApiErrorMeta & { taskId?: string }) => {
      if (!error || !error.code) return;
      telemetrySyncRef.current.enqueue({
        code: error.code,
        message: error.message,
        status: typeof error.status === "number" ? error.status : undefined,
        path: meta?.path,
        method: meta?.method,
        page: typeof window !== "undefined" ? window.location.pathname : undefined,
        request_id: error.request_id,
        task_id: meta?.taskId,
        source: meta?.taskId ? "task_center" : "message_center",
        detail: error.hint || undefined,
      });
      setErrors((prev) => {
        const now = Date.now();
        const duplicate = prev.find((item) => {
          const sameReq = Boolean(error.request_id && item.error.request_id === error.request_id);
          const recentSame =
            item.error.code === error.code &&
            item.error.message === error.message &&
            now - Date.parse(item.timestamp) < 2500;
          return sameReq || recentSame;
        });
        if (duplicate) return prev;
        const record: WorkspaceErrorRecord = {
          id: `err_${now}_${Math.random().toString(36).slice(2, 8)}`,
          timestamp: new Date(now).toISOString(),
          unread: true,
          path: meta?.path,
          method: meta?.method,
          taskId: meta?.taskId,
          error,
        };
        const next = [record, ...prev].slice(0, MAX_ERROR_RECORDS);
        writeStoredErrors(errorStorageKey, next);
        return next;
      });
    },
    [errorStorageKey],
  );

  // Subscribe to global API structured error bus
  useEffect(() => {
    return subscribeApiErrors((error, meta) => {
      if (!mountedRef.current) return;
      reportError(error, meta);
    });
  }, [reportError]);

  const refresh = useCallback(async () => {
    if (!mountedRef.current) return;
    refreshRef.current?.abort();
    const controller = new AbortController();
    refreshRef.current = controller;
    setLoading(true);
    try {
      const data = await listTasks(40, controller.signal);
      if (controller.signal.aborted) return;
      const incoming = Array.isArray(data?.tasks) ? data.tasks : [];
      setTasks((prev) => {
        const prevMap = new Map(prev.map((item) => [item.id, item]));
        return incoming.map((item) => {
          const cur = prevMap.get(item.id);
          if (
            cur &&
            cur.source === "background_task" &&
            isActiveStatus(item.status) &&
            isActiveStatus(cur.status) &&
            (cur.thinking_log.length > item.thinking_log.length ||
              cur.progress_pct > item.progress_pct ||
              cur.completed_count > item.completed_count)
          ) {
            return cur;
          }
          return item;
        });
      });
      setConcurrency(
        data?.concurrency ?? {
          active: incoming.filter((t) => t.kind === "ai_live_exam" && isActiveStatus(t.status))
            .length,
          limit: 3,
        },
      );
    } catch {
      /* Initial/background poll errors stay non-blocking */
    } finally {
      if (refreshRef.current === controller) {
        refreshRef.current = null;
        if (mountedRef.current) setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => {
      refreshRef.current?.abort();
      refreshRef.current = null;
    };
  }, [workspace, errorStorageKey, refresh]);

  // Refresh task list when chat workflows (e.g., edge_code.deep_scan) emit refresh_context
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const onContextChanged = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        timer = null;
        if (mountedRef.current) {
          void refresh();
        }
      }, 120);
    };
    window.addEventListener("interview-context-changed", onContextChanged);
    return () => {
      window.removeEventListener("interview-context-changed", onContextChanged);
      if (timer) clearTimeout(timer);
    };
  }, [refresh]);

  // Maintain live SSE subscriptions for all active background_task entries (with auto-reconnect on transient drop)
  const activeStreamKey = useMemo(
    () =>
      tasks
        .filter((t) => t.source === "background_task" && isActiveStatus(t.status))
        .map((t) => t.id)
        .sort()
        .join(","),
    [tasks],
  );

  useEffect(() => {
    const activeIds = new Set(activeStreamKey ? activeStreamKey.split(",") : []);

    // Stop streams & pending reconnect timers for tasks that are no longer active
    for (const [taskId, controller] of streamsRef.current.entries()) {
      if (!activeIds.has(taskId)) {
        controller.abort();
        streamsRef.current.delete(taskId);
      }
    }
    for (const [taskId, timer] of reconnectTimersRef.current.entries()) {
      if (!activeIds.has(taskId)) {
        clearTimeout(timer);
        reconnectTimersRef.current.delete(taskId);
      }
    }

    // Start streams for active tasks that don't have a live stream yet
    for (const taskId of activeIds) {
      if (streamsRef.current.has(taskId)) continue;
      const controller = new AbortController();
      streamsRef.current.set(taskId, controller);

      void (async () => {
        let reachedTerminal = false;
        try {
          await readTaskStream(taskId, controller.signal, (snapshot) => {
            if (!mountedRef.current) return;
            setTasks((prev) => upsertTask(prev, snapshot));
            if (
              snapshot.status === "failed" &&
              snapshot.error_detail &&
              !recordedTaskErrorsRef.current.has(snapshot.id)
            ) {
              recordedTaskErrorsRef.current.add(snapshot.id);
              reportError(snapshot.error_detail, {
                path: `/tasks/${snapshot.id}`,
                method: "GET",
                taskId: snapshot.id,
              });
            }
            if (!isActiveStatus(snapshot.status)) {
              reachedTerminal = true;
              if (snapshot.kind === "ai_live_exam") {
                setConcurrency((prev) => ({
                  ...prev,
                  active: Math.max(0, prev.active - 1),
                }));
                if (snapshot.status === "completed") {
                  invalidateExamState();
                }
              }
              void refresh();
            }
          });
        } catch {
          /* Transient drop handled below via reconnect + DB reconciliation */
        } finally {
          if (streamsRef.current.get(taskId) === controller) {
            streamsRef.current.delete(taskId);
          }
          // If SSE disconnected unexpectedly before reaching a terminal status, reconcile & reconnect cleanly
          if (!controller.signal.aborted && !reachedTerminal && mountedRef.current) {
            const existingTimer = reconnectTimersRef.current.get(taskId);
            if (existingTimer) clearTimeout(existingTimer);
            const timer = setTimeout(() => {
              reconnectTimersRef.current.delete(taskId);
              if (!mountedRef.current) return;
              void refresh();
              setSseReconnectTick((n) => n + 1);
            }, 2000);
            reconnectTimersRef.current.set(taskId, timer);
          }
        }
      })();
    }
  }, [activeStreamKey, sseReconnectTick, refresh, reportError]);

  // Periodic fallback reconcile poll while any background or aggregated task is active
  const hasAnyActive = useMemo(
    () => tasks.some((t) => isActiveStatus(t.status)),
    [tasks],
  );
  useEffect(() => {
    if (!hasAnyActive) return;
    const timer = setInterval(() => {
      void refresh();
    }, 6000);
    return () => clearInterval(timer);
  }, [hasAnyActive, refresh]);

  const markAllRead = useCallback(() => {
    setErrors((prev) => {
      if (!prev.some((item) => item.unread)) return prev;
      const next = prev.map((item) => (item.unread ? { ...item, unread: false } : item));
      writeStoredErrors(errorStorageKey, next);
      return next;
    });
  }, [errorStorageKey]);

  const openDrawer = useCallback(
    (tab?: TaskCenterTab, taskId?: string | null) => {
      if (tab) setDrawerTab(tab);
      if (taskId !== undefined) setSelectedTaskId(taskId);
      setDrawerOpen(true);
      markAllRead();
      void refresh();
    },
    [markAllRead, refresh],
  );

  const closeDrawer = useCallback(() => {
    setDrawerOpen(false);
    setSelectedTaskId(null);
  }, []);

  const trackTask = useCallback(
    (task: Partial<BackgroundTaskItem> & { id: string; kind: string }) => {
      if (!mountedRef.current || !task?.id) return;
      const normalized = normalizeTrackedTask(task);
      setTasks((prev) => upsertTask(prev, normalized));
      if (normalized.kind === "ai_live_exam" && isActiveStatus(normalized.status)) {
        setConcurrency((prev) => ({
          ...prev,
          active: Math.min(prev.limit, prev.active + 1),
        }));
      }
    },
    [],
  );

  const launchLiveExamTask = useCallback(
    async (payload: CreateLiveExamTaskPayload): Promise<BackgroundTaskItem> => {
      const created = await startLiveExamTask(payload);
      if (mountedRef.current) {
        refreshRef.current?.abort(); refreshRef.current = null; setLoading(false);
        setTasks((prev) => upsertTask(prev, created));
        setConcurrency((prev) => ({ ...prev, active: Math.min(prev.limit, prev.active + 1) }));
      }
      return created;
    },
    [],
  );

  const removeTaskLocally = useCallback((taskId: string, clearErrorsForTask: boolean) => {
    setTasks((prev) => prev.filter((item) => item.id !== taskId));
    setChatTaskBindings((prev) => { if (!(taskId in prev)) return prev; const next = { ...prev }; delete next[taskId]; return next; });
    recordedTaskErrorsRef.current.delete(taskId);
    if (clearErrorsForTask) {
      setErrors((prev) => {
        const next = prev.filter((item) => item.taskId !== taskId);
        if (next.length !== prev.length) writeStoredErrors(errorStorageKey, next);
        return next;
      });
    }
    setSelectedTaskId((current) => (current === taskId ? null : current));
  }, [errorStorageKey]);

  const cancelTaskById = useCallback((taskId: string): Promise<BackgroundTaskItem | null> => {
    const existing = cancelInFlightRef.current.get(taskId);
    if (existing) return existing;
    const slot: { p: Promise<BackgroundTaskItem | null> | null } = { p: null };
    slot.p = (async () => {
      try {
        const updated = await cancelTask(taskId);
        if (mountedRef.current && cancelInFlightRef.current.get(taskId) === slot.p) {
          setTasks((prev) => upsertTask(prev, updated));
          void refresh();
        }
        return updated;
      } catch (err) {
        if (mountedRef.current && cancelInFlightRef.current.get(taskId) === slot.p && err instanceof ApiError && err.status === 404) {
          removeTaskLocally(taskId, false);
          void refresh();
        }
        return null;
      } finally {
        if (cancelInFlightRef.current.get(taskId) === slot.p) cancelInFlightRef.current.delete(taskId);
      }
    })();
    cancelInFlightRef.current.set(taskId, slot.p);
    return slot.p;
  }, [refresh, removeTaskLocally]);

  const retryTaskById = useCallback(
    async (taskId: string): Promise<BackgroundTaskItem | null> => {
      try {
        const spawned = await retryTask(taskId);
        if (mountedRef.current) {
          const oldIds = new Set<string>([taskId]);
          if (spawned.replaced_task_id) oldIds.add(spawned.replaced_task_id);
          setTasks((prev) =>
            upsertTask(
              prev.filter((item) => !oldIds.has(item.id)),
              spawned,
            ),
          );
          setChatTaskBindings((prev) => {
            const origin = prev[taskId];
            if (!origin) return prev;
            const next = { ...prev };
            for (const oid of oldIds) {
              delete next[oid];
            }
            next[spawned.id] = {
              sessionKey: origin.sessionKey,
              compact: false,
              handoffNotice: false,
            };
            return next;
          });
          for (const oid of oldIds) {
            recordedTaskErrorsRef.current.delete(oid);
          }
          setErrors((prev) => {
            const next = prev.filter((item) => !item.taskId || !oldIds.has(item.taskId));
            if (next.length !== prev.length) {
              writeStoredErrors(errorStorageKey, next);
            }
            return next;
          });
          setSelectedTaskId((current) => (current && oldIds.has(current) ? spawned.id : current));
          void refresh();
        }
        return spawned;
      } catch {
        return null;
      }
    },
    [errorStorageKey, refresh],
  );

  const dismissTaskById = useCallback(async (taskId: string): Promise<boolean> => {
    try { await deleteTask(taskId); } catch { return false; }
    if (!mountedRef.current) return true;
    removeTaskLocally(taskId, true);
    void refresh();
    return true;
  }, [refresh, removeTaskLocally]);

  const dismissErrorRecord = useCallback(
    (errorId: string) => {
      let linkedTaskId: string | undefined;
      setErrors((prev) => {
        const target = prev.find((item) => item.id === errorId);
        linkedTaskId = target?.taskId;
        const next = prev.filter((item) => item.id !== errorId);
        writeStoredErrors(errorStorageKey, next);
        return next;
      });
      if (linkedTaskId) {
        const tid = linkedTaskId;
        recordedTaskErrorsRef.current.delete(tid);
        setTasks((prev) =>
          prev.filter((t) => !(t.id === tid && (t.status === "failed" || t.status === "cancelled"))),
        );
        void deleteTask(tid).catch(() => undefined);
      }
    },
    [errorStorageKey],
  );

  const fallbackToAuditedBank = useCallback(
    async (task: BackgroundTaskItem): Promise<number | null> => {
      const cfg = (task.config || {}) as Record<string, unknown>;
      const ia = ((cfg.interview_agent as Record<string, unknown>) || {}) as Record<
        string,
        unknown
      >;
      const targetCount = Math.max(
        1,
        Math.min(10, Number(cfg.question_count || task.target_count || 4)),
      );
      const durationMinutes = Number(cfg.duration_minutes || ia.duration_minutes || 20);
      const mode = ia.mode === "practice" ? "practice" : "test";
      const topic = typeof ia.topic === "string" ? ia.topic : "";
      const difficulty = typeof ia.difficulty === "number" ? ia.difficulty : null;
      const originSessionId =
        typeof ia.origin_session_id === "number"
          ? ia.origin_session_id
          : task.origin_session_id ?? null;
      const sourceNoteId = typeof ia.source_note_id === "number" ? ia.source_note_id : null;
      const examPhase = ia.exam_phase === "pre" || ia.exam_phase === "post" ? ia.exam_phase : null;
      const skillKey = typeof ia.skill_key === "string" && ia.skill_key.trim() ? ia.skill_key.trim() : null;

      try {
        const attempt = await api.post<{ id: number; status: string }>("/exams", {
          kind: "bank_exam",
          idempotency_key: createRequestId(),
          question_count: targetCount,
          duration_minutes: durationMinutes,
          interview_agent: {
            mode,
            source: "bank",
            question_types: ["single_choice", "open"],
            duration_minutes: durationMinutes,
            difficulty,
            origin_session_id: originSessionId,
            source_note_id: sourceNoteId,
            exam_phase: sourceNoteId ? examPhase : null,
            skill_key: skillKey,
            topic,
          },
        });
        invalidateExamState();
        closeDrawer();
        navigate(examHref(attempt.id, !attemptRouteStatuses.has(attempt.status)));
        return attempt.id;
      } catch (err) {
        reportError(normalizeError(err));
        return null;
      }
    },
    [closeDrawer, navigate, reportError],
  );

  const bindTaskToChat = useCallback((taskId: string, sessionId?: number) => {
    const sessionKey = sessionId != null ? String(sessionId) : "new";
    setChatTaskBindings((prev) => ({
      ...prev,
      [taskId]: {
        sessionKey,
        compact: false,
        handoffNotice: false,
      },
    }));
  }, []);

  const setTaskCompactInChat = useCallback(
    (
      taskId: string,
      compact: boolean,
      options?: { sessionId?: number; handoffNotice?: boolean },
    ) => {
      setChatTaskBindings((prev) => {
        const existing = prev[taskId];
        const fallbackKey = options?.sessionId != null ? String(options.sessionId) : "new";
        return {
          ...prev,
          [taskId]: {
            sessionKey: existing?.sessionKey ?? fallbackKey,
            compact,
            handoffNotice:
              options?.handoffNotice !== undefined
                ? options.handoffNotice
                : (existing?.handoffNotice ?? false),
          },
        };
      });
    },
    [],
  );

  const rebindUnscopedTasks = useCallback((newSessionId: number) => {
    const targetKey = String(newSessionId);
    setChatTaskBindings((prev) => {
      let changed = false;
      const next: Record<string, ChatTaskBinding> = {};
      for (const [tid, binding] of Object.entries(prev)) {
        if (binding.sessionKey === "new") {
          next[tid] = { ...binding, sessionKey: targetKey };
          changed = true;
        } else {
          next[tid] = binding;
        }
      }
      return changed ? next : prev;
    });
  }, []);

  const clearErrors = useCallback(async () => {
    let clientPayload: unknown[] = [];
    setErrors((prev) => {
      clientPayload = prev.map((rec) => ({
        id: rec.id,
        taskId: rec.taskId,
        path: rec.path,
        method: rec.method,
        timestamp: rec.timestamp,
        error: rec.error,
      }));
      return [];
    });
    writeStoredErrors(errorStorageKey, []);
    recordedTaskErrorsRef.current.clear();
    setTasks((prev) => prev.filter((t) => t.status !== "failed"));
    try {
      await clearTaskErrors(clientPayload);
    } catch {
      /* Local clear already applied; backend reconciliation runs on next refresh */
    }
    if (mountedRef.current) {
      await refresh();
    }
  }, [errorStorageKey, refresh]);

  const activeCount = useMemo(
    () => tasks.filter((t) => isActiveStatus(t.status)).length,
    [tasks],
  );
  const unreadErrorCount = useMemo(
    () => errors.filter((item) => item.unread).length,
    [errors],
  );
  const selectedTask = useMemo(
    () => (selectedTaskId ? tasks.find((t) => t.id === selectedTaskId) ?? null : null),
    [tasks, selectedTaskId],
  );

  const value = useMemo<TaskCenterContextValue>(
    () => ({
      tasks,
      concurrency,
      errors,
      activeCount,
      unreadErrorCount,
      loading,
      drawerOpen,
      drawerTab,
      selectedTaskId,
      selectedTask,
      errorModalError,
      chatTaskBindings,
      bindTaskToChat,
      setTaskCompactInChat,
      rebindUnscopedTasks,
      openDrawer,
      closeDrawer,
      setDrawerTab,
      selectTask: setSelectedTaskId,
      refresh,
      trackTask,
      launchLiveExamTask,
      cancelTaskById,
      retryTaskById,
      dismissTaskById,
      dismissErrorRecord,
      fallbackToAuditedBank,
      reportError,
      clearErrors,
      markAllRead,
      openErrorDetail: setErrorModalError,
      closeErrorDetail: () => setErrorModalError(null),
    }),
    [
      tasks,
      concurrency,
      errors,
      activeCount,
      unreadErrorCount,
      loading,
      drawerOpen,
      drawerTab,
      selectedTaskId,
      selectedTask,
      errorModalError,
      chatTaskBindings,
      bindTaskToChat,
      setTaskCompactInChat,
      rebindUnscopedTasks,
      openDrawer,
      closeDrawer,
      refresh,
      trackTask,
      launchLiveExamTask,
      cancelTaskById,
      retryTaskById,
      dismissTaskById,
      dismissErrorRecord,
      fallbackToAuditedBank,
      reportError,
      clearErrors,
      markAllRead,
    ],
  );

  return <TaskCenterContext.Provider value={value}>{children}</TaskCenterContext.Provider>;
}

export function useTaskCenter(): TaskCenterContextValue {
  const ctx = useContext(TaskCenterContext);
  return ctx ?? FALLBACK_CONTEXT;
}
