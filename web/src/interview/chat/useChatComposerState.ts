import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from "react";
import { api, normalizeError, workspaceStorageKey } from "../../api/client";
import type { ErrorLike } from "../kit/ErrorNotice";
import { readLocalFolderSelection, requireLocalFolderRuntime } from "./authorizedFolder";
import {
  areSkillsIncompatible,
  getDefaultSkillParams,
  toggleCompatibleSkills,
  type BuiltinSkillSpec,
} from "./builtinSkills";
import { readPressure, remember, restore } from "./chatWorkspaceHelpers";
import type {
  AuthorizedFolderMeta,
  AuthorizedFolderPayload,
  ContextAttachment,
  InterviewerPressure,
  Message,
  Session,
  ThinkingMode,
} from "./model";
import { sessionPath } from "./useConversation";

interface UseChatComposerStateOptions {
  sessionId?: number;
  session: Session | undefined;
  messages: Message[];
  activeDraftKey: string;
  activeDraftKeyRef: MutableRefObject<string>;
  activeRef: MutableRefObject<boolean>;
  composerTextareaRef: MutableRefObject<HTMLTextAreaElement | null>;
  english: boolean;
  setError: Dispatch<SetStateAction<ErrorLike>>;
  put: (value: string) => void;
}

export function useChatComposerState({
  sessionId,
  session,
  messages,
  activeDraftKey,
  activeDraftKeyRef,
  activeRef,
  composerTextareaRef,
  english,
  setError,
  put,
}: UseChatComposerStateOptions) {
  const pressureStorageKey = workspaceStorageKey("cp-interviewer-pressure");
  const interruptStorageKey = workspaceStorageKey("cp-interviewer-interrupt");
  const thinkingStorageKey = workspaceStorageKey("cp-study-thinking-mode");

  const [thinkingMode, setThinkingModeState] = useState<ThinkingMode>(() => {
    try {
      const saved =
        typeof localStorage !== "undefined" ? localStorage.getItem(thinkingStorageKey) : null;
      return saved === "disabled" ? "disabled" : "enabled";
    } catch {
      return "enabled";
    }
  });

  useEffect(() => {
    const raw = session?.context?.llm_runtime?.thinking_mode;
    if (raw === "enabled" || raw === "disabled") {
      setThinkingModeState(raw);
      return;
    }
    try {
      const saved =
        typeof localStorage !== "undefined" ? localStorage.getItem(thinkingStorageKey) : null;
      setThinkingModeState(saved === "disabled" ? "disabled" : "enabled");
    } catch {
      setThinkingModeState("enabled");
    }
  }, [session?.id, session?.context?.llm_runtime?.thinking_mode, thinkingStorageKey]);

  function handleChangeThinkingMode(next: ThinkingMode) {
    setThinkingModeState(next);
    try {
      if (typeof localStorage !== "undefined") {
        localStorage.setItem(thinkingStorageKey, next);
      }
    } catch {
      /* ignore private storage errors */
    }
  }

  const [pressure, setPressure] = useState<InterviewerPressure>(() =>
    readPressure(pressureStorageKey),
  );
  const [interruptEnabled, setInterruptEnabled] = useState(
    () => restore(interruptStorageKey) === "1",
  );

  const updatePressure = useCallback(
    (next: InterviewerPressure) => {
      setPressure(next);
      remember(pressureStorageKey, next);
    },
    [pressureStorageKey],
  );

  const updateInterruptEnabled = useCallback(
    (next: boolean) => {
      setInterruptEnabled(next);
      remember(interruptStorageKey, next ? "1" : "");
    },
    [interruptStorageKey],
  );

  const [activeSkills, setActiveSkills] = useState<BuiltinSkillSpec[]>([]);
  const [skillParamsById, setSkillParamsById] = useState<Record<string, Record<string, string>>>(
    {},
  );
  const activeSkill = activeSkills[0] ?? null;

  const [authorizedFolder, setAuthorizedFolder] = useState<AuthorizedFolderMeta | null>(null);
  const [pendingFolderPayload, setPendingFolderPayload] =
    useState<AuthorizedFolderPayload | null>(null);
  const [folderAuthorizing, setFolderAuthorizing] = useState(false);
  const folderRequest = useRef(0);

  const [contextAttachments, setContextAttachments] = useState<ContextAttachment[]>([]);
  const [unpinnedHistory, setUnpinnedHistory] = useState<ContextAttachment[]>([]);
  const appliedPressureMsgsRef = useRef<Set<number>>(new Set());
  const hydratedPinnedSessionRef = useRef<number | undefined>(undefined);

  // Hydrate pinned context attachments from session context
  useEffect(() => {
    if (!session?.id || hydratedPinnedSessionRef.current === session.id) return;
    hydratedPinnedSessionRef.current = session.id;
    const pinned = session.context?.pinned_contexts ?? [];
    if (pinned.length > 0) {
      setContextAttachments(
        pinned.map((item, idx) => ({
          ...item,
          id:
            item.kind === "project" && item.ref_id != null
              ? `project-${item.ref_id}`
              : item.kind === "exam_question" && item.ref_id != null
                ? `exam-q:${item.ref_id}`
                : item.kind === "exam" && item.ref_id != null
                  ? `exam:${item.ref_id}`
                  : item.id || `${item.kind}:${item.ref_id ?? item.label ?? idx}`,
          pinned: true,
        })),
      );
    }
  }, [session?.id, session?.context?.pinned_contexts]);

  // Apply explicit pressure_control.requested_mode once when a reply arrives
  useEffect(() => {
    for (const msg of messages) {
      const requested = msg.pressure_control?.requested_mode;
      if (
        msg.role === "assistant" &&
        requested &&
        (requested === "gentle" || requested === "realistic" || requested === "stress") &&
        !appliedPressureMsgsRef.current.has(msg.id)
      ) {
        appliedPressureMsgsRef.current.add(msg.id);
        setPressure(requested);
        remember(pressureStorageKey, requested);
      }
    }
  }, [messages, pressureStorageKey]);

  useEffect(() => {
    folderRequest.current++;
    setFolderAuthorizing(false);
    setActiveSkills([]);
    setSkillParamsById({});
    setPendingFolderPayload(null);
    setAuthorizedFolder(null);
    setContextAttachments([]);
    setUnpinnedHistory([]);
    hydratedPinnedSessionRef.current = undefined;
  }, [sessionId]);

  useEffect(() => {
    if (session?.context?.authorized_folder) {
      setAuthorizedFolder(session.context.authorized_folder);
    } else if (session?.id && !pendingFolderPayload) {
      setAuthorizedFolder(null);
    }
  }, [session?.id, session?.context?.authorized_folder, pendingFolderPayload]);

  function handleSelectSkill(
    skill: BuiltinSkillSpec,
    presetPrompt?: string,
    presetParams?: Record<string, string>,
  ) {
    if (presetPrompt) {
      setActiveSkills([skill]);
      const defaults = { ...getDefaultSkillParams(skill), ...(presetParams ?? {}) };
      setSkillParamsById({ [skill.id]: defaults });
      put(presetPrompt);
    } else {
      setActiveSkills((prev) => toggleCompatibleSkills(prev, skill));
      setSkillParamsById((prev) => {
        if (prev[skill.id]) {
          const next = { ...prev };
          delete next[skill.id];
          return next;
        }
        const updated: Record<string, Record<string, string>> = {};
        for (const [k, v] of Object.entries(prev)) {
          if (!areSkillsIncompatible(k, skill.id)) updated[k] = v;
        }
        const defaults = { ...getDefaultSkillParams(skill), ...(presetParams ?? {}) };
        updated[skill.id] = defaults;
        return updated;
      });
    }
    composerTextareaRef.current?.focus?.();
  }

  function handleRemoveSkill(skillId: string) {
    setActiveSkills((prev) => prev.filter((s) => s.id !== skillId));
    setSkillParamsById((prev) => {
      if (!(skillId in prev)) return prev;
      const next = { ...prev };
      delete next[skillId];
      return next;
    });
  }

  function handleClearSkill() {
    setActiveSkills([]);
    setSkillParamsById({});
  }

  function handleChangeSkillParam(key: string, value: string, skillId?: string) {
    const targetId = skillId || activeSkill?.id;
    if (!targetId) return;
    setSkillParamsById((prev) => ({
      ...prev,
      [targetId]: { ...(prev[targetId] ?? {}), [key]: value },
    }));
    if (
      targetId === "mock" &&
      key === "pressure" &&
      (value === "gentle" || value === "realistic" || value === "stress")
    ) {
      updatePressure(value);
    }
  }

  function beginFolderRequest() {
    // The same session keeps its grant when the interview switches between drafts.
    const request = ++folderRequest.current;
    setFolderAuthorizing(true);
    setError(null);
    return () => activeRef.current && request === folderRequest.current;
  }

  async function handleAuthorizeFolder(files: File[]) {
    const current = beginFolderRequest();
    try {
      const payload = await readLocalFolderSelection(files);
      if (!current()) return;
      if (!payload) {
        throw new Error(
          english
            ? "No readable text or code files found in this folder."
            : "该目录内未找到可读的文本或代码文件，已跳过敏感文件与二进制文件。",
        );
      }
      if (!sessionId) {
        if (activeDraftKeyRef.current !== activeDraftKey) return;
        setPendingFolderPayload(payload);
        setAuthorizedFolder({
          folder_name: payload.folder_name,
          file_count: payload.files.length,
          sample_paths: payload.files.slice(0, 40).map((f) => f.path),
        });
        return;
      }
      await requireLocalFolderRuntime("send");
      if (!current()) return;
      const res = await api.post<{ session_id: number; authorized_folder: AuthorizedFolderMeta }>(
        sessionPath(sessionId) + "/authorized-folder",
        payload,
      );
      if (res.session_id !== sessionId || !(res.authorized_folder?.file_count > 0)) {
        throw new Error(
          english
            ? "Folder access unconfirmed. Refresh and try again."
            : "未确认文件夹授权，请刷新后重试。",
        );
      }
      if (current()) {
        setAuthorizedFolder(res.authorized_folder);
        setPendingFolderPayload(null);
      }
    } catch (reason) {
      if (current()) throw reason;
    } finally {
      if (current()) setFolderAuthorizing(false);
    }
  }

  async function handleRevokeFolder() {
    if (!sessionId) {
      setPendingFolderPayload(null);
      setAuthorizedFolder(null);
      return;
    }
    const current = beginFolderRequest();
    try {
      const receipt = await api.del<{ session_id: number; revoked: boolean }>(
        sessionPath(sessionId) + "/authorized-folder",
      );
      if (receipt.session_id !== sessionId || receipt.revoked !== true) {
        throw new Error(
          english
            ? "Folder revocation unconfirmed. Please retry."
            : "未确认撤销文件夹访问，请重试。",
        );
      }
      if (current()) {
        setPendingFolderPayload(null);
        setAuthorizedFolder(null);
      }
    } catch (reason) {
      if (current()) setError(normalizeError(reason));
    } finally {
      if (current()) setFolderAuthorizing(false);
    }
  }

  function handleAddContext(item: ContextAttachment) {
    setContextAttachments((prev) => {
      if (prev.some((existing) => existing.id === item.id)) return prev;
      return [...prev, item];
    });
    // A re-added one-turn reference does not cancel a pending unpin.
    if (item.pinned) setUnpinnedHistory((prev) => prev.filter((u) => u.id !== item.id));
  }

  const updateContextLabel = useCallback(
    (id: string, next: Pick<ContextAttachment, "label" | "subtitle" | "meta">) => {
      setContextAttachments((prev) =>
        prev.map((item) =>
          item.id === id
            ? {
                ...item,
                label: next.label,
                subtitle: next.subtitle ?? item.subtitle,
                meta: next.meta ? { ...(item.meta ?? {}), ...next.meta } : item.meta,
              }
            : item,
        ),
      );
    },
    [],
  );

  function rememberUnpin(item: ContextAttachment) {
    setUnpinnedHistory((hist) => [
      ...hist.filter((entry) => entry.id !== item.id),
      { ...item, pinned: false, unpin: true },
    ]);
  }

  function handleRemoveContext(id: string) {
    const removed = contextAttachments.find((item) => item.id === id);
    if (removed?.pinned) rememberUnpin(removed);
    setContextAttachments((prev) => prev.filter((item) => item.id !== id));
  }

  function handleTogglePinContext(id: string) {
    const current = contextAttachments.find((item) => item.id === id);
    if (!current) return;
    if (current.pinned) rememberUnpin(current);
    else setUnpinnedHistory((hist) => hist.filter((h) => h.id !== id));
    setContextAttachments((prev) =>
      prev.map((item) => (item.id === id ? { ...item, pinned: !item.pinned } : item)),
    );
  }

  const clearPendingFolderPayload = useCallback(() => {
    setPendingFolderPayload(null);
  }, []);

  const clearEphemeralContexts = useCallback(() => {
    setContextAttachments((prev) => prev.filter((c) => c.pinned));
    setUnpinnedHistory([]);
  }, []);

  const resetForExplicitNew = useCallback(() => {
    setActiveSkills([]);
    setSkillParamsById({});
    setAuthorizedFolder(null);
    setPendingFolderPayload(null);
    setContextAttachments([]);
    setUnpinnedHistory([]);
  }, []);

  return {
    thinkingMode,
    handleChangeThinkingMode,
    pressure,
    interruptEnabled,
    updatePressure,
    updateInterruptEnabled,
    activeSkills,
    activeSkill,
    skillParamsById,
    handleSelectSkill,
    handleRemoveSkill,
    handleClearSkill,
    handleChangeSkillParam,
    authorizedFolder,
    pendingFolderPayload,
    folderAuthorizing,
    handleAuthorizeFolder,
    handleRevokeFolder,
    contextAttachments,
    unpinnedHistory,
    handleAddContext,
    updateContextLabel,
    handleRemoveContext,
    handleTogglePinContext,
    clearPendingFolderPayload,
    clearEphemeralContexts,
    resetForExplicitNew,
  };
}
