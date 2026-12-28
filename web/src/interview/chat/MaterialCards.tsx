import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, workspaceStorageKey } from "../../api/client";
import {
  invalidateLibraryResource,
  useAppQuery,
  useOptionalQueryClient,
} from "../../query/client";
import { queryKeys } from "../../query/keys";
import { errorText, positiveId } from "./model";
import { sessionPath } from "./useConversation";
import { Card } from "./ui";
import type { ActiveSessionNoteState, SessionNoteUiStatus } from "../layout/ActiveSessionBarContext";

interface JdResult {
  id: number;
  title: string;
  applied?: { version?: string | null };
}

export function JdCard({ initial, onSaved }: { initial?: string; onSaved: () => void }) {
  const [title, setTitle] = useState("");
  const [text, setText] = useState(initial ?? "");
  const [result, setResult] = useState<JdResult>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  return (
    <div className="ia-chat-output">
      <p>
        把 JD 中的职责和要求保存到个人资料库，后续就有具体岗位要求可供核对。启用新标准会更新岗位对标。
      </p>
      <Card title="导入目标岗位">
        <form
          className="ia-chat-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (busy || result || text.trim().length < 30) return;
            const apply = new FormData(event.currentTarget).get("apply") === "on";
            setBusy(true);
            setError("");
            void api
              .post<JdResult>("/benchmark/jd", {
                text: text.trim(),
                title: title.trim() || undefined,
                apply,
              })
              .then((value) => {
                setResult(value);
                onSaved();
                window.dispatchEvent(new Event("interview-context-changed"));
              })
              .catch((err) => setError(errorText(err)))
              .finally(() => setBusy(false));
          }}
        >
          <label>
            岗位名称
            <input
              value={title}
              maxLength={160}
              onChange={(event) => setTitle(event.target.value)}
              disabled={busy || !!result}
              placeholder="例如 AI Agent 工程师"
            />
          </label>
          <label>
            粘贴 JD
            <textarea
              value={text}
              maxLength={20000}
              onChange={(event) => setText(event.target.value)}
              rows={4}
              disabled={busy || !!result}
              placeholder="至少 30 字，包含岗位职责与要求"
            />
          </label>
          <label className="ia-chat-check">
            <input name="apply" type="checkbox" defaultChecked disabled={busy || !!result} />
            启用此 JD 生成的岗位对标标准
          </label>
          <button
            className="ia-chat-primary"
            disabled={busy || !!result || text.trim().length < 30}
          >
            {busy ? "正在保存…" : "保存 JD"}
          </button>
        </form>
        {result && (
          <p role="status">
            已保存「{result.title}」
            {result.applied?.version
              ? "，当前对标版本为 " +
                result.applied.version +
                "。可以对照现有的独立作答证据查看差距。"
              : "。可在分析中引用这份岗位资料。"}
          </p>
        )}
        {error && <p role="alert">{error}</p>}
      </Card>
    </div>
  );
}

interface ImportResult {
  id: number;
  status: string;
  items?: { id: number; status: string; title: string }[];
  meta?: { progress?: { note?: string; step?: number; total?: number }; error?: string };
}

export function MaterialCard({ initial, sessionId }: { initial?: string; sessionId?: number }) {
  const key = workspaceStorageKey("ia-chat-import:" + (sessionId ?? "new"));
  const [existing, setExisting] = useState(() => {
    try {
      return positiveId(localStorage.getItem(key));
    } catch {
      return undefined;
    }
  });
  const [result, setResult] = useState<ImportResult>();
  const [text, setText] = useState(initial ?? "");
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = !result || ["UPLOADED", "PARSING"].includes(result.status);
  useEffect(() => {
    if (!existing || !pending) return;
    let active = true;
    async function load() {
      try {
        const data = await api.get<ImportResult>("/bank/imports/" + existing);
        if (active) {
          setResult(data);
          setError("");
        }
      } catch (err) {
        if (active) setError(errorText(err));
      }
    }
    void load();
    const timer = setInterval(() => void load(), 2200);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [existing, pending]);

  function prepare(nextFiles: File[]) {
    if (nextFiles.length > 12 || nextFiles.some((file) => file.size > 12 * 1024 * 1024)) {
      setFiles([]);
      setError("一次可上传最多 12 个文件，每个不超过 12 MB。");
      return;
    }
    setFiles(nextFiles);
    setError("");
  }

  return (
    <div className="ia-chat-output">
      <p>可以粘贴面经或上传文档。系统会提取题目草稿，审核后才进入题库。</p>
      <Card title="导入面经与材料" icon="paperclip">
        <form
          className="ia-chat-form"
          onSubmit={(event) => {
            event.preventDefault();
            if ((!text.trim() && !files.length) || busy || (existing && pending)) return;
            const formElement = event.currentTarget;
            const form = new FormData();
            form.set("pasted_text", text.trim());
            for (const file of files) form.append("files", file);
            setBusy(true);
            setError("");
            void api
              .upload<ImportResult>("/bank/imports/upload", form)
              .then((data) => {
                setResult(data);
                setExisting(data.id);
                try {
                  localStorage.setItem(key, String(data.id));
                } catch {
                  /* the current import is still visible */
                }
                setFiles([]);
                setText("");
                formElement.reset();
              })
              .catch((err) => setError(errorText(err)))
              .finally(() => setBusy(false));
          }}
        >
          <label>
            选择文件
            <input
              type="file"
              multiple
              accept=".pdf,.docx,.md,.txt,.jpg,.jpeg,.png"
              disabled={busy || !!(existing && pending)}
              onChange={(event) => prepare(Array.from(event.target.files ?? []))}
            />
          </label>
          {files.length > 0 && <small>{files.map((file) => file.name).join("、")}</small>}
          <label>
            粘贴面经
            <textarea
              value={text}
              rows={3}
              maxLength={60000}
              onChange={(event) => setText(event.target.value)}
              disabled={busy || !!(existing && pending)}
            />
          </label>
          <button
            className="ia-chat-primary"
            disabled={busy || !!(existing && pending) || (!text.trim() && !files.length)}
          >
            {busy ? "正在上传…" : "开始导入"}
          </button>
        </form>
        {existing && pending && (
          <p role="status">{result?.meta?.progress?.note ?? "正在读取导入状态…"}</p>
        )}
        {existing && error && (
          <button
            onClick={() => {
              setExisting(undefined);
              setResult(undefined);
              try {
                localStorage.removeItem(key);
              } catch {
                /* the current form remains usable */
              }
            }}
          >
            清除当前关联
          </button>
        )}
        {error && <p role="alert">{error}</p>}
        {result?.status === "FAILED" && (
          <p role="alert">
            {result.meta?.progress?.note ||
              result.meta?.error ||
              "导入失败，请检查材料格式后重试。"}
          </p>
        )}
        {result && ["REVIEW", "APPROVED"].includes(result.status) && (
          <>
            <p>
              {result.status === "APPROVED"
                ? "这批材料已完成审核。"
                : "已提取 " +
                  (result.items?.length ?? 0) +
                  " 项草稿，打开资料库可以核对出处并决定是否入库。"}
            </p>
            {Boolean(result.items?.length) && (
              <ul>
                {result.items?.slice(0, 4).map((item) => (
                  <li key={item.id}>{item.title}</li>
                ))}
              </ul>
            )}
            <Link to={"/library/notes?batch=" + result.id}>在资料库查看导入结果 →</Link>
          </>
        )}
      </Card>
    </div>
  );
}

export interface NoteJob {
  id: number;
  request_id: string;
  status: string;
  stage?: string | null;
  base_version_id?: number | null;
  note_id?: number;
  version_id?: number | null;
  message_ids?: number[];
  conflict?: boolean;
  error?: string;
}

function invalidateStudyNotesCache(
  queryClient: ReturnType<typeof useOptionalQueryClient>,
): void {
  if (!queryClient) return;
  invalidateLibraryResource(queryClient, "/study/notes");
  void queryClient.invalidateQueries({
    predicate: (query) =>
      Array.isArray(query.queryKey) &&
      query.queryKey[0] === "resource" &&
      typeof query.queryKey[1] === "string" &&
      query.queryKey[1].startsWith("/study/notes"),
  });
}

export interface SessionNoteSummary {
  has_note: boolean;
  note_id?: number | null;
  note_title?: string | null;
  version_id?: number | null;
  updated_at?: string | null;
  active_message_count: number;
  covered_message_count: number;
  new_message_count: number;
  new_turn_count: number;
  can_organize: boolean;
}

interface SessionNoteJobsResponse {
  items: NoteJob[];
  session_summary?: SessionNoteSummary;
}

function stageDisplayLabel(stage: string | null | undefined, english: boolean): string {
  switch (stage) {
    case "preparing":
      return english ? "Preparing…" : "整理分支…";
    case "synthesizing":
      return english ? "Synthesizing…" : "提炼结构…";
    case "mapping":
      return english ? "Mapping segments…" : "分段提炼…";
    case "reducing":
      return english ? "Synthesizing…" : "全局融合…";
    case "merging":
      return english ? "Merging updates…" : "增量合并…";
    case "verifying":
      return english ? "Verifying…" : "核验溯源…";
    default:
      return english ? "Organizing…" : "整理中…";
  }
}

export function resolveActiveNoteJob(
  liveJobState: { job: NoteJob; at: number } | null,
  latestFromServer: NoteJob | null,
  serverUpdatedAt: number,
): NoteJob | null {
  if (!liveJobState) return latestFromServer;
  if (!latestFromServer) return liveJobState.job;
  if (latestFromServer.id > liveJobState.job.id) return latestFromServer;
  if (latestFromServer.id === liveJobState.job.id) {
    return serverUpdatedAt > liveJobState.at ? latestFromServer : liveJobState.job;
  }
  return liveJobState.job;
}

export function useSessionNoteController({
  sessionId,
  completedAssistantCount,
  generating,
  disabled,
  english,
  onNavigate,
}: {
  sessionId?: number;
  completedAssistantCount: number;
  generating: boolean;
  disabled: boolean;
  english: boolean;
  onNavigate: (to: string) => void;
}): ActiveSessionNoteState | null {
  const queryClient = useOptionalQueryClient();
  const queryKey = useMemo(
    () => [...queryKeys.chatSession(sessionId ?? 0), "note-jobs"],
    [sessionId],
  );
  const { data, dataUpdatedAt, refetch } = useAppQuery<SessionNoteJobsResponse>({
    queryKey,
    enabled: !!sessionId,
    queryFn: ({ signal }) =>
      api.get<SessionNoteJobsResponse>(sessionPath(sessionId!) + "/note-jobs", signal),
    staleTime: 0,
  });

  const [liveJobState, setLiveJobState] = useState<{ job: NoteJob; at: number } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [localError, setLocalError] = useState("");
  const onNavigateRef = useRef(onNavigate);
  onNavigateRef.current = onNavigate;
  const prevSessionIdRef = useRef(sessionId);
  const prevTurnCountRef = useRef(completedAssistantCount);
  const prevGeneratingRef = useRef(generating);

  // Reset per-session ephemeral state on session switch; refresh watermark summary when a reply finishes
  useEffect(() => {
    if (prevSessionIdRef.current !== sessionId) {
      prevSessionIdRef.current = sessionId;
      setLiveJobState(null);
      setSubmitting(false);
      setLocalError("");
      prevTurnCountRef.current = completedAssistantCount;
      prevGeneratingRef.current = generating;
      return;
    }
    if (!sessionId) return;
    const turnedComplete =
      completedAssistantCount !== prevTurnCountRef.current ||
      (prevGeneratingRef.current && !generating);
    prevTurnCountRef.current = completedAssistantCount;
    prevGeneratingRef.current = generating;
    if (turnedComplete) {
      void refetch();
    }
  }, [completedAssistantCount, generating, refetch, sessionId]);

  const latestFromServer = data?.items?.[0] ?? null;
  const activeJob = useMemo(
    () => resolveActiveNoteJob(liveJobState, latestFromServer, dataUpdatedAt),
    [dataUpdatedAt, latestFromServer, liveJobState],
  );

  const isPending = Boolean(
    activeJob && ["RUNNING", "QUEUED", "PENDING"].includes(activeJob.status),
  );
  const pendingJobId = isPending ? activeJob?.id : undefined;

  useEffect(() => {
    if (!pendingJobId) return;
    let active = true;
    const timer = setInterval(() => {
      void api
        .get<NoteJob>("/study/note-jobs/" + pendingJobId)
        .then((next) => {
          if (!active) return;
          setLiveJobState({ job: next, at: Date.now() });
          setLocalError("");
          if (!["RUNNING", "QUEUED", "PENDING"].includes(next.status)) {
            void refetch();
            if (next.status === "SUCCEEDED") {
              invalidateStudyNotesCache(queryClient);
            }
          }
        })
        .catch((err) => {
          if (!active) return;
          setLocalError(errorText(err));
          const status =
            err && typeof err === "object" && "status" in err
              ? Number((err as { status?: unknown }).status)
              : 0;
          if (status === 401 || status === 403 || status === 404) {
            active = false;
            clearInterval(timer);
          }
        });
    }, 1500);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [pendingJobId, queryClient, refetch]);

  const summary = data?.session_summary;
  const hasNote = Boolean(summary?.has_note || (activeJob?.status === "SUCCEEDED" && activeJob.note_id));
  const noteId = summary?.note_id ?? (activeJob?.status === "SUCCEEDED" ? activeJob.note_id ?? null : null);
  const noteTitle = summary?.note_title ?? null;
  const newTurnCount = summary?.new_turn_count ?? (hasNote ? 0 : completedAssistantCount);
  const canOrganize = Boolean(
    sessionId && !disabled && !generating && (summary ? summary.can_organize : completedAssistantCount > 0),
  );
  const viewNoteUrl = noteId ? `/library/materials?note=${noteId}` : "/library/materials";

  const triggerOrganize = useCallback(
    async (opts?: { forceFull?: boolean }) => {
      if (!sessionId || submitting || isPending || disabled || generating) return;
      const forceFull = Boolean(opts?.forceFull);
      setSubmitting(true);
      setLocalError("");
      try {
        const latestFailed = !forceFull && activeJob?.status === "FAILED" ? activeJob : null;
        const canRetrySameSnapshot =
          Boolean(latestFailed) &&
          (latestFailed!.base_version_id ?? null) === (summary?.version_id ?? null) &&
          (!Array.isArray(latestFailed!.message_ids) ||
            !summary ||
            latestFailed!.message_ids.length === summary.active_message_count);
        let nextJob: NoteJob;
        if (latestFailed && canRetrySameSnapshot) {
          nextJob = await api.post<NoteJob>(`/study/note-jobs/${latestFailed.id}/retry`);
        } else {
          const verTag = summary?.version_id ?? 0;
          const msgTag = summary?.active_message_count ?? completedAssistantCount;
          const requestId = forceFull
            ? `session-note-${sessionId}-full-${Date.now()}`
            : latestFailed
              ? `session-note-${sessionId}-v${verTag}-m${msgTag}-retry-${Date.now()}`
              : `session-note-${sessionId}-v${verTag}-m${msgTag}`;
          nextJob = await api.post<NoteJob>(sessionPath(sessionId) + "/note-jobs", {
            request_id: requestId,
            ...(forceFull ? { force_full: true } : {}),
          });
        }
        setLiveJobState({ job: nextJob, at: Date.now() });
        if (nextJob.status === "SUCCEEDED") {
          void refetch();
          invalidateStudyNotesCache(queryClient);
        }
      } catch (err) {
        setLocalError(errorText(err));
      } finally {
        setSubmitting(false);
      }
    },
    [
      activeJob,
      completedAssistantCount,
      disabled,
      generating,
      isPending,
      queryClient,
      refetch,
      sessionId,
      submitting,
      summary,
    ],
  );

  const status: SessionNoteUiStatus = useMemo(() => {
    if (submitting || isPending) return "running";
    if (activeJob?.status === "FAILED") return "failed";
    if (hasNote) return newTurnCount > 0 ? "needs_update" : "synced";
    return "idle";
  }, [activeJob?.status, hasNote, isPending, newTurnCount, submitting]);

  const errorMessage = localError || (activeJob?.status === "FAILED" ? activeJob.error || "" : "");

  const label = useMemo(() => {
    if (status === "running") return stageDisplayLabel(activeJob?.stage, english);
    if (status === "failed") return english ? "Retry Notes" : "重试整理";
    if (status === "needs_update") {
      return english ? `Update Notes +${newTurnCount}` : `更新笔记 +${newTurnCount}`;
    }
    if (status === "synced") return english ? "View Notes" : "查看笔记";
    return english ? "Compile Notes" : "整理笔记";
  }, [activeJob?.stage, english, newTurnCount, status]);

  const mobileLabel = useMemo(() => {
    if (status === "running") return english ? "Saving…" : "整理中";
    if (status === "failed") return english ? "Retry" : "重试笔记";
    if (status === "needs_update") return english ? `Notes +${newTurnCount}` : `笔记 +${newTurnCount}`;
    if (status === "synced") return english ? "Notes" : "看笔记";
    return english ? "Notes" : "笔记";
  }, [english, newTurnCount, status]);

  const onPrimaryAction = useCallback(() => {
    if (status === "synced") {
      onNavigateRef.current(viewNoteUrl);
      return;
    }
    void triggerOrganize();
  }, [status, triggerOrganize, viewNoteUrl]);

  const onForceFull = useCallback(() => {
    void triggerOrganize({ forceFull: true });
  }, [triggerOrganize]);

  return useMemo(() => {
    if (!sessionId) return null;
    return {
      status,
      label,
      mobileLabel,
      newTurnCount,
      canOrganize,
      busy: submitting || isPending,
      noteId,
      noteTitle,
      viewNoteUrl,
      error: errorMessage,
      conflict: Boolean(activeJob?.conflict),
      onPrimaryAction,
      onForceFull,
    };
  }, [
    activeJob?.conflict,
    canOrganize,
    errorMessage,
    isPending,
    label,
    mobileLabel,
    newTurnCount,
    noteId,
    noteTitle,
    onForceFull,
    onPrimaryAction,
    sessionId,
    status,
    submitting,
    viewNoteUrl,
  ]);
}
