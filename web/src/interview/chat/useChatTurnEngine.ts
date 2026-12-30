import { useEffect, useRef, useState, type Dispatch, type MutableRefObject, type SetStateAction } from "react";
import type { NavigateFunction } from "react-router-dom";
import { api, normalizeError, workspaceStorageKey, type BackgroundTaskItem } from "../../api/client";
import type { CurriculumNoteDetail } from "../../api/curriculum";
import { createRequestId } from "../../lib/requestId";
import { track } from "../../telemetry";
import type { ExamReviewAskPayload } from "../exam/ExamReviewPane";
import type { ErrorLike } from "../kit/ErrorNotice";
import { uploadProjectMaterial } from "../kit/safeMaterialUpload";
import type { StudyPaneAskRequest } from "../study-pane/StudyCurriculumReader";
import { trackReportQuestionAsk, trackUnlinkedExamReview } from "../uxTelemetry";
import { requireLocalFolderRuntime } from "./authorizedFolder";
import {
  extractSlashSkillsFromText,
  getDefaultSkillParams,
  normalizeCompatibleSkills,
  resolveCoordinatedSkillRole,
  type BuiltinSkillSpec,
} from "./builtinSkills";
import { titleForPrompt } from "./ChatSessionHeader";
import {
  buildOutgoingStudyContext,
  buildPressureDirective,
  remember,
  resolveEmptyComposerFallbackPrompt,
  studyAction,
  type ChatPanel,
  type SendMessageDetails,
  type SendMessageOptions,
} from "./chatWorkspaceHelpers";
import { detectDirectUploadIntent, type LiveTurn } from "./clientEffects";
import {
  chatUrl,
  errorText,
  makeExamAttachment,
  makeExamQuestionAttachment,
  parsePrompt,
  positiveId,
  requestedWorkflow,
  workflowCommand,
  workflows,
  type AuthorizedFolderMeta,
  type AuthorizedFolderPayload,
  type ContextAttachment,
  type ExamReviewMode,
  type ImportStagingState,
  type InterviewerPressure,
  type Message,
  type ModelOption,
  type Role,
  type Session,
  type ThinkingMode,
  type Workflow,
  type WorkflowOperation,
  type WorkflowRun,
} from "./model";
import { notifyHistory, sessionPath, sessionsPath } from "./useConversation";

interface UseChatTurnEngineOptions {
  sessionId?: number;
  session: Session | undefined;
  messages: Message[];
  run: WorkflowRun | undefined;
  isMockAnswerActive: boolean;
  unavailable: boolean;
  generating: Message | undefined;
  busy: boolean;
  setBusy: Dispatch<SetStateAction<boolean>>;
  setError: Dispatch<SetStateAction<ErrorLike>>;
  english: boolean;
  params: URLSearchParams;
  removeQuery: (...keys: string[]) => void;
  navigate: NavigateFunction;
  refresh: () => Promise<unknown>;
  applyWorkflow: (workflow: WorkflowRun) => void;
  applyInterruption: (messageId: number, attempt: number) => void;
  liveTurn: { current: LiveTurn | undefined };
  activeRef: MutableRefObject<boolean>;
  inFlightRef: MutableRefObject<boolean>;
  createdSessionRef: MutableRefObject<number | undefined>;
  pendingSendRef: MutableRefObject<{ signature: string; requestId: string } | undefined>;
  stickToEndRef: MutableRefObject<boolean>;
  activeDraftKeyRef: MutableRefObject<string>;
  sentTurnSinceReportRef: MutableRefObject<boolean>;
  syncedExamBindRef: MutableRefObject<string>;
  activeDraftKey: string;
  input: string;
  setInput: Dispatch<SetStateAction<string>>;
  put: (value: string) => void;
  selectedRole: Role | null;
  showRole: (role: Role | null) => void;
  selectedModel: ModelOption | null;
  sessionModelId: string | undefined;
  thinkingMode: ThinkingMode;
  pressure: InterviewerPressure;
  interruptEnabled: boolean;
  activeSkills: BuiltinSkillSpec[];
  availableSkills: BuiltinSkillSpec[];
  skillParamsById: Record<string, Record<string, string>>;
  authorizedFolder: AuthorizedFolderMeta | null;
  pendingFolderPayload: AuthorizedFolderPayload | null;
  folderAuthorizing: boolean;
  contextAttachments: ContextAttachment[];
  unpinnedHistory: ContextAttachment[];
  pendingFiles: File[];
  setPendingFiles: Dispatch<SetStateAction<File[]>>;
  setUploadingImport: Dispatch<SetStateAction<boolean>>;
  setStagingOverride: Dispatch<SetStateAction<ImportStagingState | undefined>>;
  pendingStudyQuote: StudyPaneAskRequest | null;
  setPendingStudyQuote: Dispatch<SetStateAction<StudyPaneAskRequest | null>>;
  wantsStudySplit: boolean;
  loadedStudyNote: CurriculumNoteDetail | null;
  studySectionParam: string | null;
  wantsQuestionPeek?: boolean;
  loadedQuestionPeek?: { short_code: string; title: string } | null;
  activeReportId: number | undefined;
  report: number | undefined;
  externalTopic: string | undefined;
  setPaneHighlightOrder: Dispatch<SetStateAction<number | null>>;
  setOpenedReportId: Dispatch<SetStateAction<number | undefined>>;
  reviewMode: ExamReviewMode;
  setSplitDismissed: Dispatch<SetStateAction<boolean>>;
  setMobileSplitTab: Dispatch<SetStateAction<"report" | "chat">>;
  onAddContext: (item: ContextAttachment) => void;
  composerTextareaRef: MutableRefObject<HTMLTextAreaElement | null>;
  setPalette: Dispatch<SetStateAction<boolean>>;
  setMockIntroOpen: Dispatch<SetStateAction<boolean>>;
  setReplaceWorkflow: Dispatch<SetStateAction<Workflow | undefined>>;
  visiblePanel: ChatPanel | undefined;
  setPanel: Dispatch<SetStateAction<ChatPanel | undefined>>;
  activeSessionExamTasks: BackgroundTaskItem[];
  setTaskCompactInChat: (
    taskId: string,
    compact: boolean,
    opts?: { sessionId?: number; handoffNotice?: boolean },
  ) => void;
  rebindUnscopedTasks: (sessionId: number) => void;
  clearSkillsAfterSend: () => void;
  clearPendingFolderAfterSend: () => void;
  clearEphemeralContextsAfterSend: () => void;
}

const IMAGE_FILE_RE = /\.(png|jpe?g|webp|gif|bmp|heic|heif)$/i;

function isImageAttachmentFile(file: File): boolean {
  return (file.type || "").toLowerCase().startsWith("image/") || IMAGE_FILE_RE.test(file.name || "");
}

interface RecoverableUploadPayload {
  sessionId: number;
  files: File[];
  instruction: string;
  activeSkills: BuiltinSkillSpec[];
  skillParamsById: Record<string, Record<string, string>>;
}

export function useChatTurnEngine(opts: UseChatTurnEngineOptions) {
  const {
    sessionId,
    session,
    messages,
    run,
    isMockAnswerActive,
    unavailable,
    generating,
    busy,
    setBusy,
    setError,
    english,
    params,
    removeQuery,
    navigate,
    refresh,
    applyWorkflow,
    applyInterruption,
    liveTurn,
    activeRef,
    inFlightRef,
    createdSessionRef,
    pendingSendRef,
    stickToEndRef,
    activeDraftKeyRef,
    sentTurnSinceReportRef,
    syncedExamBindRef,
    activeDraftKey,
    input,
    setInput,
    put,
    selectedRole,
    showRole,
    selectedModel,
    sessionModelId,
    thinkingMode,
    pressure,
    interruptEnabled,
    activeSkills,
    availableSkills,
    skillParamsById,
    authorizedFolder,
    pendingFolderPayload,
    folderAuthorizing,
    contextAttachments,
    unpinnedHistory,
    pendingFiles,
    setPendingFiles,
    setUploadingImport,
    setStagingOverride,
    pendingStudyQuote,
    setPendingStudyQuote,
    wantsStudySplit,
    loadedStudyNote,
    studySectionParam,
    wantsQuestionPeek = false,
    loadedQuestionPeek = null,
    activeReportId,
    report,
    externalTopic,
    setPaneHighlightOrder,
    setOpenedReportId,
    reviewMode,
    setSplitDismissed,
    setMobileSplitTab,
    onAddContext,
    composerTextareaRef,
    setPalette,
    setMockIntroOpen,
    setReplaceWorkflow,
    visiblePanel,
    setPanel,
    activeSessionExamTasks,
    setTaskCompactInChat,
    rebindUnscopedTasks,
    clearSkillsAfterSend,
    clearPendingFolderAfterSend,
    clearEphemeralContextsAfterSend,
  } = opts;

  const urlProjectId = positiveId(params.get("project_id"));
  const urlImportId = positiveId(params.get("import_id"));

  const prevSessionIdRef = useRef<number | undefined>(sessionId);
  const prevSelectedRoleRef = useRef<Role | null>(selectedRole);
  const roleClearedRef = useRef(false);
  const lastUploadRef = useRef<RecoverableUploadPayload | null>(null);
  const [recoverableUploadSessionId, setRecoverableUploadSessionId] = useState<number | null>(null);
  useEffect(() => {
    if (prevSessionIdRef.current !== sessionId) {
      prevSessionIdRef.current = sessionId;
      roleClearedRef.current = false;
      prevSelectedRoleRef.current = selectedRole;
      if (lastUploadRef.current && lastUploadRef.current.sessionId !== sessionId) {
        lastUploadRef.current = null;
        setRecoverableUploadSessionId(null);
      }
      return;
    }
    if (selectedRole !== null) {
      roleClearedRef.current = false;
    } else if (prevSelectedRoleRef.current !== null) {
      roleClearedRef.current = true;
    }
    prevSelectedRoleRef.current = selectedRole;
  }, [sessionId, selectedRole]);

  useEffect(() => {
    const latestMsg = messages[messages.length - 1];
    if (
      latestMsg &&
      latestMsg.role === "assistant" &&
      latestMsg.status === "completed" &&
      lastUploadRef.current &&
      lastUploadRef.current.sessionId === sessionId
    ) {
      lastUploadRef.current = null;
      setRecoverableUploadSessionId(null);
    }
  }, [messages, sessionId]);

  function guardVisionModelForImages(filesToCheck: File[]): boolean {
    if (!filesToCheck.some(isImageAttachmentFile)) return true;
    if (!selectedModel || selectedModel.capabilities.vision) return true;
    const modelLabel = selectedModel.label || selectedModel.model;
    setError({
      code: "VISION_MODEL_REQUIRED",
      category: "model_config",
      status: 422,
      title: english ? "Vision model required" : "当前模型暂不支持看图",
      message: english
        ? `"${modelLabel}" is text-only and cannot read images. Switch to a vision-capable model in the bottom-left picker (or Settings → Models) and send again — your attached files are preserved.`
        : `当前所选模型（${modelLabel}）仅支持纯文本，无法直接查看图片。请在输入框左下角切换到支持视觉的模型（或前往「设置 → 模型」启用视觉能力）后直接发送，原附件已为你保留。`,
      hint: english
        ? "Models with the Vision badge (e.g., Qwen-VL, Kimi-K2.5/K3, GPT-4o, Gemini, Claude) read uploaded screenshots directly."
        : "带有「视觉」标识的模型（或你在模型设置中勾选支持视觉的多模态模型）可直接原图直传查看截图。",
      retryable: false,
      retry_after: null,
      request_id: null,
      action: {
        type: "open_model_settings" as const,
        label: english ? "Configure Vision Model" : "前往模型设置",
      },
      details: { model: selectedModel.model, provider: selectedModel.provider },
    });
    return false;
  }

  async function submitChatUpload(
    filesToSend: File[],
    instructionText: string,
    skillsToSend: BuiltinSkillSpec[],
    paramsById: Record<string, Record<string, string>>,
    options?: { clearComposerDraftKey?: string },
  ) {
    if (!guardVisionModelForImages(filesToSend)) return;
    await perform(async () => {
      setUploadingImport(true);
      try {
        const topicHint = instructionText || filesToSend.map((f) => f.name).join("、");
        const id = await ensureSession(topicHint);
        const form = new FormData();
        for (const f of filesToSend) form.append("files", f);
        if (instructionText) form.set("instruction", instructionText);
        if (selectedModel?.id) form.set("model_id", selectedModel.id);
        const explicitInterviewSkill = skillsToSend.some(
          (s) => s.id === "mianjing" || s.id === "grill",
        );
        form.set("import_mode", explicitInterviewSkill ? "interview_extract" : "auto");
        if (skillsToSend.length > 0) {
          form.set("active_skill", skillsToSend[0].id);
          form.set("active_skills", JSON.stringify(skillsToSend.map((s) => s.id)));
          const mergedParams =
            skillsToSend.length === 1
              ? (paramsById[skillsToSend[0].id] ?? {})
              : paramsById;
          if (Object.keys(mergedParams).length > 0) {
            form.set("skill_params", JSON.stringify(mergedParams));
          }
        }
        const requestId = createRequestId();
        form.set("request_id", requestId);
        liveTurn.current = { sessionId: id, requestId };
        lastUploadRef.current = {
          sessionId: id,
          files: [...filesToSend],
          instruction: instructionText,
          activeSkills: [...skillsToSend],
          skillParamsById: { ...paramsById },
        };
        setRecoverableUploadSessionId(id);
        const res = await api.upload<{
          import_staging?: ImportStagingState | null;
          import_pending?: boolean;
        }>(sessionPath(id) + "/import-materials", form);
        if (options?.clearComposerDraftKey) {
          remember(options.clearComposerDraftKey, "");
          if (activeRef.current) {
            setPendingFiles([]);
            if (activeDraftKeyRef.current === options.clearComposerDraftKey) setInput("");
          }
        }
        if (activeRef.current && id === sessionId && res?.import_staging) {
          setStagingOverride(res.import_staging);
        }
        stickToEndRef.current = true;
        await moveTo(id);
      } finally {
        if (activeRef.current) setUploadingImport(false);
      }
    });
  }

  async function retryLastFailedUpload() {
    const saved = lastUploadRef.current;
    if (!saved || (sessionId !== undefined && saved.sessionId !== sessionId)) return;
    setError(null);
    await submitChatUpload(
      saved.files,
      saved.instruction,
      saved.activeSkills,
      saved.skillParamsById,
    );
  }

  function restoreLastFailedUpload() {
    const saved = lastUploadRef.current;
    if (!saved || (sessionId !== undefined && saved.sessionId !== sessionId)) return;
    setPendingFiles([...saved.files]);
    if (saved.instruction) put(saved.instruction);
    setError(null);
  }

  function requestModelId(choice?: string, previous?: string | null) {
    if (choice) return choice;
    const history = previous?.trim() || sessionModelId;
    if (history && !/^(?:local|edge)::/.test(history)) {
      throw new Error(
        english
          ? "Confirm the model next to the message box, then try again."
          : "请在输入框旁确认这次对话使用的模型，再试一次。",
      );
    }
    return history;
  }

  async function perform(operation: () => Promise<void>) {
    if (inFlightRef.current) return false;
    inFlightRef.current = true;
    setBusy(true);
    setError(null);
    try {
      await operation();
      return true;
    } catch (err) {
      if (activeRef.current) setError(normalizeError(err, errorText(err)));
      return false;
    } finally {
      inFlightRef.current = false;
      if (activeRef.current) setBusy(false);
    }
  }

  async function ensureSession(topic: string) {
    const id = sessionId ?? createdSessionRef.current;
    if (id) return id;
    const created = await api.post<Session>(sessionsPath, {
      source_type: "free",
      topic: topic.slice(0, 8000),
      title: titleForPrompt(topic),
      ...(urlProjectId ? { project_id: urlProjectId } : {}),
      ...(urlImportId ? { import_id: urlImportId } : {}),
    });
    createdSessionRef.current = created.id;
    if (selectedModel?.id) {
      try {
        if (typeof localStorage !== "undefined") {
          localStorage.setItem(
            workspaceStorageKey(`cp-chat-model:${created.id}`),
            selectedModel.id,
          );
        }
      } catch {
        /* ignore private storage errors */
      }
    }
    notifyHistory();
    return created.id;
  }

  async function moveTo(id: number, fromExamSend = false) {
    notifyHistory();
    if (!activeRef.current) return;
    if (id === sessionId) {
      await refresh().catch(() => {});
    } else {
      if (!sessionId) {
        rebindUnscopedTasks(id);
      }
      const base = chatUrl(id, report ?? activeReportId);
      const navOpts = fromExamSend
        ? { replace: true, state: { fromExamSend: true } }
        : { replace: true };
      if (wantsStudySplit || wantsQuestionPeek) {
        const nextUrl = new URL(base, window.location.origin);
        const sn = params.get("study_note");
        const sec = params.get("section");
        const tb = params.get("tab");
        const sf = params.get("srs_filter");
        const qp = params.get("question");
        if (sn) nextUrl.searchParams.set("study_note", sn);
        if (sec) nextUrl.searchParams.set("section", sec);
        if (tb) nextUrl.searchParams.set("tab", tb);
        if (sf) nextUrl.searchParams.set("srs_filter", sf);
        if (qp) nextUrl.searchParams.set("question", qp);
        navigate(nextUrl.pathname + nextUrl.search, navOpts);
      } else {
        navigate(base, navOpts);
      }
    }
  }

  async function sendTo(
    id: number,
    content: string,
    role: Role,
    details: SendMessageDetails = {},
  ) {
    const effectiveModelId = requestModelId(details.modelId ?? selectedModel?.id);
    const body = {
      content,
      agent_role: role,
      action:
        details.mock?.purpose === "mock_answer"
          ? "critique"
          : (details.actionOverride ?? studyAction(role, content, details.questionId)),
      mode: "auto",
      project_id:
        details.projectId ??
        positiveId(
          String(
            details.contextAttachments?.find((item) => item.kind === "project" && !item.unpin)
              ?.ref_id ?? "",
          ),
        ) ??
        urlProjectId ??
        session?.context?.project_id,
      agent_question_id: details.questionId,
      ...(!details.mock ? { thinking_mode: thinkingMode } : {}),
      ...(effectiveModelId ? { model_id: effectiveModelId } : {}),
      ...(details.activeSkill ? { active_skill: details.activeSkill } : {}),
      ...(details.activeSkills?.length ? { active_skills: details.activeSkills } : {}),
      ...(details.skillParams && Object.keys(details.skillParams).length > 0
        ? { skill_params: details.skillParams }
        : {}),
      ...(details.skillParamsMap && Object.keys(details.skillParamsMap).length > 0
        ? { skill_params_map: details.skillParamsMap }
        : {}),
      ...(details.authorizedFolder ? { authorized_folder: details.authorizedFolder } : {}),
      ...(details.disableNlProjectBind ? { disable_nl_project_bind: true } : {}),
      ...(details.contextAttachments?.length
        ? { context_attachments: details.contextAttachments }
        : {}),
      ...(details.viewportExamId ? { viewport_exam_id: details.viewportExamId } : {}),
      ...(details.reviewMode ? { review_mode: details.reviewMode } : {}),
      ...(details.examReview
        ? {
            exam_id: details.examReview.examId,
            ...(details.examReview.examOrderNo
              ? { exam_order_no: details.examReview.examOrderNo }
              : {}),
            ...(details.examReview.reviewMode
              ? { review_mode: details.examReview.reviewMode }
              : {}),
            ...(details.examReview.rubricCriterion
              ? { rubric_criterion: details.examReview.rubricCriterion }
              : {}),
          }
        : {}),
      ...(details.studyContext ? { study_context: details.studyContext } : {}),
      ...(details.questionPeekContext
        ? { question_peek_context: details.questionPeekContext }
        : {}),
      ...(details.mock
        ? {
            purpose: details.mock.purpose,
            workflow_run_id: details.mock.run.run_id,
            workflow_step: details.mock.run.current,
            workflow_revision: details.mock.run.revision,
          }
        : {}),
    };
    if (details.authorizedFolder) await requireLocalFolderRuntime("send");
    const signature = JSON.stringify(body);
    const requestId =
      pendingSendRef.current?.signature === signature
        ? pendingSendRef.current.requestId
        : createRequestId();
    pendingSendRef.current = { signature, requestId };
    liveTurn.current = { sessionId: id, requestId };
    await api.post(sessionPath(id) + "/messages", { ...body, request_id: requestId });
    pendingSendRef.current = undefined;
  }

  async function sendMessage(
    content: string,
    role: Role,
    options: SendMessageOptions = {},
  ) {
    if (!content.trim() || unavailable || generating) return false;
    if (run?.id === "mock" && run.status !== "completed" && !options.mock) {
      setError(
        english
          ? "Use the interview bar or unified answer mode to answer, retry, pause or continue this stage."
          : "请在模拟面试栏或统一作答框中作答、重试、暂停或继续当前环节。",
      );
      return false;
    }
    sentTurnSinceReportRef.current = true;
    const draftKeyBeforeSend = activeDraftKey;
    return perform(async () => {
      const id = await ensureSession(content);
      try {
        await sendTo(id, content, role, options);
      } catch (err) {
        if (id === sessionId) await moveTo(id);
        throw err;
      }
      if (options.fromComposer) {
        remember(draftKeyBeforeSend, "");
        if (activeRef.current && activeDraftKeyRef.current === draftKeyBeforeSend) {
          setInput("");
        }
      }
      stickToEndRef.current = true;
      const sentWithExamContext = Boolean(
        options.viewportExamId ||
          options.examReview ||
          options.contextAttachments?.some(
            (c) => c.kind === "exam" || c.kind === "exam_question",
          ),
      );
      await moveTo(id, sentWithExamContext);
    });
  }

  function closeExamPane() {
    return perform(async () => {
      const id = sessionId ?? createdSessionRef.current;
      // Clear legacy active_exam_id on older sessions so closing the pane stays closed on reload.
      if (id && session?.context?.active_exam_id) {
        await api.patch(sessionPath(id), {
          active_exam_id: null,
          active_question_order: null,
        });
      }
      setSplitDismissed(true);
      setOpenedReportId(undefined);
      setPaneHighlightOrder(null);
      syncedExamBindRef.current = "";
      removeQuery("report", "focus", "rubric", "prompt");
    });
  }

  function handleAskFromExamPane(payload: ExamReviewAskPayload) {
    setPaneHighlightOrder(payload.orderNo ?? null);
    setMobileSplitTab("chat");
    trackReportQuestionAsk({
      examId: payload.examId,
      orderNo: payload.orderNo,
      verdict: payload.verdict,
      reviewMode,
      viaRubric: Boolean(payload.rubricCriterion),
    });
    const oneShot =
      payload.orderNo != null
        ? makeExamQuestionAttachment(payload.examId, payload.orderNo, {
            questionTitle: payload.questionTitle,
            examTitle: payload.examTitle,
            rubricCriterion: payload.rubricCriterion ?? null,
            english,
          })
        : makeExamAttachment(payload.examId, payload.examTitle, null, english);
    void sendMessage(payload.prompt, "coach", {
      modelId: selectedModel?.id,
      viewportExamId: payload.examId,
      reviewMode,
      contextAttachments: [
        {
          id: oneShot.id,
          kind: oneShot.kind,
          ref_id: oneShot.ref_id ?? oneShot.id,
          label: oneShot.label,
          ...(oneShot.subtitle ? { subtitle: oneShot.subtitle } : {}),
          ...(oneShot.meta ? { meta: oneShot.meta as Record<string, unknown> } : {}),
          pinned: false,
        },
      ],
    });
  }

  function handleQuoteFromExamPane(payload: ExamReviewAskPayload) {
    setPaneHighlightOrder(payload.orderNo ?? null);
    const chip =
      payload.orderNo != null
        ? makeExamQuestionAttachment(payload.examId, payload.orderNo, {
            questionTitle: payload.questionTitle,
            examTitle: payload.examTitle,
            rubricCriterion: payload.rubricCriterion ?? null,
            english,
          })
        : makeExamAttachment(payload.examId, payload.examTitle, null, english);
    onAddContext(chip);
    setMobileSplitTab("chat");
    composerTextareaRef.current?.focus?.();
  }

  async function updateWorkflow(operation: WorkflowOperation) {
    if (unavailable) return false;
    return perform(async () => {
      const id =
        sessionId ??
        (await ensureSession(
          workflows.find(
            (item) => operation.operation === "start" && operation.workflow === item.id,
          )?.name ?? "技能对话",
        ));
      let moved = false;
      try {
        const workflow = await api.patch<WorkflowRun>(
          sessionPath(id) + "/interview-workflow",
          {
            ...operation,
            expected_revision: run?.revision ?? 0,
          },
        );
        if (id === sessionId && activeRef.current) applyWorkflow(workflow);
        if (
          workflow.id === "mock" &&
          workflow.status === "running" &&
          (operation.operation === "advance" ||
            operation.operation === "skip" ||
            operation.operation === "converge")
        ) {
          const isFinalReport = workflow.current === workflow.steps.length - 1;
          const baseQuestionPrompt = english
            ? "Ask the current stage question."
            : "请开始当前环节，一次只问一个问题。";
          try {
            await sendTo(
              id,
              isFinalReport
                ? baseQuestionPrompt
                : buildPressureDirective(baseQuestionPrompt, english, pressure, interruptEnabled),
              "interviewer",
              {
                modelId: selectedModel?.id,
                mock: {
                  run: workflow,
                  purpose: isFinalReport ? "mock_report" : "mock_question",
                },
              },
            );
          } finally {
            moved = true;
            await moveTo(id);
          }
        }
      } catch (err) {
        await refresh().catch(() => {});
        throw err;
      }
      if (!moved) await moveTo(id);
    });
  }

  async function start(workflow: Workflow, topic?: string, force = false, fromComposer = false) {
    const definition = workflows.find((item) => item.id === workflow);
    if (!definition || unavailable || generating) return;
    if (run && run.status !== "completed" && !force) {
      setReplaceWorkflow(workflow);
      return;
    }
    const draftKeyBeforeStart = activeDraftKey;
    return perform(async () => {
      const id = await ensureSession(
        (workflow === "mock" && english ? "Full mock interview" : definition.name) +
          (topic ? " · " + topic : ""),
      );
      const started = await api.patch<WorkflowRun>(sessionPath(id) + "/interview-workflow", {
        operation: "start",
        workflow,
        expected_revision: run?.revision ?? 0,
      });
      try {
        if (fromComposer) {
          remember(draftKeyBeforeStart, "");
          if (activeRef.current && activeDraftKeyRef.current === draftKeyBeforeStart) {
            setInput("");
          }
        }
        if (activeRef.current) {
          setMockIntroOpen(false);
          const mockBasePrompt =
            (english
              ? "Start with preparation. Ask about my target role and practice goals."
              : "请从准备环节开始，先问我的目标岗位和练习方向。") + (topic ? "\n" + topic : "");
          await sendTo(
            id,
            workflow === "mock"
              ? buildPressureDirective(mockBasePrompt, english, pressure, interruptEnabled)
              : definition.prompt + (topic ? "\n主题：" + topic : ""),
            definition.role,
            workflow === "mock"
              ? { modelId: selectedModel?.id, mock: { run: started, purpose: "mock_question" } }
              : { modelId: selectedModel?.id },
          );
        }
      } finally {
        stickToEndRef.current = true;
        await moveTo(id);
      }
    });
  }

  async function send() {
    if (folderAuthorizing) return;
    if (
      (!input.trim() &&
        !pendingStudyQuote &&
        pendingFiles.length === 0 &&
        contextAttachments.length === 0 &&
        !authorizedFolder &&
        activeSkills.length === 0) ||
      unavailable ||
      generating ||
      busy
    ) {
      return;
    }
    const raw = input.trim();

    if (pendingFiles.length > 0) {
      const filesToSend = [...pendingFiles];
      const draftKeyBeforeSend = activeDraftKey;
      const directTarget = detectDirectUploadIntent(raw);
      if (directTarget === "ephemeral_project_upload") {
        await perform(async () => {
          setUploadingImport(true);
          try {
            if (filesToSend.length !== 1) {
              throw new Error(
                english
                  ? "Import one project file at a time."
                  : "项目材料每次只能导入一个文件，请先移除多余的附件。",
              );
            }
            await uploadProjectMaterial(filesToSend[0]);
            remember(draftKeyBeforeSend, "");
            if (activeRef.current) {
              setPendingFiles([]);
              if (activeDraftKeyRef.current === draftKeyBeforeSend) setInput("");
            }
            window.dispatchEvent(new Event("interview-context-changed"));
            const id = await ensureSession(raw || filesToSend[0].name || "项目经历导入");
            await moveTo(id);
            await refresh().catch(() => {});
          } finally {
            if (activeRef.current) setUploadingImport(false);
          }
        });
        return;
      }
      if (directTarget === "knowledge_document") {
        await perform(async () => {
          setUploadingImport(true);
          try {
            const form = new FormData();
            for (const f of filesToSend) form.append("files", f);
            await api.upload("/knowledge/documents", form);
            remember(draftKeyBeforeSend, "");
            if (activeRef.current) {
              setPendingFiles([]);
              if (activeDraftKeyRef.current === draftKeyBeforeSend) setInput("");
            }
            window.dispatchEvent(new Event("interview-context-changed"));
            const id = await ensureSession(raw || filesToSend[0].name);
            await moveTo(id);
            await refresh().catch(() => {});
          } finally {
            if (activeRef.current) setUploadingImport(false);
          }
        });
        return;
      }
      await submitChatUpload(filesToSend, raw, activeSkills, skillParamsById, {
        clearComposerDraftKey: draftKeyBeforeSend,
      });
      return;
    }

    // Concurrency boundary: if AI Live Exam generation is running in this chat,
    // gracefully collapse it into a 1-line background bar, notify the user, and answer normally.
    if (activeSessionExamTasks.length > 0) {
      for (const task of activeSessionExamTasks) {
        setTaskCompactInChat(task.id, true, { sessionId, handoffNotice: true });
      }
    }

    const workflow = requestedWorkflow(raw);
    if (workflow) {
      await start(workflow, externalTopic, false, true);
      return;
    }
    const command = run && workflowCommand(raw);
    if (command) {
      if (command.operation === "change") {
        const original = /^(?:把|将)(.+?)(?:换成|改为|改成)/.exec(raw)?.[1].trim();
        const index = run.steps.findIndex(
          (step, at) => at >= run.current && original?.startsWith(step),
        );
        if (index >= 0) command.step = index;
        else if (original && !/^(?:当前|这一?步|这道题)/.test(original)) {
          setError("没找到「" + original + "」。请在技能卡里选择要修改的步骤。");
          return;
        }
      }
      const draftKeyBeforeCommand = activeDraftKey;
      if (await updateWorkflow(command)) {
        remember(draftKeyBeforeCommand, "");
        if (activeRef.current && activeDraftKeyRef.current === draftKeyBeforeCommand) {
          setInput("");
        }
      }
      return;
    }
    if (isMockAnswerActive && run) {
      await sendMessage(raw, "interviewer", {
        fromComposer: true,
        modelId: selectedModel?.id,
        mock: { run, purpose: "mock_answer" },
      });
      return;
    }

    const outgoingContexts = [
      ...contextAttachments.map((c) => ({
        kind: c.kind,
        ref_id: c.ref_id ?? c.id,
        label: c.label,
        ...(c.subtitle ? { subtitle: c.subtitle } : {}),
        ...(c.url ? { url: c.url } : {}),
        ...(c.content_preview ? { content_preview: c.content_preview } : {}),
        ...(c.meta ? { meta: c.meta as Record<string, unknown> } : {}),
        pinned: Boolean(c.pinned),
      })),
      ...unpinnedHistory.map((u) => ({
        kind: u.kind,
        ref_id: u.ref_id ?? u.id,
        label: u.label,
        pinned: false,
        unpin: true,
      })),
    ];
    const hasMountedExam = contextAttachments.some(
      (c) => c.kind === "exam" || c.kind === "exam_question",
    );

    const outgoingStudyContext = buildOutgoingStudyContext(
      pendingStudyQuote,
      wantsStudySplit,
      loadedStudyNote,
      studySectionParam,
    );
    const outgoingQuestionPeekContext =
      wantsQuestionPeek && loadedQuestionPeek?.short_code
        ? {
            short_code: loadedQuestionPeek.short_code,
            title: loadedQuestionPeek.title,
          }
        : undefined;

    const inlineParsed = extractSlashSkillsFromText(raw, availableSkills);
    const { kept: mergedSkills } = normalizeCompatibleSkills([
      ...activeSkills,
      ...inlineParsed.skills,
    ]);
    const primarySkill = mergedSkills[0] ?? null;

    if (primarySkill) {
      const mergedParamsMap: Record<string, Record<string, string>> = {};
      for (const sk of mergedSkills) {
        mergedParamsMap[sk.id] = skillParamsById[sk.id] ?? {
          ...getDefaultSkillParams(sk),
          ...(inlineParsed.skillParamsById[sk.id] ?? {}),
        };
      }
      const userBody = inlineParsed.skills.length > 0 ? inlineParsed.cleanedText : raw;
      const effectiveContent =
        userBody || (english ? primarySkill.defaultPromptEn : primarySkill.defaultPromptZh);
      const coordinatedRole = resolveCoordinatedSkillRole(mergedSkills, primarySkill.defaultRole);
      if (
        await sendMessage(effectiveContent, coordinatedRole, {
          fromComposer: true,
          actionOverride: primarySkill.defaultAction,
          modelId: selectedModel?.id,
          activeSkill: primarySkill.id,
          activeSkills: mergedSkills.map((s) => s.id),
          skillParams: mergedParamsMap[primarySkill.id],
          skillParamsMap: mergedParamsMap,
          authorizedFolder: pendingFolderPayload ?? undefined,
          contextAttachments: outgoingContexts.length > 0 ? outgoingContexts : undefined,
          viewportExamId: activeReportId,
          reviewMode: activeReportId || hasMountedExam ? reviewMode : undefined,
          studyContext: outgoingStudyContext,
          questionPeekContext: outgoingQuestionPeekContext,
        })
      ) {
        setPalette(false);
        setPendingStudyQuote(null);
        clearSkillsAfterSend();
        clearPendingFolderAfterSend();
        clearEphemeralContextsAfterSend();
      }
      return;
    }
    const effectiveRaw = resolveEmptyComposerFallbackPrompt(
      raw,
      english,
      pendingStudyQuote,
      authorizedFolder,
      contextAttachments,
    );
    const parsed = parsePrompt(effectiveRaw, selectedRole);
    const isExplicitCoachReset = /^\/coach(?:\s|$)/i.test(effectiveRaw.trim());
    if (parsed.kind === "select") {
      showRole(parsed.role);
      if (
        parsed.role === "coach" &&
        sessionId &&
        session?.active_mode &&
        session.active_mode !== "free"
      ) {
        if (session.active_mode === "mock") {
          try {
            track("mock.abandon", undefined, { reason: "role_switch" });
          } catch {
            /* best-effort */
          }
        }
        await perform(async () => {
          await api.patch(sessionPath(sessionId), { active_mode: "free" });
          await moveTo(sessionId);
        });
      }
      put("");
      setPalette(false);
      removeQuery("palette");
      return;
    }
    if (
      isExplicitCoachReset &&
      sessionId &&
      session?.active_mode &&
      session.active_mode !== "free"
    ) {
      if (session.active_mode === "mock") {
        try {
          track("mock.abandon", undefined, { reason: "coach_reset" });
        } catch {
          /* best-effort */
        }
      }
      await api.patch(sessionPath(sessionId), { active_mode: "free" }).catch(() => {});
    }
    const lastCompleted = [...messages]
      .reverse()
      .find((m) => m.role === "assistant" && m.status === "completed");
    if (lastCompleted?.created_at) {
      const ageMs = Date.now() - Date.parse(lastCompleted.created_at);
      if (Number.isFinite(ageMs) && ageMs >= 0 && ageMs <= 30_000) {
        try {
          track("chat.quick_reask", undefined, { age_ms: Math.round(ageMs) });
        } catch {
          /* best-effort */
        }
      }
    }
    if (
      !activeReportId &&
      /(?:复盘|讲讲|分析|看看).{0,8}(?:考试|试卷|错题|测验)|(?:这次|上次|刚才|刚考完).{0,6}(?:考试|测验)/i.test(
        parsed.content,
      )
    ) {
      trackUnlinkedExamReview(sessionId, Boolean(session?.exam_reports?.length));
    }
    const explicitSlashRole = /^\/[a-z]+(?:\s+|$)/i.test(effectiveRaw.trim());
    const stickyRole =
      !selectedRole &&
      !roleClearedRef.current &&
      !activeReportId &&
      !outgoingStudyContext?.action &&
      !explicitSlashRole &&
      !isExplicitCoachReset &&
      !parsed.intent &&
      parsed.role === "coach" &&
      lastCompleted?.agent_role === "resume"
        ? "resume"
        : parsed.role;
    if (
      await sendMessage(parsed.content, stickyRole, {
        fromComposer: true,
        modelId: selectedModel?.id,
        authorizedFolder: pendingFolderPayload ?? undefined,
        contextAttachments: outgoingContexts.length > 0 ? outgoingContexts : undefined,
        viewportExamId: activeReportId,
        reviewMode: activeReportId || hasMountedExam ? reviewMode : undefined,
        studyContext: outgoingStudyContext,
        questionPeekContext: outgoingQuestionPeekContext,
      })
    ) {
      setPalette(false);
      setPendingStudyQuote(null);
      clearPendingFolderAfterSend();
      clearEphemeralContextsAfterSend();
      if (parsed.intent === visiblePanel?.intent) setPanel(undefined);
    }
  }

  async function changeReply(message: Message, operation: "interrupt" | "retry") {
    if (!sessionId) return;
    liveTurn.current =
      operation === "retry"
        ? { sessionId, requestId: message.request_id, afterAttempt: message.attempt }
        : undefined;
    try {
      track(operation === "interrupt" ? "chat.stop_stream" : "chat.regenerate", undefined, {
        message_id: message.id,
      });
    } catch {
      /* best-effort */
    }
    await perform(async () => {
      const retryModelId =
        operation === "retry" ? requestModelId(selectedModel?.id, message.model_id) : undefined;
      const retryPayload =
        operation === "retry"
          ? {
              ...(retryModelId ? { model_id: retryModelId } : {}),
              thinking_mode: thinkingMode,
            }
          : undefined;
      const ticket = await api.post<{
        status: string;
        assistant_message_id: number;
        attempt: number;
      }>(
        sessionPath(sessionId) +
          "/messages/" +
          message.id +
          "/" +
          operation +
          (operation === "interrupt" ? "?expected_attempt=" + message.attempt : ""),
        retryPayload,
      );
      // An interrupt is committed before the server issues this ticket. A slow
      // follow-up read should not keep the composer locked after confirmation.
      if (
        activeRef.current &&
        operation === "interrupt" &&
        ticket?.status === "interrupted" &&
        ticket.assistant_message_id === message.id &&
        ticket.attempt === message.attempt
      ) {
        applyInterruption(message.id, message.attempt);
        notifyHistory();
        void refresh().catch(() => {});
        return;
      }
      await moveTo(sessionId);
    });
  }

  const hasRecoverableUpload = Boolean(
    recoverableUploadSessionId !== null &&
      sessionId !== undefined &&
      recoverableUploadSessionId === sessionId &&
      lastUploadRef.current?.files.length,
  );

  return {
    perform,
    ensureSession,
    moveTo,
    sendTo,
    sendMessage,
    closeExamPane,
    handleAskFromExamPane,
    handleQuoteFromExamPane,
    updateWorkflow,
    start,
    send,
    changeReply,
    hasRecoverableUpload,
    retryLastFailedUpload,
    restoreLastFailedUpload,
  };
}
