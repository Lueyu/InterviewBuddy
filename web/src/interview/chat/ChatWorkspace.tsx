import { createRequestId } from "../../lib/requestId";
import { memo, useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  Link,
  useLocation,
  useNavigate,
  useNavigationType,
  useParams,
  useSearchParams,
} from "react-router-dom";
import {
  api,
  getWorkspace,
  normalizeError,
  workspaceStorageKey,
  type BackgroundTaskItem,
} from "../../api/client";
import {
  curriculumApi,
  type CloudSourcePolicyState,
  type CurriculumLessonSummary,
  type CurriculumListResponse,
  type CurriculumNoteDetail,
  type CurriculumProgressResponse,
  type StudyContextPayload,
} from "../../api/curriculum";
import { isLiveDevice } from "../../api/devices";
import type { PackSummary } from "../../api/packs";
import { useAppQuery } from "../../query/client";
import { chatHeroQuery, devicesListQuery, packsListQuery, queryKeys, STALE_TIMES } from "../../query/keys";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../../components/WorkspaceLogin";
import { TeachingLayoutComposer } from "../teaching/TeachingLayoutComposer";
import { ChatFountainPenDoodle, WarmBrushHighlight } from "../kit/ConsoleArtwork";
import { ReplyCoachActions, ReplyMoreMenu } from "./ReplyMoreMenu";
import { useIsMobile } from "../mobile/useMobileViewport";
import { setLocale, useLocale, useT } from "../../i18n";
import { useOptionalInterviewAppearance } from "../appearance";
import { setTactileSoundEnabled } from "../kit/tactileFeedback";
import { PolicyDecisionCard } from "./PolicyDecisionCard";
import { readLocalFolderSelection, requireLocalFolderRuntime } from "./authorizedFolder";
import { uploadProjectMaterial } from "../kit/safeMaterialUpload";
import { applyClientEffects, completedLiveReply, detectDirectUploadIntent, type LiveTurn } from "./clientEffects";
import { useScrollbarGutter } from "../../lib/useScrollbarGutter";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { safeCopyText } from "../kit/clipboard";
import { Icon as KitIcon } from "../kit/Icon";
import { ChatSessionHeader, titleForPrompt } from "./ChatSessionHeader";
import { ProcessTimeline } from "./ProcessTimeline";
import { UnifiedProse } from "../kit/UnifiedProse";
import { useReplyPresentation } from "./replyPresentation";
import { InlineExamTaskCard } from "../tasks/InlineExamTaskCard";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import {
  areSkillsIncompatible,
  BUILTIN_SKILLS,
  extractSlashSkillsFromText,
  FEATURED_EMPTY_SKILLS,
  getBuiltinSkill,
  getDefaultSkillParams,
  matchPressureIntent,
  mergeCoreAndPackSkills,
  normalizeCompatibleSkills,
  packSkillToBuiltinSpec,
  resolveCoordinatedSkillRole,
  resolveSkillAlias,
  toggleCompatibleSkills,
  type BuiltinSkillSpec,
} from "./builtinSkills";
import Composer, { type ComposerMode } from "./Composer";
import ContextInspector, { type InspectorTab } from "./ContextInspector";
import {
  BenchmarkCard,
  HistoryCard,
  LibraryInventoryCard,
  PlanCard,
  ProjectCard,
  QuestionSearchCard,
  ReportCard,
} from "./DataCards";
import { InlinePressureCard } from "./InlinePressureCard";
import { InlineReferenceCard, isQuestionLinkedReply } from "./InlineReferenceCard";
import { CoachRetakeCard } from "./CoachRetakeCard";
import { useDialogFocusTrap } from "../kit/useDialogFocusTrap";
import { DebriefPanel } from "./DebriefPanel";
import { ProjectImportCard } from "./ProjectImportCard";
import { CitationSourceItem } from "./CitationSourceItem";
import { GrillProgressBar } from "./GrillProgressBar";
import { JdCard, MaterialCard, SaveNote, useSessionNoteJobs } from "./MaterialCards";
import { MemoryWritePill } from "./MemoryWritePill";
import { SessionInterviewChecklistBar } from "./SessionInterviewChecklistBar";
import { InChatBankCommitCard } from "./InChatBankCommitCard";
import { mockInterviewProgress } from "./mockInterview";
import MockInterviewGuide from "./MockInterviewGuide";
import { SkillIcon } from "./SkillLauncherPopover";
import {
  chatUrl,
  errorText,
  examConfigUrl,
  examTopic,
  materialText,
  parsePrompt,
  positiveId,
  requestedWorkflow,
  roles,
  workflowCommand,
  workflows,
  type ActiveExamFocus,
  type AuthorizedFolderMeta,
  type AuthorizedFolderPayload,
  type ClientEffect,
  type ContextAttachment,
  type ExamReviewMode,
  type ImportStagingItem,
  type ImportStagingState,
  type Intent,
  type InterviewerPressure,
  type Message,
  type MockPurpose,
  type ModelOption,
  type Role,
  type Session,
  type ThinkingMode,
  type Workflow,
  type WorkflowOperation,
  type WorkflowRun,
  replyProgress,
} from "./model";
import { PracticeCard } from "./PracticeCards";
import { ConditionalWorkflowBanner } from "./ConditionalWorkflowBanner";
import { MessageFeedbackBar } from "./MessageFeedbackBar";
import { setLastActiveTraceId } from "../../api/feedback";
import { ExamReviewPane, type ExamReviewAskPayload } from "../exam/ExamReviewPane";
import {
  loadSavedChatSplitRatio,
  SplitResizeHandle,
} from "../study-pane/SplitResizeHandle";
import type { StudyPaneAskRequest } from "../study-pane/StudyCurriculumReader";
import type { SrsFilterScope } from "../study-pane/StudySrsPanel";
import { StudySplitPane, type StudyPaneTab } from "../study-pane/StudySplitPane";
import { HoldToTalkButton } from "../voice/HoldToTalkButton";
import { useSentenceTts } from "../voice/useSentenceTts";
import { VoiceCallPod } from "../voice/VoiceCallPod";
import "../voice/voice.css";
import {
  trackReportChatBounce,
  trackReportQuestionAsk,
  trackUnlinkedExamReview,
} from "../uxTelemetry";
import { track } from "../../telemetry";
import { Card } from "./ui";
import { notifyHistory, sessionPath, sessionsPath, useConversation } from "./useConversation";
import "./chat.css";

type ExamConfig = (options: {
  sessionId?: number;
  topic?: string;
  onDismiss?: () => void;
  onLiveExamStarted?: (task: BackgroundTaskItem) => void;
}) => ReactNode;
type Props = { renderExamConfig?: ExamConfig };
type Panel = { intent: Intent | "project"; topic?: string; focus?: number };
type Question = { id: number; title: string };

interface HeroStageSummary {
  loaded: boolean;
  targetRole: string;
  targetLevel: string;
  hasProjects: boolean;
  hasJd: boolean;
  hasHistory: boolean;
  evidenceTotal: number;
  todayTask: { id: number; title: string; est_minutes?: number } | null;
  topGap: { name: string; level: number | null; target_level: number | null } | null;
}

const roleActions: Record<Role, Panel["intent"]> = {
  interviewer: "practice",
  exam: "exam",
  coach: "plan",
  analyst: "benchmark",
  resume: "project",
  collect: "import",
};

const enMockStageNames = [
  "Preparation",
  "Introduction",
  "Technical",
  "System design",
  "Behavioral",
  "Review",
];

function restore(key: string) {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function remember(key: string, value: string) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    /* Private windows may prevent storage. */
  }
}

function readPressure(key: string): InterviewerPressure {
  const saved = restore(key);
  if (saved === "gentle" || saved === "realistic" || saved === "stress") return saved;
  return "realistic";
}

function attachmentLabel(file: { kind?: string; mode?: string }, english: boolean) {
  if (file.mode === "vision") return english ? "Vision" : "视觉识别";
  if (file.mode === "ocr" || file.mode === "ocr_fallback") return "OCR";
  if (file.mode === "vision_partial") return english ? "Partial" : "部分识别";
  if (["failed", "vision_failed", "vision_skipped"].includes(file.mode ?? "")) {
    return english ? "Read failed" : "识别失败";
  }
  if (file.kind === "image") return english ? "Image" : "图片";
  return english ? "Document" : "文档";
}

function formatTrustDuration(ms?: number): string | null {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return null;
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

function studyAction(role: Role, content: string, questionId?: number) {
  if (questionId) return "critique";
  if (role === "interviewer") return "interview";
  if (role === "resume" && /\bJD\b|岗位|职位/i.test(content)) return "jd";
  if (role === "resume") return "project";
  return "explain";
}

const POST_PROSE_BLOCK_TYPES = new Set([
  "micro_check",
  "interview_playbook",
  "interactive_lab",
  "demo",
]);

function AnswerQuestion({
  question,
  submit,
  disabled,
}: {
  question: Question;
  submit: (answer: string) => Promise<boolean>;
  disabled: boolean;
}) {
  const t = useT();
  const [answer, setAnswer] = useState("");
  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!answer.trim() || disabled) return;
    if (await submit(answer.trim())) setAnswer("");
  }
  return (
    <div className="ia-chat-output">
      <p>{t("interview.answer.hint")}</p>
      <Card title={t("interview.answer.title")}>
        <p className="ia-chat-question">{question.title}</p>
        <form className="ia-chat-form" onSubmit={(event) => void onSubmit(event)}>
          <label>
            {t("interview.answer.mine")}
            <textarea
              value={answer}
              rows={4}
              maxLength={6000}
              onChange={(event) => setAnswer(event.target.value)}
            />
          </label>
          <button className="ia-chat-primary" disabled={disabled || !answer.trim()}>
            {t("interview.answer.submit")}
          </button>
        </form>
      </Card>
    </div>
  );
}

function Conversation({
  sessionId,
  invalidId,
  liveTurn,
  renderExamConfig,
}: Props & { sessionId?: number; invalidId: boolean; liveTurn: { current: LiveTurn | undefined } }) {
  const t = useT();
  const locale = useLocale();
  const workspaceSession = useWorkspaceSession();
  const { isDeveloper, switchWorkspace, refreshSession } = workspaceSession;
  const appearanceCtx = useOptionalInterviewAppearance();
  const setThemePreference = appearanceCtx?.setPreference;
  const canInspectPrompt = canInspectPromptDiagnostics(workspaceSession);
  const english = locale === "en";
  const isMobileViewport = useIsMobile();
  const label = (zh: string, en: string) => (english ? en : zh);
  const navigate = useNavigate();
  const { key: locationKey } = useLocation();
  const navigationType = useNavigationType();
  const [params, setParams] = useSearchParams();
  const {
    session,
    generating,
    messages,
    error: readError,
    errorDetail: readErrorDetail,
    refresh,
    applyWorkflow,
    applyInterruption,
  } = useConversation(sessionId);
  const presentMessage = useReplyPresentation(session?.messages, english);
  const noteJobs = useSessionNoteJobs(session?.id === sessionId ? sessionId : undefined);

  const [githubConnectedNotice, setGithubConnectedNotice] = useState(false);
  const retestTaskId = positiveId(params.get("retest_task_id") ?? undefined);
  const [retestTaskMeta, setRetestTaskMeta] = useState<{
    id: number;
    title?: string;
    due_date?: string | null;
    status?: string;
  } | null>(null);
  const [retestLaunching, setRetestLaunching] = useState(false);
  const [retestError, setRetestError] = useState<string | null>(null);

  useEffect(() => {
    if (!retestTaskId) {
      setRetestTaskMeta(null);
      setRetestError(null);
      return;
    }
    let cancelled = false;
    setRetestError(null);
    void api
      .get<{ id?: number; title?: string; due_date?: string | null; status?: string }>(
        `/learning/tasks/${retestTaskId}`,
      )
      .then((res) => {
        if (!cancelled && res) {
          setRetestTaskMeta({
            id: res.id ?? retestTaskId,
            title: res.title,
            due_date: res.due_date ?? null,
            status: res.status,
          });
        }
      })
      .catch(() => {
        if (!cancelled) {
          setRetestTaskMeta({ id: retestTaskId });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [retestTaskId]);

  async function handleLaunchBoundRetest() {
    if (!retestTaskId || retestLaunching) return;
    setRetestLaunching(true);
    setRetestError(null);
    try {
      const res = await api.post<{ exam_id?: number; attempt_id?: number; id?: number }>(
        `/learning/tasks/${retestTaskId}/retest`,
        {},
      );
      const targetExamId = res?.exam_id ?? res?.attempt_id ?? res?.id;
      if (!targetExamId) {
        throw new Error(
          label(
            "未返回有效的复测场次编号，请稍后重试。",
            "Server did not return a valid retest attempt ID.",
          ),
        );
      }
      navigate(`/exam/${targetExamId}`);
    } catch (err) {
      const msg =
        normalizeError(err).message ||
        label("无法启动复测，请确认复测是否已到期。", "Could not start retest. Check if it is due.");
      setRetestError(msg);
    } finally {
      setRetestLaunching(false);
    }
  }

  useEffect(() => {
    if (params.get("github_connected") === "1") {
      setGithubConnectedNotice(true);
      window.dispatchEvent(new Event("interview-context-changed"));
      const next = new URLSearchParams(params);
      next.delete("github_connected");
      setParams(next, { replace: true });
    }
  }, [params, setParams]);

  function dispatchChatClientEffects(effects: ClientEffect[] | null | undefined, dedupKey?: string) {
    applyClientEffects(
      effects,
      {
        setTheme: setThemePreference,
        setLocale,
        setTactileSound: setTactileSoundEnabled,
        setInterviewerPressure: (mode, interrupt) => {
          updatePressure(mode);
          if (typeof interrupt === "boolean") updateInterruptEnabled(interrupt);
        },
        switchWorkspace,
        refreshSession: () => {
          void refreshSession?.();
          void refresh().catch(() => {});
        },
        navigate: (target, hl) => {
          navigate(target);
          if (hl) {
            setTimeout(() => {
              applyClientEffects([{ type: "highlight", target: hl }], {}, `nav-hl:${target}:${hl}:${Date.now()}`);
            }, 180);
          }
        },
      },
      dedupKey,
    );
  }

  useEffect(() => {
    const reply = completedLiveReply(liveTurn.current, sessionId, messages);
    if (!reply) return;
    liveTurn.current = undefined;
    if (reply.client_effects?.length) dispatchChatClientEffects(reply.client_effects, `msg:${reply.id}:${reply.attempt}`);
  }, [liveTurn, messages, sessionId]);

  useEffect(() => {
    const latest = [...messages].reverse().find((message) => message.role === "assistant");
    const trace = latest?.trace;
    setLastActiveTraceId(
      trace?.otel_trace_id ??
      (typeof trace?.correlation_id === "string" ? trace.correlation_id : null) ??
      trace?.trace_short_code,
    );
    return () => setLastActiveTraceId(null);
  }, [messages, sessionId]);

  const run = session?.context.interview_workflow;
  const mockState = run?.id === "mock" ? mockInterviewProgress(run, messages) : undefined;
  const liveMockConditional =
    session?.conditional_workflow &&
    session.conditional_workflow.mode === "mock_adaptive" &&
    "step" in session.conditional_workflow &&
    session.conditional_workflow.step === run?.current
      ? session.conditional_workflow
      : undefined;
  const mockCanReanswerSameStage = Boolean(
    mockState?.phase === "ready" &&
      liveMockConditional &&
      "allow_same_stage_reanswer" in liveMockConditional &&
      liveMockConditional.allow_same_stage_reanswer,
  );
  const isMockAnswerActive = Boolean(
    run?.id === "mock" &&
      run.status === "running" &&
      (mockState?.phase === "answer" || mockCanReanswerSameStage),
  );

  const externalTopic = params.get("topic")?.trim().slice(0, 500);
  // A library handoff is an editable draft. Keep unsent free-form chat and mock answers separate.
  const draftTopic = !sessionId && !params.has("prompt") && !params.has("new") ? externalTopic : undefined;
  const chatDraftKey = workspaceStorageKey("ia-chat-draft:" + (sessionId ?? (draftTopic ? "topic:" + draftTopic : "new")));
  const activeDraftKey =
    isMockAnswerActive && run
      ? workspaceStorageKey(
          `mock-draft:${sessionId}:${run.run_id}:${run.current}:${run.step_revision}`,
        )
      : chatDraftKey;

  const pressureStorageKey = workspaceStorageKey("cp-interviewer-pressure");
  const interruptStorageKey = workspaceStorageKey("cp-interviewer-interrupt");
  const thinkingStorageKey = workspaceStorageKey("cp-study-thinking-mode");

  const [thinkingMode, setThinkingModeState] = useState<ThinkingMode>(() => {
    try {
      const saved = typeof localStorage !== "undefined" ? localStorage.getItem(thinkingStorageKey) : null;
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
      const saved = typeof localStorage !== "undefined" ? localStorage.getItem(thinkingStorageKey) : null;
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
    } catch { /* ignore private storage errors */ }
  }

  const [input, setInput] = useState(() => restore(activeDraftKey) || draftTopic || "");
  const currentInput = useRef(input);
  currentInput.current = input;
  const [selectedRole, setLocalRole] = useState<Role | null>(null);
  const [activeSkills, setActiveSkills] = useState<BuiltinSkillSpec[]>([]);
  const [skillParamsById, setSkillParamsById] = useState<Record<string, Record<string, string>>>({});
  const packsQuery = useAppQuery(packsListQuery());
  const chatOnboardQuery = useAppQuery({
    queryKey: queryKeys.onboardingState(),
    queryFn: ({ signal }) =>
      api.get<{ workspace?: { pack_id?: string | null; industry_key?: string | null } }>(
        "/onboarding/state",
        signal,
      ),
    staleTime: STALE_TIMES.meta,
  });
  const heroQuery = useAppQuery({
    ...chatHeroQuery(),
    enabled: !sessionId,
  });

  const packCatalog: PackSummary[] = useMemo(
    () => (Array.isArray(packsQuery.data?.packs) ? packsQuery.data.packs : []),
    [packsQuery.data],
  );
  const defaultPackId = packsQuery.data?.default_pack_id || "ai-engineering";
  const heroWs = heroQuery.data?.dash?.workspace;
  const onboardWs = chatOnboardQuery.data?.workspace;
  const workspacePackHint: { packId?: string; industryKey?: string } = {
    packId: (heroWs?.pack_id ?? onboardWs?.pack_id ?? undefined) || undefined,
    industryKey: (heroWs?.industry_key ?? onboardWs?.industry_key ?? undefined) || undefined,
  };
  const activeSkill = activeSkills[0] ?? null;

  const sessionPackIdRaw = (session?.context as Record<string, unknown> | undefined)?.pinned_pack_id;
  const sessionPackId = typeof sessionPackIdRaw === "string" && sessionPackIdRaw ? sessionPackIdRaw : undefined;
  const activePackHint = sessionPackId ?? workspacePackHint.packId;
  const activeIndustryHint = workspacePackHint.industryKey;
  const activePack =
    packCatalog.find((p) => (activePackHint ? p.id === activePackHint : false)) ??
    packCatalog.find(
      (p) =>
        Boolean(activeIndustryHint) &&
        (p.industry_key === activeIndustryHint || p.legacy_industry_aliases.includes(activeIndustryHint ?? "")),
    ) ??
    packCatalog.find((p) => p.id === defaultPackId) ??
    packCatalog.find((p) => p.is_default) ??
    packCatalog[0] ??
    null;
  const availableSkills = mergeCoreAndPackSkills(
    BUILTIN_SKILLS,
    (activePack?.skills ?? []).map((ps) => packSkillToBuiltinSpec({ ...ps, pack_id: activePack?.id })),
  );
  const [authorizedFolder, setAuthorizedFolder] = useState<AuthorizedFolderMeta | null>(null);
  const [pendingFolderPayload, setPendingFolderPayload] = useState<AuthorizedFolderPayload | null>(null);
  const [folderAuthorizing, setFolderAuthorizing] = useState(false);
  const folderRequest = useRef(0);
  const [contextAttachments, setContextAttachments] = useState<ContextAttachment[]>([]);
  const [unpinnedHistory, setUnpinnedHistory] = useState<ContextAttachment[]>([]);
  const lastMessage = messages[messages.length - 1];
  const previousReplyModel = lastMessage?.status === "interrupted" || lastMessage?.status === "failed"
    ? lastMessage.model_id?.trim() : undefined;
  const sessionModelId = session?.id === sessionId
    ? session?.context?.active_model_id?.trim() || previousReplyModel : undefined;
  // The catalogue can load before history. Its initial default must not
  // override a different model when the session arrives.
  const [modelChoice, setModelChoice] = useState<{ history?: string; model: ModelOption | null }>();
  const selectedModel = modelChoice?.history === sessionModelId ? modelChoice?.model ?? null : null;

  function requestModelId(choice?: string, previous?: string | null) {
    if (choice) return choice;
    const history = previous?.trim() || sessionModelId;
    if (history && !/^(?:local|edge)::/.test(history)) {
      throw new Error(label(
        "请在输入框旁确认这次对话使用的模型，再试一次。",
        "Confirm the model next to the message box, then try again.",
      ));
    }
    return history;
  }
  const heroStage: HeroStageSummary = useMemo(() => {
    const raw = heroQuery.data;
    if (!raw) {
      return {
        loaded: false,
        targetRole: "",
        targetLevel: "",
        hasProjects: false,
        hasJd: false,
        hasHistory: false,
        evidenceTotal: 0,
        todayTask: null,
        topGap: null,
      };
    }
    const dash = raw.dash;
    const domains = Array.isArray(dash?.domains) ? dash.domains : [];
    const belowTarget = domains
      .filter(
        (d) =>
          d.status === "BELOW_TARGET" ||
          (typeof d.level === "number" &&
            typeof d.target_level === "number" &&
            d.level < d.target_level),
      )
      .sort(
        (a, b) =>
          ((b.target_level ?? 0) - (b.level ?? 0)) - ((a.target_level ?? 0) - (a.level ?? 0)),
      );
    const firstTask =
      Array.isArray(dash?.today_tasks) && dash.today_tasks.length > 0 ? dash.today_tasks[0] : null;
    const topGapRaw = belowTarget[0] ?? null;
    const targetRole = (dash?.workspace?.target_role || "").trim();
    const targetLevel = (dash?.workspace?.target_level || "").trim();
    return {
      loaded: true,
      targetRole,
      targetLevel,
      hasProjects: raw.projectsCount > 0,
      hasJd: Boolean(targetRole || domains.length > 0),
      hasHistory: raw.sessionsCount > 0,
      evidenceTotal: dash?.stats?.evidence_total ?? 0,
      todayTask: firstTask,
      topGap: topGapRaw?.name
        ? {
            name: topGapRaw.name,
            level: topGapRaw.level ?? null,
            target_level: topGapRaw.target_level ?? null,
          }
        : null,
    };
  }, [heroQuery.data]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [palette, setPalette] = useState(params.get("palette") === "1");
  const [inspectorOpen, setInspectorOpen] = useState(
    () => canInspectPrompt && (params.get("memory") === "1" || params.get("inspector") === "1"),
  );
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("prompt");
  const [inspectedMessageId, setInspectedMessageId] = useState<number>();
  const [pressure, setPressure] = useState<InterviewerPressure>(() =>
    readPressure(pressureStorageKey),
  );
  const [interruptEnabled, setInterruptEnabled] = useState(
    () => restore(interruptStorageKey) === "1",
  );
  const [mockPressureWidgetOpen, setMockPressureWidgetOpen] = useState(false);
  const [mockIntroOpen, setMockIntroOpen] = useState(false);
  const [panel, setPanel] = useState<Panel>();
  const [question, setQuestion] = useState<Question>();
  const [replaceWorkflow, setReplaceWorkflow] = useState<Workflow>();
  const [benchmarkRevision, setBenchmarkRevision] = useState(0);
  const [hiddenReports, setHiddenReports] = useState<number[]>([]);
  const [copiedMessageId, setCopiedMessageId] = useState<number | null>(null);
  const [copyFailedMessageId, setCopyFailedMessageId] = useState<number | null>(null);
  const [pendingFiles, setPendingFiles] = useState<File[]>([]);
  const [stagingOverride, setStagingOverride] = useState<ImportStagingState | undefined>(undefined);
  const [commitCardOpen, setCommitCardOpen] = useState(false);
  const [uploadingImport, setUploadingImport] = useState(false);
  const [reviewMode, setReviewMode] = useState<ExamReviewMode>("direct");
  const [activeExamFocus, setActiveExamFocus] = useState<ActiveExamFocus | null>(null);
  const [boundExamTitle, setBoundExamTitle] = useState<string>("");
  const [splitDismissed, setSplitDismissed] = useState<boolean>(false);
  const [mobileSplitTab, setMobileSplitTab] = useState<"report" | "chat">(
    params.has("report") && !params.has("prompt") ? "report" : "chat",
  );
  const [mobileStudyTab, setMobileStudyTab] = useState<"chat" | "study">(
    params.has("study_note") ? "study" : "chat",
  );
  const [chatSplitRatio, setChatSplitRatio] = useState<number>(() => loadSavedChatSplitRatio());
  const [draggingStudySplit, setDraggingStudySplit] = useState(false);
  const [loadedStudyNote, setLoadedStudyNote] = useState<CurriculumNoteDetail | null>(null);
  const [pendingStudyQuote, setPendingStudyQuote] = useState<StudyPaneAskRequest | null>(null);
  const [heroCurriculum, setHeroCurriculum] = useState<CurriculumListResponse | null>(null);
  const [heroProgress, setHeroProgress] = useState<CurriculumProgressResponse | null>(null);
  const [heroProgressTick, setHeroProgressTick] = useState(0);
  const [masteryGateBusy, setMasteryGateBusy] = useState(false);
  const [cloudSourcePolicy, setCloudSourcePolicy] = useState<CloudSourcePolicyState | null>(null);
  const workspaceSplitRef = useRef<HTMLDivElement>(null);

  const activeMasteryGate = session?.context?.study_mastery ?? null;

  const devicesQuery = useAppQuery(devicesListQuery());
  const liveDeviceOnline = useMemo(
    () => (devicesQuery.data?.items ?? []).some(isLiveDevice),
    [devicesQuery.data?.items],
  );
  const repoScanAllowed = activePack?.ui_capabilities?.repo_scan !== false;
  const cloudSourceAllowed = Boolean(cloudSourcePolicy?.effective_allowed);

  const rawStudyNoteParam = params.get("study_note");
  const studyNoteParamId = positiveId(rawStudyNoteParam ?? undefined) ?? null;
  const studySectionParam = params.get("section") || null;
  const rawStudyTabParam = params.get("tab");
  const studyTabParam: StudyPaneTab =
    rawStudyTabParam === "notes" || rawStudyTabParam === "srs" ? rawStudyTabParam : "read";
  const rawSrsFilterParam = params.get("srs_filter");
  const studySrsFilterParam: SrsFilterScope =
    rawSrsFilterParam === "due" || rawSrsFilterParam === "weak" ? rawSrsFilterParam : "lesson";
  const wantsStudySplit = params.has("study_note");

  useEffect(() => {
    let cancelled = false;
    const refreshPolicy = () => {
      curriculumApi
        .getCloudSourcePolicy()
        .then((res) => {
          if (!cancelled) setCloudSourcePolicy(res);
        })
        .catch(() => {});
    };
    refreshPolicy();
    window.addEventListener("interview-context-changed", refreshPolicy);
    return () => {
      cancelled = true;
      window.removeEventListener("interview-context-changed", refreshPolicy);
    };
  }, []);
  const [voiceCallOpen, setVoiceCallOpen] = useState<boolean>(false);
  const [voiceMockDuration, setVoiceMockDuration] = useState<number>(30);
  const [debriefOpen, setDebriefOpen] = useState(false);
  const debriefCard = useRef<HTMLDivElement>(null);
  const debriefTrigger = useRef<HTMLButtonElement>(null);
  useDialogFocusTrap({
    open: debriefOpen, containerRef: debriefCard, fallbackRestoreRef: debriefTrigger,
    onClose: () => setDebriefOpen(false),
  });
  const [manualRetakeMsgId, setManualRetakeMsgId] = useState<number | null>(null);
  const [coachFeedbackMuted, setCoachFeedbackMuted] = useState<boolean>(false);
  const [audioMessageId, setAudioMessageId] = useState<number | null>(null);
  const chatTts = useSentenceTts({ speed: pressure === "stress" ? 1.12 : 1.0 });
  const speakingMessageId = chatTts.state.active ? audioMessageId : null;
  const stopSpeech = chatTts.bargeInStop;
  useEffect(() => {
    stopSpeech();
    setAudioMessageId(null);
  }, [sessionId, locale, stopSpeech]);

  const {
    tasks: allWorkspaceTasks,
    chatTaskBindings,
    bindTaskToChat,
    setTaskCompactInChat,
    rebindUnscopedTasks,
    openDrawer: openTaskCenter,
  } = useTaskCenter();
  const currentSessionKey = sessionId != null ? String(sessionId) : "new";
  const sessionTasks = allWorkspaceTasks.filter(
    (task) =>
      task.source === "background_task" && task.kind === "ai_live_exam" &&
      (chatTaskBindings[task.id]?.sessionKey === currentSessionKey ||
        (sessionId != null && task.origin_session_id === sessionId)),
  );
  const activeSessionExamTasks = sessionTasks.filter(
    (task) => task.status === "queued" || task.status === "running",
  );
  const hasActiveExamTask = activeSessionExamTasks.length > 0;
  const activeHandoffTasks = activeSessionExamTasks.filter((task) =>
    Boolean(chatTaskBindings[task.id]?.handoffNotice),
  );

  const active = useRef(true);
  const inFlight = useRef(false);
  const createdSession = useRef<number>();
  const pendingSend = useRef<{ signature: string; requestId: string }>();
  const mainRef = useRef<HTMLDivElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  useScrollbarGutter(mainRef, scroll);
  const composerTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const composerFileInputRef = useRef<HTMLInputElement | null>(null);
  const stickToEnd = useRef(true);
  const prevDraftKeyRef = useRef(activeDraftKey);
  const activeDraftKeyRef = useRef(activeDraftKey);
  activeDraftKeyRef.current = activeDraftKey;
  const appliedPressureMsgsRef = useRef<Set<number>>(new Set());
  const hydratedPinnedSessionRef = useRef<number | undefined>(undefined);

  const latest = [...messages]
    .reverse()
    .find((message) => message.role === "assistant" && message.status === "completed");
  const inspectedMessage =
    (inspectedMessageId != null
      ? messages.find((message) => message.id === inspectedMessageId)
      : undefined) ?? latest;

  const report = positiveId(params.get("report"));
  const activeReportId =
    report ??
    (!splitDismissed && session?.context.active_exam_id
      ? positiveId(String(session.context.active_exam_id))
      : undefined);
  const reports = [
    ...new Set([...(report ? [report] : []), ...(session?.exam_reports ?? [])]),
  ].filter((id) => !hiddenReports.includes(id) && id !== activeReportId);
  const externalPrompt = params.get("prompt")?.trim().slice(0, 4000);
  const promptNeedsModel = Boolean(externalPrompt && sessionModelId && !selectedModel);
  const externalFocusOrder = positiveId(params.get("focus"));
  const externalRubricCriterion = params.get("rubric")?.trim().slice(0, 200) || null;
  const externalSkill = params.get("skill");
  const linkedWorkflow = workflows.find((item) => item.id === externalSkill);
  const externalQuestion = positiveId(params.get("question"));
  const queryPanel: Panel | undefined = params.get("kind") === "jd" ? { intent: "jd" } : undefined;
  const visiblePanel = panel ?? queryPanel;
  const unavailable = invalidId || (!!sessionId && (!session || session.status !== "active"));

  const consumedPromptRef = useRef<string>("");
  const syncedExamBindRef = useRef<string>("");
  const reportArrivedAtRef = useRef<number | null>(null);
  const sentTurnSinceReportRef = useRef<boolean>(false);

  const hasMockRun = run?.id === "mock";
  const hasActiveMockRun = hasMockRun && run.status !== "completed";
  const showMockIntro =
    (!run || run.status === "completed") && (linkedWorkflow?.id === "mock" || mockIntroOpen);
  const isPracticePanel =
    visiblePanel?.intent === "practice" ||
    visiblePanel?.intent === "quiz" ||
    visiblePanel?.intent === "questions" ||
    visiblePanel?.intent === "exam" ||
    selectedRole === "exam";
  const composerMode: ComposerMode =
    isMockAnswerActive || showMockIntro || (hasActiveMockRun && !isPracticePanel)
      ? "mock"
      : isPracticePanel
        ? "practice"
        : "chat";

  // Sync draft when switching between normal chat and per-step mock answer draft
  useEffect(() => {
    if (prevDraftKeyRef.current !== activeDraftKey) {
      prevDraftKeyRef.current = activeDraftKey;
      setInput(restore(activeDraftKey) || draftTopic || "");
    }
  }, [activeDraftKey, draftTopic]);

  // Sync inspector open state with InterviewShell topbar button
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.dispatchEvent !== "function") return;
    window.dispatchEvent(
      new CustomEvent("interview-prompt-inspector-state", { detail: { open: inspectorOpen } }),
    );
  }, [inspectorOpen]);

  useEffect(() => {
    active.current = true;
    const openPromptInspector = () => {
      if (!canInspectPrompt) {
        navigate("/library/memory");
        return;
      }
      setInspectorTab("prompt");
      setInspectorOpen(true);
    };
    const togglePromptInspector = () => {
      if (!canInspectPrompt) return;
      setInspectorTab("prompt");
      setInspectorOpen((cur) => !cur);
    };
    window.addEventListener("interview-memory-open", openPromptInspector);
    window.addEventListener("interview-prompt-inspector-toggle", togglePromptInspector);
    return () => {
      active.current = false;
      window.removeEventListener("interview-memory-open", openPromptInspector);
      window.removeEventListener("interview-prompt-inspector-toggle", togglePromptInspector);
      window.dispatchEvent(
        new CustomEvent("interview-prompt-inspector-state", { detail: { open: false } }),
      );
    };
  }, [canInspectPrompt, navigate]);

  // Hydrate pinned context attachments from session context
  useEffect(() => {
    if (!session?.id || hydratedPinnedSessionRef.current === session.id) return;
    hydratedPinnedSessionRef.current = session.id;
    setCoachFeedbackMuted(session.context?.coach_feedback === "off");
    const pinned = session.context?.pinned_contexts ?? [];
    if (pinned.length > 0) {
      setContextAttachments(
        pinned.map((item, idx) => ({
          ...item,
          id: item.kind === "project" && item.ref_id != null
            ? `project-${item.ref_id}`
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

  const activeStaging = stagingOverride ?? session?.context?.interview_import;

  useEffect(() => {
    setStagingOverride(undefined);
    folderRequest.current++;
    setFolderAuthorizing(false);
    setPendingFiles([]);
    setCommitCardOpen(false);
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

  useEffect(() => {
    if (session?.context?.interview_import) {
      setStagingOverride(undefined);
      if (session.context.interview_import.show_commit_card) {
        setCommitCardOpen(true);
      }
    }
  }, [session?.context?.interview_import]);

  const explicitNew = !sessionId && params.get("new") === "1";
  useEffect(() => {
    if (!explicitNew || navigationType !== "PUSH") return;
    setInput("");
    remember(chatDraftKey, "");
    setLocalRole(null);
    setActiveSkills([]);
    setSkillParamsById({});
    setAuthorizedFolder(null);
    setPendingFolderPayload(null);
    setContextAttachments([]);
    setUnpinnedHistory([]);
    setPanel(undefined);
    setQuestion(undefined);
    setPalette(false);
    setMockIntroOpen(false);
    setMockPressureWidgetOpen(false);
    setError(null);
    setPendingFiles([]);
    setStagingOverride(undefined);
    setCommitCardOpen(false);
    createdSession.current = undefined;
    pendingSend.current = undefined;
  }, [chatDraftKey, explicitNew, locationKey, navigationType]);

  const queryMemory = params.get("memory") === "1" || params.get("inspector") === "1";
  const queryPalette = params.get("palette") === "1";
  useEffect(() => {
    if (!queryMemory) return;
    if (!canInspectPrompt) {
      if (params.get("memory") === "1") {
        navigate("/library/memory", { replace: true });
      }
      setInspectorOpen(false);
      return;
    }
    setInspectorTab("prompt");
    setInspectorOpen(true);
  }, [queryMemory, canInspectPrompt, navigate, params]);
  useEffect(() => {
    if (queryPalette) setPalette(true);
  }, [queryPalette]);

  useEffect(() => {
    if (!externalQuestion) return;
    let current = true;
    void api
      .get<Question>(sessionsPath + "/question/" + externalQuestion)
      .then((found) => {
        if (current) setQuestion(found);
      })
      .catch((err) => {
        if (current) setError(normalizeError(err, errorText(err)));
      });
    return () => {
      current = false;
    };
  }, [externalQuestion]);

  // Sync active exam focus & persist active_exam_id binding on session when ?report= arrives
  useEffect(() => {
    if (!activeReportId) {
      setActiveExamFocus(null);
      return;
    }
    // A URL may arrive before its session. Don't latch an empty focus while it loads.
    if (sessionId && !session) return;
    setSplitDismissed(false);
    setActiveExamFocus((prev) => {
      if (prev && prev.examId === activeReportId) {
        return boundExamTitle && prev.examTitle !== boundExamTitle
          ? { ...prev, examTitle: boundExamTitle }
          : prev;
      }
      return {
        examId: activeReportId,
        examTitle: boundExamTitle || undefined,
        orderNo: externalFocusOrder ?? (session?.context.active_exam_id === activeReportId
          ? session.context.active_question_order ?? null : null),
        rubricCriterion: externalRubricCriterion,
      };
    });
  }, [activeReportId, boundExamTitle, externalFocusOrder, externalRubricCriterion, sessionId, session]);

  useEffect(() => {
    if (!sessionId || !report || unavailable) return;
    const key = `${sessionId}:${report}`;
    if (syncedExamBindRef.current === key) return;
    syncedExamBindRef.current = key;
    // A submitted tutoring turn already binds the exam and order atomically.
    if (externalPrompt || session?.context.active_exam_id === report) return;
    void api
      .patch(sessionPath(sessionId), {
        active_exam_id: report,
        active_question_order: externalFocusOrder ?? null,
      })
      .catch((err) => {
        if (active.current) setError(normalizeError(err));
      });
  }, [sessionId, report, externalFocusOrder, externalPrompt, session?.context.active_exam_id, unavailable]);

  // UX-RSI telemetry: detect fast bounce out of ?report= chat without engaging
  useEffect(() => {
    if (!report) return;
    reportArrivedAtRef.current = Date.now();
    sentTurnSinceReportRef.current = false;
    return () => {
      if (reportArrivedAtRef.current != null && !sentTurnSinceReportRef.current) {
        const elapsedMs = Date.now() - reportArrivedAtRef.current;
        if (elapsedMs >= 500 && elapsedMs <= 20_000) {
          trackReportChatBounce(report, elapsedMs);
        }
      }
      reportArrivedAtRef.current = null;
    };
  }, [report]);

  // A report may arrive before its model, session or draft. Check readiness after
  // each render and consume the signature before dispatch so re-renders cannot resend it.
  useEffect(() => {
    if (!externalPrompt || promptNeedsModel || unavailable || generating || busy) return;
    const sig = JSON.stringify([sessionId, report, externalFocusOrder, externalRubricCriterion, externalPrompt]);
    if (consumedPromptRef.current === sig) return;
    consumedPromptRef.current = sig;
    removeQuery("prompt", "focus", "rubric");
    setMobileSplitTab("chat");
    const targetExamId = report ?? activeReportId;
    if (targetExamId) {
      setActiveExamFocus({
        examId: targetExamId,
        examTitle: boundExamTitle || undefined,
        orderNo: externalFocusOrder ?? null,
        rubricCriterion: externalRubricCriterion,
      });
    }
    void sendMessage(externalPrompt, "coach", {
      modelId: selectedModel?.id,
      examReview: targetExamId
        ? {
            examId: targetExamId,
            examOrderNo: externalFocusOrder ?? null,
            reviewMode,
            rubricCriterion: externalRubricCriterion,
          }
        : undefined,
    }).then((accepted) => {
      if (!accepted && active.current && !isMockAnswerActive && consumedPromptRef.current === sig
        && activeDraftKeyRef.current === activeDraftKey && !currentInput.current) {
        put(externalPrompt);
      }
    });
  });

  const isMinimalEmpty =
    !sessionId &&
    !invalidId &&
    messages.length === 0 &&
    !report &&
    !wantsStudySplit &&
    !visiblePanel &&
    !showMockIntro &&
    sessionTasks.length === 0;

  useEffect(() => {
    if (!isMinimalEmpty) return;
    let cancelled = false;
    curriculumApi
      .listLessons()
      .then((res) => {
        if (!cancelled) setHeroCurriculum(res);
      })
      .catch(() => {});
    if (typeof curriculumApi.getProgress === "function") {
      curriculumApi
        .getProgress()
        .then((prog) => {
          if (!cancelled) setHeroProgress(prog);
        })
        .catch(() => {});
    }
    return () => {
      cancelled = true;
    };
  }, [heroProgressTick, isMinimalEmpty]);

  const lastReplyText = messages[messages.length - 1]?.content;
  useEffect(() => {
    const element = scroll.current;
    if (!element) return;
    if (isMinimalEmpty) {
      element.scrollTop = 0;
      stickToEnd.current = true;
    } else if (stickToEnd.current) {
      element.scrollTop = element.scrollHeight;
    }
  }, [
    isMinimalEmpty,
    messages.length,
    lastReplyText,
    visiblePanel?.intent,
    visiblePanel?.focus,
    run?.revision,
    question?.id,
    report,
  ]);

  function removeQuery(...keys: string[]) {
    if (!keys.some((key) => params.has(key))) return;
    const next = new URLSearchParams(params);
    keys.forEach((key) => next.delete(key));
    setParams(next, { replace: true });
  }

  function put(value: string) {
    setInput(value);
    remember(activeDraftKey, value);
  }

  function updatePressure(next: InterviewerPressure) {
    setPressure(next);
    remember(pressureStorageKey, next);
  }

  function updateInterruptEnabled(next: boolean) {
    setInterruptEnabled(next);
    remember(interruptStorageKey, next ? "1" : "");
  }

  function openInspector(tab: InspectorTab, messageId?: number) {
    if (!canInspectPrompt) return;
    if (messageId != null) setInspectedMessageId(messageId);
    setInspectorTab(tab);
    setInspectorOpen(true);
  }

  function closeInspector() {
    setInspectorOpen(false);
    removeQuery("memory", "inspector");
  }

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
    return () => active.current && request === folderRequest.current;
  }

  async function handleAuthorizeFolder(files: File[]) {
    const current = beginFolderRequest();
    try {
      const payload = await readLocalFolderSelection(files);
      if (!current()) return;
      if (!payload) throw new Error(label(
        "该目录内未找到可读的文本或代码文件，已跳过敏感文件与二进制文件。",
        "No readable text or code files found in this folder.",
      ));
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
        throw new Error(label("未确认文件夹授权，请刷新后重试。", "Folder access unconfirmed. Refresh and try again."));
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
        throw new Error(label("未确认撤销文件夹访问，请重试。", "Folder revocation unconfirmed. Please retry."));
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
      prev.map((item) => item.id === id ? { ...item, pinned: !item.pinned } : item),
    );
  }

  function withPressureDirective(prompt: string) {
    const styleLine = english
      ? pressure === "gentle"
        ? "[Interviewer style: Gentle guidance]"
        : pressure === "stress"
          ? "[Interviewer style: High-pressure stress follow-ups]"
          : "[Interviewer style: Realistic interview]"
      : pressure === "gentle"
        ? "[面试官风格：温和引导]"
        : pressure === "stress"
          ? "[面试官风格：压力追问]"
          : "[面试官风格：真实面试]";
    const interruptLine = interruptEnabled
      ? english
        ? " [Follow-up interruptions enabled]"
        : " [允许打断追问]"
      : "";
    return `${prompt}\n${styleLine}${interruptLine}`;
  }

  async function perform(operation: () => Promise<void>) {
    if (inFlight.current) return false;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      await operation();
      return true;
    } catch (err) {
      if (active.current) setError(normalizeError(err, errorText(err)));
      return false;
    } finally {
      inFlight.current = false;
      if (active.current) setBusy(false);
    }
  }

  const urlProjectId = positiveId(params.get("project_id"));
  const urlImportId = positiveId(params.get("import_id"));

  async function ensureSession(topic: string) {
    const id = sessionId ?? createdSession.current;
    if (id) return id;
    const created = await api.post<Session>(sessionsPath, {
      source_type: "free",
      topic: topic.slice(0, 8000),
      title: titleForPrompt(topic),
      ...(activeReportId ? { active_exam_id: activeReportId } : {}),
      ...(urlProjectId ? { project_id: urlProjectId } : {}),
      ...(urlImportId ? { import_id: urlImportId } : {}),
    });
    createdSession.current = created.id;
    if (selectedModel?.id) {
      try {
        if (typeof localStorage !== "undefined") {
          localStorage.setItem(workspaceStorageKey(`cp-chat-model:${created.id}`), selectedModel.id);
        }
      } catch { /* ignore private storage errors */ }
    }
    notifyHistory();
    return created.id;
  }

  async function moveTo(id: number, openTutor = false) {
    notifyHistory();
    if (!active.current) return;
    if (id === sessionId) {
      await refresh().catch(() => {});
    } else {
      if (!sessionId) {
        rebindUnscopedTasks(id);
      }
      const base = chatUrl(id, openTutor ? undefined : report);
      if (wantsStudySplit) {
        const nextUrl = new URL(base, window.location.origin);
        const sn = params.get("study_note");
        const sec = params.get("section");
        const tb = params.get("tab");
        const sf = params.get("srs_filter");
        if (sn) nextUrl.searchParams.set("study_note", sn);
        if (sec) nextUrl.searchParams.set("section", sec);
        if (tb) nextUrl.searchParams.set("tab", tb);
        if (sf) nextUrl.searchParams.set("srs_filter", sf);
        navigate(nextUrl.pathname + nextUrl.search, { replace: true });
      } else {
        navigate(base, { replace: true });
      }
    }
  }

  async function sendTo(
    id: number,
    content: string,
    role: Role,
    details: {
      projectId?: number;
      questionId?: number;
      actionOverride?: string;
      modelId?: string;
      activeSkill?: string;
      activeSkills?: string[];
      skillParams?: Record<string, string>;
      skillParamsMap?: Record<string, Record<string, string>>;
      authorizedFolder?: AuthorizedFolderPayload;
      disableNlProjectBind?: boolean;
      contextAttachments?: Array<{
        kind: string;
        ref_id?: string | number;
        label: string;
        url?: string;
        content_preview?: string;
        pinned?: boolean;
        unpin?: boolean;
      }>;
      mock?: { run: WorkflowRun; purpose: MockPurpose };
      examReview?: {
        examId: number;
        examOrderNo?: number | null;
        reviewMode?: ExamReviewMode;
        rubricCriterion?: string | null;
      };
      studyContext?: StudyContextPayload;
    } = {},
  ) {
    const effectiveModelId = requestModelId(details.modelId ?? selectedModel?.id);
    const body = {
      content,
      agent_role: role,
      action:
        details.mock?.purpose === "mock_answer"
          ? "critique"
          : details.actionOverride ?? studyAction(role, content, details.questionId),
      mode: "auto",
      project_id: details.projectId ?? positiveId(String(details.contextAttachments?.find(
        (item) => item.kind === "project" && !item.unpin,
      )?.ref_id ?? "")) ?? urlProjectId ?? session?.context?.project_id,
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
      ...(details.examReview
        ? {
            exam_id: details.examReview.examId,
            ...(details.examReview.examOrderNo ? { exam_order_no: details.examReview.examOrderNo } : {}),
            ...(details.examReview.reviewMode ? { review_mode: details.examReview.reviewMode } : {}),
            ...(details.examReview.rubricCriterion
              ? { rubric_criterion: details.examReview.rubricCriterion }
              : {}),
          }
        : {}),
      ...(details.studyContext ? { study_context: details.studyContext } : {}),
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
      pendingSend.current?.signature === signature
        ? pendingSend.current.requestId
        : createRequestId();
    pendingSend.current = { signature, requestId };
    liveTurn.current = { sessionId: id, requestId };
    await api.post(sessionPath(id) + "/messages", { ...body, request_id: requestId });
    pendingSend.current = undefined;
  }

  async function sendMessage(
    content: string,
    role: Role,
    options: {
      projectId?: number;
      questionId?: number;
      actionOverride?: string;
      modelId?: string;
      activeSkill?: string;
      activeSkills?: string[];
      skillParams?: Record<string, string>;
      skillParamsMap?: Record<string, Record<string, string>>;
      authorizedFolder?: AuthorizedFolderPayload;
      disableNlProjectBind?: boolean;
      contextAttachments?: Array<{
        kind: string;
        ref_id?: string | number;
        label: string;
        url?: string;
        content_preview?: string;
        pinned?: boolean;
        unpin?: boolean;
      }>;
      fromComposer?: boolean;
      mock?: { run: WorkflowRun; purpose: MockPurpose };
      examReview?: {
        examId: number;
        examOrderNo?: number | null;
        reviewMode?: ExamReviewMode;
        rubricCriterion?: string | null;
      };
      studyContext?: StudyContextPayload;
    } = {},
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
        if (active.current && activeDraftKeyRef.current === draftKeyBeforeSend) {
          setInput("");
        }
      }
      stickToEnd.current = true;
      // Once accepted, hydrate the binding from the new session and open the answer.
      await moveTo(id, Boolean(options.examReview));
    });
  }

  function clearExamFocus(closePane = false) {
    const keepExam = !closePane && activeExamFocus?.orderNo != null;
    return perform(async () => {
      const id = sessionId ?? createdSession.current;
      if (id) {
        await api.patch(sessionPath(id), {
          active_exam_id: keepExam ? activeReportId : null,
          active_question_order: null,
        });
      }
      if (keepExam && activeExamFocus) {
        setActiveExamFocus({ examId: activeExamFocus.examId, examTitle: activeExamFocus.examTitle, orderNo: null });
        removeQuery("focus", "rubric", "prompt");
      } else {
        setSplitDismissed(true);
        setActiveExamFocus(null);
        syncedExamBindRef.current = "";
        removeQuery("report", "focus", "rubric", "prompt");
      }
    });
  }

  function handleAskFromExamPane(payload: ExamReviewAskPayload) {
    setActiveExamFocus({
      examId: payload.examId,
      examTitle: payload.examTitle,
      orderNo: payload.orderNo,
      questionTitle: payload.questionTitle,
      verdict: payload.verdict,
      rubricCriterion: payload.rubricCriterion ?? null,
    });
    setMobileSplitTab("chat");
    trackReportQuestionAsk({
      examId: payload.examId,
      orderNo: payload.orderNo,
      verdict: payload.verdict,
      reviewMode,
      viaRubric: Boolean(payload.rubricCriterion),
    });
    void sendMessage(payload.prompt, "coach", {
      modelId: selectedModel?.id,
      examReview: {
        examId: payload.examId,
        examOrderNo: payload.orderNo,
        reviewMode,
        rubricCriterion: payload.rubricCriterion ?? null,
      },
    });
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
        const workflow = await api.patch<WorkflowRun>(sessionPath(id) + "/interview-workflow", {
          ...operation,
          expected_revision: run?.revision ?? 0,
        });
        if (id === sessionId && active.current) applyWorkflow(workflow);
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
              isFinalReport ? baseQuestionPrompt : withPressureDirective(baseQuestionPrompt),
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
          if (active.current && activeDraftKeyRef.current === draftKeyBeforeStart) {
            setInput("");
          }
        }
        if (active.current) {
          setMockIntroOpen(false);
          const mockBasePrompt =
            (english
              ? "Start with preparation. Ask about my target role and practice goals."
              : "请从准备环节开始，先问我的目标岗位和练习方向。") + (topic ? "\n" + topic : "");
          await sendTo(
            id,
            workflow === "mock"
              ? withPressureDirective(mockBasePrompt)
              : definition.prompt + (topic ? "\n主题：" + topic : ""),
            definition.role,
            workflow === "mock"
              ? { modelId: selectedModel?.id, mock: { run: started, purpose: "mock_question" } }
              : { modelId: selectedModel?.id },
          );
        }
      } finally {
        stickToEnd.current = true;
        await moveTo(id);
      }
    });
  }

  function open(intent: Panel["intent"], topic?: string, focus?: number) {
    stickToEnd.current = true;
    setMockIntroOpen(false);
    setPanel({ intent, topic, focus });
  }

  function showRole(role: Role | null) {
    setLocalRole(role);
    if (role) open(roleActions[role]);
  }

  function handleModeChange(next: ComposerMode) {
    if (next === "mock") {
      setPanel(undefined);
      if (selectedRole === "exam") setLocalRole(null);
      setMockIntroOpen(true);
      return;
    }
    setMockIntroOpen(false);
    removeQuery("skill");
    if (next === "practice") {
      open(sessionId ? "practice" : "questions");
      return;
    }
    if (selectedRole === "exam") setLocalRole(null);
    if (
      visiblePanel?.intent === "practice" ||
      visiblePanel?.intent === "quiz" ||
      visiblePanel?.intent === "questions" ||
      visiblePanel?.intent === "exam"
    ) {
      setPanel(undefined);
    }
  }

  const MAX_CHAT_UPLOAD_FILES = 20;
  const MAX_CHAT_UPLOAD_BYTES = 20 * 1024 * 1024;

  function handleAddFiles(incoming: File[]) {
    if (!incoming.length) return;
    const valid: File[] = [];
    for (const f of incoming) {
      if (f.size > MAX_CHAT_UPLOAD_BYTES) {
        setError(
          label(
            `文件「${f.name}」超过 20MB 上限，请压缩后再上传。`,
            `File "${f.name}" exceeds the 20MB limit.`,
          ),
        );
        continue;
      }
      valid.push(f);
    }
    if (!valid.length) return;
    setPendingFiles((prev) => {
      const merged = [...prev];
      for (const f of valid) {
        if (merged.length >= MAX_CHAT_UPLOAD_FILES) break;
        if (!merged.some((ex) => ex.name === f.name && ex.size === f.size)) {
          merged.push(f);
        }
      }
      if (prev.length + valid.length > MAX_CHAT_UPLOAD_FILES) {
        setError(
          label(
            `单次最多同时上传 ${MAX_CHAT_UPLOAD_FILES} 个附件。`,
            `Up to ${MAX_CHAT_UPLOAD_FILES} files per upload.`,
          ),
        );
      }
      return merged;
    });
  }

  function handleRemoveFile(index: number) {
    setPendingFiles((prev) => prev.filter((_, idx) => idx !== index));
  }

  async function patchImportStaging(payload: Record<string, unknown>): Promise<ImportStagingState | undefined> {
    if (!sessionId) return undefined;
    const res = await api.patch<{ staging: ImportStagingState }>(
      sessionPath(sessionId) + "/import-staging",
      payload,
    );
    if (res?.staging && active.current) {
      setStagingOverride(res.staging);
      if (res.staging.show_commit_card) setCommitCardOpen(true);
    }
    return res?.staging;
  }

  async function handleSelectImportQuestion(index: number, item: ImportStagingItem) {
    if (!sessionId || busy || generating || unavailable) return;
    await patchImportStaging({ active_index: index }).catch(() => {});
    const prompt = english
      ? `Walk me through Question ${item.order_no}: "${item.title}". Use teaching visual cards where helpful.`
      : `请精讲第 ${item.order_no} 题：「${item.title}」，按需调用可视化教学卡片帮我彻底理解。`;
    await sendMessage(prompt, "coach", { modelId: selectedModel?.id });
  }

  async function handleAdvanceImportQuestion() {
    if (!sessionId || !activeStaging || busy || generating || unavailable) return;
    const items = activeStaging.items ?? [];
    const curIdx = Math.max(0, Math.min(items.length - 1, activeStaging.active_index ?? 0));
    const nextIdx = items.findIndex((it, idx) => idx > curIdx && it.teach_status !== "covered");
    if (nextIdx < 0) {
      setCommitCardOpen(true);
      await patchImportStaging({ mark_covered_index: curIdx, show_commit_card: true }).catch(() => {});
      return;
    }
    const target = items[nextIdx];
    await patchImportStaging({ mark_covered_index: curIdx, active_index: nextIdx }).catch(() => {});
    const prompt = english
      ? `I got Question ${curIdx + 1}. Please move on to Question ${target.order_no}: "${target.title}".`
      : `第 ${curIdx + 1} 题我理解了，请继续精讲第 ${target.order_no} 题：「${target.title}」。`;
    await sendMessage(prompt, "coach", { modelId: selectedModel?.id });
  }

  async function handleStartImportGrill() {
    if (!sessionId || !activeStaging || busy || generating || unavailable) return;
    const grillSkill = getBuiltinSkill("grill", availableSkills);
    const prompt = english
      ? `Start /grill mode on the imported interview questions (${activeStaging.source_label}). Begin probing me starting with Question 1.`
      : `请开启 /grill 拷打模式，围绕刚导入的「${activeStaging.source_label}」面经题目，从第 1 题开始向我发问追击。`;
    await sendMessage(prompt, grillSkill?.defaultRole ?? "interviewer", {
      actionOverride: grillSkill?.defaultAction ?? "interview",
      modelId: selectedModel?.id,
      activeSkill: "grill",
      activeSkills: ["grill"],
      skillParams: { target: "interview_exp", intensity: "deep" },
      skillParamsMap: { grill: { target: "interview_exp", intensity: "deep" } },
    });
  }

  async function handleStartImportMock() {
    if (!sessionId || !activeStaging || busy || generating || unavailable) return;
    await start("mock", activeStaging.source_label);
  }

  async function handleToggleSelectCurrentImport() {
    if (!sessionId || !activeStaging || busy) return;
    const items = activeStaging.items ?? [];
    const cur = items[Math.max(0, Math.min(items.length - 1, activeStaging.active_index ?? 0))];
    if (!cur || cur.saved_question_id) return;
    await patchImportStaging({
      toggle_item_id: cur.item_id,
      selected_to_save: !cur.selected_to_save,
    }).catch(() => {});
  }

  async function handleOpenCommitCard() {
    setCommitCardOpen(true);
    stickToEnd.current = true;
    if (sessionId && activeStaging && !activeStaging.show_commit_card) {
      await patchImportStaging({ show_commit_card: true }).catch(() => {});
    }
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
              throw new Error(locale === "en" ? "Import one project file at a time." : "项目材料每次只能导入一个文件，请先移除多余的附件。");
            }
            await uploadProjectMaterial(filesToSend[0]);
            remember(draftKeyBeforeSend, "");
            if (active.current) {
              setPendingFiles([]);
              if (activeDraftKeyRef.current === draftKeyBeforeSend) setInput("");
            }
            window.dispatchEvent(new Event("interview-context-changed"));
            const id = await ensureSession(raw || filesToSend[0].name || "项目经历导入");
            await moveTo(id);
            await refresh().catch(() => {});
          } finally {
            if (active.current) setUploadingImport(false);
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
            if (active.current) {
              setPendingFiles([]);
              if (activeDraftKeyRef.current === draftKeyBeforeSend) setInput("");
            }
            window.dispatchEvent(new Event("interview-context-changed"));
            const id = await ensureSession(raw || filesToSend[0].name);
            await moveTo(id);
            await refresh().catch(() => {});
          } finally {
            if (active.current) setUploadingImport(false);
          }
        });
        return;
      }
      await perform(async () => {
        setUploadingImport(true);
        try {
          const topicHint = raw || filesToSend.map((f) => f.name).join("、");
          const id = await ensureSession(topicHint);
          const form = new FormData();
          for (const f of filesToSend) form.append("files", f);
          if (raw) form.set("instruction", raw);
          if (selectedModel?.id) form.set("model_id", selectedModel.id);
          if (activeSkills.length > 0) {
            form.set("active_skill", activeSkills[0].id);
            form.set("active_skills", JSON.stringify(activeSkills.map((s) => s.id)));
            const mergedParams =
              activeSkills.length === 1
                ? (skillParamsById[activeSkills[0].id] ?? {})
                : skillParamsById;
            if (Object.keys(mergedParams).length > 0) {
              form.set("skill_params", JSON.stringify(mergedParams));
            }
          }
          const requestId = createRequestId();
          form.set("request_id", requestId);
          liveTurn.current = { sessionId: id, requestId };
          const res = await api.upload<{ import_staging?: ImportStagingState | null; import_pending?: boolean }>(
            sessionPath(id) + "/import-materials",
            form,
          );
          remember(draftKeyBeforeSend, "");
          if (active.current) {
            setPendingFiles([]);
            if (activeDraftKeyRef.current === draftKeyBeforeSend) setInput("");
            if (id === sessionId && res?.import_staging) {
              setStagingOverride(res.import_staging);
            }
          }
          stickToEnd.current = true;
          await moveTo(id);
        } finally {
          if (active.current) setUploadingImport(false);
        }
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
        if (active.current && activeDraftKeyRef.current === draftKeyBeforeCommand) {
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
        ...(c.url ? { url: c.url } : {}),
        ...(c.content_preview ? { content_preview: c.content_preview } : {}),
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

    const inlineParsed = extractSlashSkillsFromText(raw, availableSkills);
    const { kept: mergedSkills } = normalizeCompatibleSkills([
      ...activeSkills,
      ...inlineParsed.skills,
    ]);
    const primarySkill = mergedSkills[0] ?? null;

    if (primarySkill) {
      const mergedParamsMap: Record<string, Record<string, string>> = {};
      for (const sk of mergedSkills) {
        mergedParamsMap[sk.id] =
          skillParamsById[sk.id] ?? {
            ...getDefaultSkillParams(sk),
            ...(inlineParsed.skillParamsById[sk.id] ?? {}),
          };
      }
      const userBody = inlineParsed.skills.length > 0 ? inlineParsed.cleanedText : raw;
      const effectiveContent =
        userBody ||
        (english ? primarySkill.defaultPromptEn : primarySkill.defaultPromptZh);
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
          examReview: activeReportId
            ? {
                examId: activeReportId,
                examOrderNo: activeExamFocus?.orderNo ?? null,
                reviewMode,
                rubricCriterion: activeExamFocus?.rubricCriterion ?? null,
              }
            : undefined,
        })
      ) {
        setPalette(false);
        setActiveSkills([]);
        setSkillParamsById({});
        setPendingFolderPayload(null);
        setContextAttachments((prev) => prev.filter((c) => c.pinned));
        setUnpinnedHistory([]);
      }
      return;
    }

    const outgoingStudyContext: StudyContextPayload | undefined = pendingStudyQuote
      ? {
          note_id: pendingStudyQuote.noteId,
          active_section_id: pendingStudyQuote.sectionId ?? studySectionParam ?? null,
          toc_outline: pendingStudyQuote.tocOutline,
          selected_excerpt: pendingStudyQuote.quotedText,
          code_ref: pendingStudyQuote.codeRef ?? null,
          action: pendingStudyQuote.action,
        }
      : wantsStudySplit && loadedStudyNote
        ? {
            note_id: loadedStudyNote.id,
            active_section_id: studySectionParam ?? loadedStudyNote.sections?.[0]?.section_id ?? null,
            toc_outline: (loadedStudyNote.sections ?? []).slice(0, 24).map((s) => ({
              id: s.section_id,
              title: s.title,
            })),
          }
        : undefined;

    const effectiveRaw =
      raw ||
      (pendingStudyQuote
        ? pendingStudyQuote.action === "explain_with_live_source"
          ? english
            ? "Please read my live local source code for this snippet and explain the exact mechanism."
            : "请读取我本机对应最新源码，结合上下文逐行讲透这段机制与权衡。"
          : pendingStudyQuote.action === "ask_diagram_node"
            ? english
              ? "Please explain this architecture diagram node, its invariants, and common interview follow-ups."
              : "请结合架构图把这个节点的核心机制、上下游边界与面试高频追问讲透。"
            : english
              ? "Please explain this selected excerpt in depth with concrete engineering tradeoffs."
              : "请把这段划选内容讲透，补齐工程权衡与面试官可能的追问。"
        : authorizedFolder
          ? english
            ? `Please inspect the authorized local folder "${authorizedFolder.folder_name}" (${authorizedFolder.file_count} files) and summarize its architecture.`
            : `请先浏览我授权的本地文件夹「${authorizedFolder.folder_name}」（共 ${authorizedFolder.file_count} 个文件）并梳理核心结构。`
          : contextAttachments.length > 0
            ? english
              ? `Please review the attached context: ${contextAttachments.map((c) => c.label).join(", ")}`
              : `请结合已挂载的上下文进行分析：${contextAttachments.map((c) => c.label).join("、")}`
            : "");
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
          try { track("mock.abandon", undefined, { reason: "role_switch" }); } catch { /* best-effort */ }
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
        try { track("mock.abandon", undefined, { reason: "coach_reset" }); } catch { /* best-effort */ }
      }
      await api.patch(sessionPath(sessionId), { active_mode: "free" }).catch(() => {});
    }
    const lastCompleted = [...messages].reverse().find((m) => m.role === "assistant" && m.status === "completed");
    if (lastCompleted?.created_at) {
      const ageMs = Date.now() - Date.parse(lastCompleted.created_at);
      if (Number.isFinite(ageMs) && ageMs >= 0 && ageMs <= 30_000) {
        try { track("chat.quick_reask", undefined, { age_ms: Math.round(ageMs) }); } catch { /* best-effort */ }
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
    if (
      await sendMessage(parsed.content, parsed.role, {
        fromComposer: true,
        modelId: selectedModel?.id,
        authorizedFolder: pendingFolderPayload ?? undefined,
        contextAttachments: outgoingContexts.length > 0 ? outgoingContexts : undefined,
        examReview: activeReportId
          ? {
              examId: activeReportId,
              examOrderNo: activeExamFocus?.orderNo ?? null,
              reviewMode,
              rubricCriterion: activeExamFocus?.rubricCriterion ?? null,
            }
          : undefined,
        studyContext: outgoingStudyContext,
      })
    ) {
      setPalette(false);
      setPendingStudyQuote(null);
      setPendingFolderPayload(null);
      setContextAttachments((prev) => prev.filter((c) => c.pinned));
      setUnpinnedHistory([]);
      if (parsed.intent === visiblePanel?.intent) setPanel(undefined);
    }
  }

  async function changeReply(message: Message, operation: "interrupt" | "retry") {
    if (!sessionId) return;
    liveTurn.current = operation === "retry"
      ? { sessionId, requestId: message.request_id, afterAttempt: message.attempt }
      : undefined;
    try {
      track(operation === "interrupt" ? "chat.stop_stream" : "chat.regenerate", undefined, {
        message_id: message.id,
      });
    } catch { /* best-effort */ }
    await perform(async () => {
      const retryModelId = operation === "retry" ? requestModelId(selectedModel?.id, message.model_id) : undefined;
      const retryPayload =
        operation === "retry"
          ? {
              ...(retryModelId ? { model_id: retryModelId } : {}),
              thinking_mode: thinkingMode,
            }
          : undefined;
      const ticket = await api.post<{ status: string; assistant_message_id: number; attempt: number }>(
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
      if (active.current && operation === "interrupt" && ticket?.status === "interrupted"
        && ticket.assistant_message_id === message.id && ticket.attempt === message.attempt) {
        applyInterruption(message.id, message.attempt);
        notifyHistory();
        void refresh().catch(() => {});
        return;
      }
      await moveTo(sessionId);
    });
  }

  function pickQuestion(title: string, id?: number) {
    if (id) {
      setQuestion({ id, title });
      stickToEnd.current = true;
    } else {
      put("请带我练习「" + title + "」。先说明这项练习考察什么，再给我一道题。");
    }
  }

  function isActionReply(message?: Message) {
    return Boolean(message?.config_cards?.length || message?.tool_proposals?.length);
  }

  function renderPanel(activePanel: Panel, reply?: Message) {
    const { intent, topic, focus } = activePanel;
    switch (intent) {
      case "exam": {
        const subject = examTopic(topic) ?? externalTopic;
        return (
          <div className="ia-chat-output">
            {renderExamConfig ? (
              renderExamConfig({
                sessionId,
                topic: subject,
                onDismiss: () => {
                  setPanel(undefined);
                  removeQuery("kind");
                },
                onLiveExamStarted: (task) => {
                  bindTaskToChat(task.id, sessionId);
                  setPanel(undefined);
                  removeQuery("kind");
                  stickToEnd.current = true;
                },
              })
            ) : (
              <Card title={t("interview.exam.config")}>
                <Link to={examConfigUrl(sessionId, subject)}>{t("interview.exam.configure")}</Link>
              </Card>
            )}
          </div>
        );
      }
      case "benchmark":
        return <BenchmarkCard key={benchmarkRevision} />;
      case "history":
        return <HistoryCard sessionId={sessionId} />;
      case "plan":
        return <PlanCard sessionId={sessionId} practice={pickQuestion} />;
      case "questions":
        return <QuestionSearchCard content={topic ?? ""} select={pickQuestion} />;
      case "jd":
        return (
          <JdCard
            initial={materialText(topic)}
            onSaved={() => setBenchmarkRevision((current) => current + 1)}
          />
        );
      case "import":
        return <MaterialCard initial={materialText(topic)} sessionId={sessionId} />;
      case "flashcard":
        return (
          <Card title={label("艾宾浩斯 SRS 抽查已收口至精读分屏", "SRS Spaced Review Moved to Study Split Pane")}>
            <p>
              {label(
                "旧版内联闪卡已退役。现在可在右侧精读画布中按 5 阶艾宾浩斯曲线复习全部到期卡，或直接发起闭卷 3 问通关。",
                "Legacy inline flashcards have been retired. Use the right-hand SRS panel for 5-stage spaced repetition and 3-question mastery gates.",
              )}
            </p>
            <button
              type="button"
              className="ia-chat-primary"
              data-testid="open-srs-from-flashcard-bridge-btn"
              onClick={() => openStudyPane({ tab: "srs", srsFilter: "due" })}
            >
              {label("打开今日到期 SRS 抽查 →", "Open Due SRS Cards →")}
            </button>
          </Card>
        );
      case "project":
        return (
          <ProjectCard
            choose={(id, title) =>
              void sendMessage(
                "请结合「" +
                  title +
                  "」的项目资料，帮我用 STAR 梳理本人贡献。明确还需要我补充哪些事实。",
                "resume",
                { projectId: id, modelId: selectedModel?.id },
              )
            }
          />
        );
      case "practice":
      case "quiz":
        if (isActionReply(focus ? messages.find((item) => item.id === focus) : reply ?? latest)) {
          return <p>{label("请在知识讲解下选择练习，操作回执不能用来出题。", "Choose a lesson to practice. Action receipts cannot be used as questions.")}</p>;
        }
        return sessionId ? (
          <PracticeCard
            key={`${sessionId}:${focus ?? reply?.id ?? latest?.id ?? "pending"}`}
            sessionId={sessionId}
            focus={focus ?? reply?.id ?? latest?.id}
            kind={intent === "quiz" ? "quiz" : "explain"}
            disabled={unavailable || !!generating}
          />
        ) : (
          <Card
            title={
              intent === "quiz" ? t("interview.practice.quiz") : t("interview.practice.explain")
            }
          >
            <p>{t("interview.practice.hint")}</p>
          </Card>
        );
    }
  }

  const showMockGuide = hasMockRun || showMockIntro;
  const mockGuideRun = hasActiveMockRun
    ? run
    : showMockIntro
      ? undefined
      : hasMockRun
        ? run
        : undefined;

  const mockGuideElement = showMockGuide ? (
    <MockInterviewGuide
      key={`${mockGuideRun?.run_id ?? "intro"}:${mockGuideRun?.step_revision ?? 0}`}
      run={mockGuideRun}
      messages={messages}
      busy={busy || unavailable}
      canConverge={Boolean(
        liveMockConditional?.can_converge ||
          liveMockConditional?.transition === "CONVERGE_TO_REPORT",
      )}
      pressure={pressure}
      onOpenPressure={() => setMockPressureWidgetOpen((cur) => !cur)}
      onFocusComposer={() => composerTextareaRef.current?.focus?.()}
      onCloseIntro={
        !mockGuideRun
          ? () => {
              setMockIntroOpen(false);
              removeQuery("skill");
            }
          : undefined
      }
      start={() => void start("mock", externalTopic)}
      send={(purpose, content) =>
        run
          ? sendMessage(
              purpose === "mock_question" ? withPressureDirective(content) : content,
              "interviewer",
              { modelId: selectedModel?.id, mock: { run, purpose } },
            )
          : Promise.resolve(false)
      }
      update={updateWorkflow}
      retry={(message) => void changeReply(message, "retry")}
    />
  ) : null;

  const mockStageIndex = run ? Math.min(run.current, 5) : 0;
  const mockStageName = run
    ? english
      ? (enMockStageNames[mockStageIndex] ?? run.steps[mockStageIndex] ?? "")
      : (run.steps[mockStageIndex] ?? "")
    : "";

  async function copyReplyText(messageId: number, content: string) {
    setCopyFailedMessageId((cur) => (cur === messageId ? null : cur));
    const ok = await safeCopyText(content);
    if (ok) {
      setCopiedMessageId(messageId);
      setTimeout(() => {
        setCopiedMessageId((cur) => (cur === messageId ? null : cur));
      }, 1800);
    } else {
      setCopiedMessageId((cur) => (cur === messageId ? null : cur));
      setCopyFailedMessageId(messageId);
      setTimeout(() => {
        setCopyFailedMessageId((cur) => (cur === messageId ? null : cur));
      }, 2400);
    }
  }

  function handleToggleMessageTts(messageId: number, spokenText: string) {
    if (speakingMessageId === messageId) {
      chatTts.bargeInStop();
      setAudioMessageId(null);
      return;
    }
    chatTts.unlockAudio();
    setAudioMessageId(messageId);
    void chatTts.speakOnce(spokenText, locale === "en");
  }

  async function handleToggleCoachFeedback() {
    const nextMuted = !coachFeedbackMuted;
    setCoachFeedbackMuted(nextMuted);
    if (!sessionId) return;
    try {
      await api.patch(sessionPath(sessionId), {
        coach_feedback: nextMuted ? "off" : "on",
      });
    } catch {
      setCoachFeedbackMuted(!nextMuted);
    }
  }

  function openVoicePractice() {
    chatTts.bargeInStop();
    setAudioMessageId(null);
    setVoiceCallOpen(true);
  }

  function handleStartBattlegroundMock(duration: 15 | 30 | 45) {
    setVoiceMockDuration(duration);
    openVoicePractice();
  }

  const isSplitExamOpen = Boolean(activeReportId);
  const isStudySplitOpen = wantsStudySplit && !isSplitExamOpen;

  useEffect(() => {
    if (isStudySplitOpen && inspectorOpen) {
      setInspectorOpen(false);
    }
    window.dispatchEvent(new CustomEvent("cp-study-split-changed", { detail: { open: isStudySplitOpen } }));
    return () => {
      window.dispatchEvent(new CustomEvent("cp-study-split-changed", { detail: { open: false } }));
    };
  }, [isStudySplitOpen, inspectorOpen]);

  const openStudyPane = useCallback(
    (opts?: {
      noteId?: number | null;
      section?: string | null;
      tab?: StudyPaneTab;
      srsFilter?: SrsFilterScope;
      targetSessionId?: number | null;
    }) => {
      const targetTab = opts?.tab ?? "read";
      const noteValue = opts?.noteId ? String(opts.noteId) : "open";
      const nextSearch = new URLSearchParams();
      nextSearch.set("study_note", noteValue);
      nextSearch.set("tab", targetTab);
      if (opts?.section) nextSearch.set("section", opts.section);
      if (opts?.srsFilter && opts.srsFilter !== "lesson") nextSearch.set("srs_filter", opts.srsFilter);
      setInspectorOpen(false);
      if (isMobileViewport) setMobileStudyTab("study");
      if (opts?.targetSessionId && opts.targetSessionId !== sessionId) {
        navigate(`/chat/${opts.targetSessionId}?${nextSearch.toString()}`);
        return;
      }
      const merged = new URLSearchParams(params);
      merged.delete("report");
      merged.delete("focus");
      merged.set("study_note", noteValue);
      merged.set("tab", targetTab);
      if (opts?.section) merged.set("section", opts.section);
      else merged.delete("section");
      if (opts?.srsFilter && opts.srsFilter !== "lesson") merged.set("srs_filter", opts.srsFilter);
      else merged.delete("srs_filter");
      setParams(merged, { replace: true });
    },
    [isMobileViewport, navigate, params, sessionId, setParams],
  );

  const closeStudyPane = useCallback(() => {
    setPendingStudyQuote(null);
    setLoadedStudyNote(null);
    const next = new URLSearchParams(params);
    next.delete("study_note");
    next.delete("section");
    next.delete("tab");
    next.delete("srs_filter");
    setParams(next, { replace: true });
  }, [params, setParams]);

  const toggleStudySplit = useCallback(() => {
    if (isStudySplitOpen) {
      closeStudyPane();
    } else {
      openStudyPane({ noteId: loadedStudyNote?.id ?? studyNoteParamId ?? null, tab: "read" });
    }
  }, [closeStudyPane, isStudySplitOpen, loadedStudyNote?.id, openStudyPane, studyNoteParamId]);

  const handleSelectStudyLesson = useCallback(
    (lesson: CurriculumLessonSummary) => {
      setPendingStudyQuote(null);
      if (lesson.last_study_session_id && lesson.last_study_session_id !== sessionId) {
        navigate(`/chat/${lesson.last_study_session_id}?study_note=${lesson.id}&tab=read`);
        return;
      }
      openStudyPane({ noteId: lesson.id, tab: "read" });
    },
    [navigate, openStudyPane, sessionId],
  );

  const handleStudyTabChange = useCallback(
    (nextTab: StudyPaneTab) => {
      const next = new URLSearchParams(params);
      next.set("tab", nextTab);
      setParams(next, { replace: true });
    },
    [params, setParams],
  );

  const handleStudySectionChange = useCallback(
    (secId: string) => {
      const next = new URLSearchParams(params);
      next.set("section", secId);
      setParams(next, { replace: true });
    },
    [params, setParams],
  );

  const handleAskFromStudyPane = useCallback(
    (req: StudyPaneAskRequest) => {
      setPendingStudyQuote(req);
      if (isMobileViewport) setMobileStudyTab("chat");
      window.requestAnimationFrame(() => composerTextareaRef.current?.focus?.());
    },
    [isMobileViewport],
  );

  const handleLoadedStudyNoteMeta = useCallback((detail: CurriculumNoteDetail) => {
    setLoadedStudyNote(detail);
  }, []);

  const handleStudyProgressChanged = useCallback(() => {
    setHeroProgressTick((t) => t + 1);
  }, []);

  const handleStartMasteryGate = async (targetNoteId: number, targetCardId?: number | null) => {
    if (masteryGateBusy) return;
    setMasteryGateBusy(true);
    try {
      const sameLoadedNote = loadedStudyNote?.id === targetNoteId;
      const lessonTitle = sameLoadedNote ? loadedStudyNote.title : `精讲 #${targetNoteId}`;
      const sid = await ensureSession(`无情 3 问通关：${lessonTitle}`);
      const gateRes = await curriculumApi.startMasteryGate(sid, targetNoteId, targetCardId ?? null);
      const dims = (gateRes.state?.required_dimensions ?? [])
        .map((d) => (english ? d.label_en || d.key : d.label_zh || d.key))
        .filter(Boolean);
      const firstDim = dims[0] || label("第一项必填维度", "the first required dimension");
      const dimTrail = dims.length > 0 ? dims.join(" → ") : label("当前职业包全部必填维度", "all required pack dimensions");

      // Send opening message BEFORE navigate/refresh (aligns with sendMessage) so the newly
      // mounted or refreshed Conversation immediately loads the generating turn & subscribes to SSE.
      if (!unavailable && !generating) {
        const openingPrompt = targetCardId
          ? label(
              `请开始这张知识点卡片（#${targetCardId}）的无情 3 问闭卷通关：不要透露参考答案，直接从第 1 问「${firstDim}」开始追问我。`,
              `Start the closed-book 3-question mastery gate for knowledge card #${targetCardId}: do not reveal reference answers, begin directly with Question 1 (${firstDim}).`,
            )
          : label(
              `请开始本讲「${lessonTitle}」的无情 3 问闭卷通关：按「${dimTrail}」连追 3 问，不要提前泄露答案，直接提出第 1 问。`,
              `Start the closed-book 3-question mastery gate for "${lessonTitle}": probe ${dimTrail} across 3 rounds without leaking answers. Ask Question 1 directly.`,
            );
        await sendTo(sid, openingPrompt, "coach", {
          actionOverride: "explain",
          modelId: selectedModel?.id,
          studyContext: {
            note_id: targetNoteId,
            active_section_id: sameLoadedNote ? studySectionParam : null,
            toc_outline: sameLoadedNote
              ? (loadedStudyNote?.sections ?? []).slice(0, 24).map((s) => ({ id: s.section_id, title: s.title }))
              : [],
          },
        });
      }

      stickToEnd.current = true;
      if (isMobileViewport) setMobileStudyTab("chat");
      if (sid !== sessionId) {
        notifyHistory();
        if (!sessionId) rebindUnscopedTasks(sid);
        navigate(`/chat/${sid}?study_note=${targetNoteId}&tab=srs`, { replace: true });
      } else {
        const next = new URLSearchParams(params);
        next.set("study_note", String(targetNoteId));
        next.set("tab", "srs");
        setParams(next, { replace: true });
        await refresh().catch(() => {});
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setMasteryGateBusy(false);
    }
  };

  const handlePeekMasteryGate = async (targetCardId?: number | null) => {
    const sid = sessionId ?? createdSession.current;
    if (!sid || masteryGateBusy) return;
    setMasteryGateBusy(true);
    try {
      await curriculumApi.peekMasteryGate(sid, targetCardId ?? null);
      await refresh().catch(() => {});
    } catch (err) {
      setError(errorText(err));
    } finally {
      setMasteryGateBusy(false);
    }
  };

  const handleAbortMasteryGate = async () => {
    const sid = sessionId ?? createdSession.current;
    if (!sid || masteryGateBusy) return;
    setMasteryGateBusy(true);
    try {
      await curriculumApi.abortMasteryGate(sid, "user_aborted");
      await refresh().catch(() => {});
    } catch (err) {
      setError(errorText(err));
    } finally {
      setMasteryGateBusy(false);
    }
  };

  return (
    <section className="ia-chat" aria-label={t("interview.workspace")}>
      {isSplitExamOpen && (
        <div className="ia-split-mobile-tabs" role="tablist" aria-label={label("复盘视图切换", "Review view switcher")}>
          <button
            type="button"
            role="tab"
            aria-selected={mobileSplitTab === "report"}
            className={`ia-split-mobile-tab${mobileSplitTab === "report" ? " is-active" : ""}`}
            onClick={() => setMobileSplitTab("report")}
          >
            {label("诊断报告", "Report")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mobileSplitTab === "chat"}
            className={`ia-split-mobile-tab${mobileSplitTab === "chat" ? " is-active" : ""}`}
            onClick={() => setMobileSplitTab("chat")}
          >
            {label("AI 精讲对话", "AI Tutor Chat")}
          </button>
        </div>
      )}
      {isStudySplitOpen && (
        <div className="cp-study-mobile-tabs" role="tablist" aria-label={label("精读视图切换", "Study view switcher")}>
          <button
            type="button"
            role="tab"
            aria-selected={mobileStudyTab === "chat"}
            data-testid="mobile-study-tab-chat"
            className={`cp-study-mobile-tab${mobileStudyTab === "chat" ? " is-active" : ""}`}
            onClick={() => setMobileStudyTab("chat")}
          >
            {label("AI 精讲对话", "AI Tutor Chat")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mobileStudyTab === "study"}
            data-testid="mobile-study-tab-reader"
            className={`cp-study-mobile-tab${mobileStudyTab === "study" ? " is-active" : ""}`}
            onClick={() => setMobileStudyTab("study")}
          >
            {label("教材精读", "Curriculum")}
          </button>
        </div>
      )}
      <div
        ref={workspaceSplitRef}
        className="ia-chat-workspace"
        data-inspector-open={inspectorOpen ? "true" : "false"}
        data-split-exam={isSplitExamOpen ? "true" : "false"}
        data-split-study={isStudySplitOpen ? "true" : "false"}
        data-dragging-split={draggingStudySplit ? "true" : undefined}
        data-mobile-split-tab={mobileSplitTab}
        data-mobile-study-tab={mobileStudyTab}
        style={
          isStudySplitOpen
            ? ({ "--ia-study-chat-w": `${(chatSplitRatio * 100).toFixed(2)}%` } as React.CSSProperties)
            : undefined
        }
      >
        {isSplitExamOpen && activeReportId && (
          <aside className="ia-chat-exam-split" data-testid="chat-split-exam-pane">
            <ExamReviewPane
              examId={activeReportId}
              compact
              activeOrderNo={activeExamFocus?.orderNo ?? null}
              revealActive={mobileSplitTab === "report"}
              originSessionId={sessionId}
              onAskQuestion={handleAskFromExamPane}
              onReportLoaded={(loaded) => setBoundExamTitle(loaded.title)}
              onClose={() => clearExamFocus(true)}
            />
          </aside>
        )}
        <div
          className="ia-chat-main"
          data-minimal-empty={isMinimalEmpty ? "true" : undefined}
          ref={mainRef}
        >
          {isSplitExamOpen && activeReportId && (
            <div className="ia-tutor-mode-bar" data-testid="exam-tutor-mode-bar">
              <div className="ia-tutor-bound-pill">
                <KitIcon name="target" size={13} />
                <span>
                  {label(
                    `已绑定考试${boundExamTitle ? ` · ${boundExamTitle}` : ""}`,
                    `Bound Exam${boundExamTitle ? ` · ${boundExamTitle}` : ""}`,
                  )}
                </span>
              </div>
              <div
                className="ia-tutor-mode-pills"
                role="group"
                aria-label={label("AI 精讲教学模式", "AI Tutor teaching mode")}
              >
                {(
                  [
                    { id: "direct" as const, zh: "直讲精解", en: "Direct" },
                    { id: "socratic" as const, zh: "苏格拉底引导", en: "Socratic" },
                    { id: "interviewer" as const, zh: "面试官追问", en: "Interviewer" },
                  ]
                ).map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    aria-pressed={reviewMode === m.id}
                    className={`ia-tutor-mode-pill${reviewMode === m.id ? " is-active" : ""}`}
                    onClick={() => setReviewMode(m.id)}
                  >
                    {label(m.zh, m.en)}
                  </button>
                ))}
              </div>
            </div>
          )}
          <div
            className={`ia-chat-scroll${isMinimalEmpty ? " is-minimal-empty" : ""}`}
            ref={scroll}
            onScroll={(event) => {
              const element = event.currentTarget;
              stickToEnd.current =
                element.scrollHeight - element.clientHeight - element.scrollTop < 96;
            }}
          >
            <div className="ia-chat-content">
              {!isMinimalEmpty && (
                <ChatSessionHeader
                  mobile={isMobileViewport}
                  english={english}
                  title={session?.title || t("interview.heading")}
                  firstPrompt={messages.find(message => message.role === "user")?.content}
                  studyOpen={isStudySplitOpen}
                  onStudy={toggleStudySplit}
                  onIntake={() => {
                    const intakeResolved = resolveSkillAlias("profile", availableSkills);
                    const sk = intakeResolved.skill ?? getBuiltinSkill("grill", availableSkills);
                    if (sk) {
                      handleSelectSkill(sk, undefined, intakeResolved.defaultParams);
                    } else {
                      put(
                        label(
                          "启动反向访谈冷启动建档：结合我的简历与代码库，帮我梳理核心架构亮点与 30 问防线。",
                          "Start reverse-interview cold-start intake on my resume and repository.",
                        ),
                      );
                    }
                    composerTextareaRef.current?.focus?.();
                  }}
                  onPodcast={() => {
                    put(
                      label(
                        "请把本轮薄弱考点与项目证据合成为一期 8 分钟双人通勤播客（面试官追问 + 架构师拆解）。",
                        "Synthesize my current weak spots and project evidence into an 8-minute dual-host commute podcast.",
                      ),
                    );
                    composerTextareaRef.current?.focus?.();
                  }}
                  debriefTrigger={debriefTrigger}
                  onDebrief={() => setDebriefOpen(true)}
                  onVoice={openVoicePractice}
                />
              )}
              {session?.context?.archived_message_count ? (
                <p className="ia-archive-notice" role="status" data-testid="archived-chat-notice">
                  <KitIcon name="history" size={16} />
                  {label(
                    `此前 ${session.context.archived_message_count} 条消息已归档。会话摘要已保留，原文已删除。`,
                    `${session.context.archived_message_count} earlier messages archived. The summary was kept and the original messages were deleted.`,
                  )}
                </p>
              ) : null}

              {session?.active_mode && session.active_mode !== "free" && session.active_mode !== "voice_mock" && (
                <ConditionalWorkflowBanner
                  activeMode={session.active_mode}
                  workflowRun={run}
                  projectState={session.context?.project_subagent_state}
                  projectReplyFailed={["failed", "interrupted"].includes(messages[messages.length - 1]?.status ?? "")}
                  liveConditional={session.conditional_workflow}
                  disabled={busy || !!generating || unavailable}
                  isDeveloper={isDeveloper}
                  onExitMode={() =>
                    void perform(async () => {
                      await api.patch(sessionPath(session.id), { active_mode: "free" });
                      await moveTo(session.id);
                    })
                  }
                />
              )}

              {(session?.grill_state || session?.context?.grill_state)?.active && (
                <GrillProgressBar
                  grillState={(session?.grill_state || session?.context?.grill_state)!}
                  disabled={busy || !!generating || unavailable}
                  onExitGrill={() => {
                    if (!session) return;
                    void perform(async () => {
                      await sendTo(session.id, "退出 grill", "coach", {
                        actionOverride: "explain",
                        modelId: selectedModel?.id,
                      });
                      await moveTo(session.id);
                    });
                  }}
                />
              )}

              {activeMasteryGate?.active && (
                <div
                  className={`cp-chat-mastery-banner${activeMasteryGate.peeked ? " is-peeked" : ""}`}
                  data-testid="chat-mastery-gate-banner"
                  role="status"
                >
                  <div className="cp-chat-mastery-banner-main">
                    <strong>
                      {label(
                        `无情 3 问通关 · 第 ${Math.min(activeMasteryGate.current_round, activeMasteryGate.questions_per_gate)}/${activeMasteryGate.questions_per_gate} 问`,
                        `3-Question Gate · Round ${Math.min(activeMasteryGate.current_round, activeMasteryGate.questions_per_gate)}/${activeMasteryGate.questions_per_gate}`,
                      )}
                    </strong>
                    <span>{activeMasteryGate.note_title}</span>
                  </div>
                  <div className="cp-chat-mastery-banner-meta">
                    <span className={`cp-study-peek-pill${activeMasteryGate.peeked ? " is-peeked" : ""}`}>
                      {activeMasteryGate.peeked
                        ? label(`已偷看 · 封顶 ${activeMasteryGate.missing_dimension_score_cap}`, `Peeked · Cap ${activeMasteryGate.missing_dimension_score_cap}`)
                        : label("正文防偷看已锁定", "Anti-Peek Locked")}
                    </span>
                    <button
                      type="button"
                      className="cp-chat-mastery-open-btn"
                      onClick={() => openStudyPane({ noteId: activeMasteryGate.note_id, tab: "srs" })}
                    >
                      {label("看进度", "Progress")}
                    </button>
                  </div>
                </div>
              )}

              {activeStaging?.items?.length ? (
                <SessionInterviewChecklistBar
                  staging={activeStaging}
                  busy={busy || !!generating || unavailable}
                  onSelectQuestion={(idx, item) => void handleSelectImportQuestion(idx, item)}
                  onOpenCommitCard={() => void handleOpenCommitCard()}
                  onStartGrill={() => void handleStartImportGrill()}
                  onStartMock={() => void handleStartImportMock()}
                />
              ) : null}

              {mockGuideRun && mockGuideElement}

              {mockPressureWidgetOpen && (
                <InlinePressureCard
                  pressure={pressure}
                  onPressureChange={updatePressure}
                  interruptEnabled={interruptEnabled}
                  onInterruptEnabledChange={updateInterruptEnabled}
                />
              )}

              {retestTaskId ? (
                <div
                  className="ib-v5-retest-banner"
                  data-testid="chat-retest-task-banner"
                  data-task-id={retestTaskId}
                  role="region"
                  aria-label={label("定向复测任务入口", "Bound retest task")}
                >
                  <div className="ib-v5-retest-banner-copy">
                    <div className="ib-v5-retest-banner-title">
                      <strong>
                        {retestTaskMeta?.title ||
                          label("独立复测任务", "Independent Retest")}
                      </strong>
                    </div>
                    <span className="ib-v5-retest-banner-sub">
                      {retestTaskMeta?.due_date
                        ? label(
                            `计划日期 ${retestTaskMeta.due_date} · 点击下方按钮启动绑定复测（不回退为普通测评）`,
                            `Scheduled ${retestTaskMeta.due_date} · Launch bound retest directly`,
                          )
                        : label(
                            "点击下方按钮直接启动该任务的独立复测场次（不回退为普通测评）",
                            "Launch the bound independent retest attempt directly",
                          )}
                    </span>
                    {retestError ? (
                      <div
                        className="ib-v5-inline-error"
                        role="alert"
                        data-testid="chat-retest-error"
                      >
                        {retestError}
                      </div>
                    ) : null}
                  </div>
                  <div className="ib-v5-retest-banner-actions">
                    <button
                      type="button"
                      className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
                      data-testid="chat-retest-launch-btn"
                      disabled={retestLaunching}
                      onClick={() => void handleLaunchBoundRetest()}
                    >
                      {retestLaunching
                        ? label("正在创建复测…", "Starting retest…")
                        : label("开始复测", "Start Retest")}
                    </button>
                    <Link to="/twin" className="ib-v5-btn ib-v5-btn--sm">
                      {label("查看备战档案", "Open Prep Dossier")}
                    </Link>
                    <button
                      type="button"
                      className="ib-v5-btn ib-v5-btn--sm"
                      onClick={() => removeQuery("retest_task_id")}
                    >
                      {label("收起", "Dismiss")}
                    </button>
                  </div>
                </div>
              ) : null}

              {githubConnectedNotice ? (
                <div className="cp-cfg-secret-alert" role="status">
                  <span>
                    {label(
                      "GitHub 授权已连接成功！你可以直接说“列出我的 GitHub 仓库并导入”来勾选私有或公开项目。",
                      "GitHub connected! Ask to list your GitHub repositories to import public or private projects.",
                    )}
                  </span>{" "}
                  <button
                    type="button"
                    className="cp-cfg-card__ghost"
                    onClick={() => {
                      setGithubConnectedNotice(false);
                      setInput(label("列出我的 GitHub 仓库，我要导入项目", "List my GitHub repositories to import"));
                    }}
                  >
                    {label("一键填入指令", "Fill Prompt")}
                  </button>{" "}
                  <button
                    type="button"
                    className="cp-cfg-card__ghost"
                    onClick={() => setGithubConnectedNotice(false)}
                  >
                    {label("关闭", "Dismiss")}
                  </button>
                </div>
              ) : null}

              {isMinimalEmpty && (() => {
                const isColdStart =
                  heroStage.loaded &&
                  !heroStage.hasProjects &&
                  !heroStage.hasJd &&
                  !heroStage.todayTask &&
                  !heroStage.hasHistory &&
                  heroStage.evidenceTotal === 0;
                const profileResolved = resolveSkillAlias("profile", availableSkills);
                const profileSkill = profileResolved.skill ?? getBuiltinSkill("grill", availableSkills);
                const planSkill = getBuiltinSkill("plan", availableSkills);
                const drillResolved = resolveSkillAlias("drill", availableSkills);
                const drillSkill = drillResolved.skill;
                const mobileGrillSkill =
                  availableSkills.find((sk) => sk.id === "grill") ??
                  FEATURED_EMPTY_SKILLS.find((sk) => sk.id === "grill");
                return (
                  <section
                    className="ia-minimal-hero cp-v5-empty-hero ib-v32-airy-empty-hero"
                    data-testid="minimal-chat-hero"
                    data-hero-stage={!heroStage.loaded ? "loading" : isColdStart ? "cold_start" : "personalized"}
                    aria-label={label("开始对话", "Start conversation")}
                  >
                    <ChatFountainPenDoodle compact={isMobileViewport} />
                    <h1 className="ib-v32-empty-greeting">
                      <span className="ib-v32-greeting-wrap">
                        {!isMobileViewport && <WarmBrushHighlight />}
                        <span>
                          {label(
                            isMobileViewport ? "今天想练哪一段项目？" : "今天想练哪一段项目或追问？",
                            isMobileViewport ? "Which project shall we drill aloud?" : "What project or follow-up shall we practice today?",
                          )}
                        </span>
                      </span>
                    </h1>
                    {isMobileViewport && (
                      <>
                        <p className="ib-v33-mob-empty-sub">
                          {label("说说项目里最难的一次取舍，为什么这样选？", "Talk through a tough decision and why you made it.")}
                        </p>
                        <div className="ib-v33-mob-hero-pills" data-testid="empty-hero-core-skills">
                          <button
                            type="button"
                            data-testid="hero-skill-grill"
                            disabled={!mobileGrillSkill}
                            onClick={() => mobileGrillSkill && handleSelectSkill(mobileGrillSkill)}
                          >
                            <span>{label("项目追问", "Project")}</span>
                          </button>
                          <button type="button" data-testid="hero-voice-call-pod-btn" onClick={openVoicePractice}>
                            <span>{label("语音模考", "Voice mock")}</span>
                          </button>
                          <button type="button" data-testid="hero-skill-exam" onClick={() => navigate("/exam")}>
                            <span>{label("随身速测", "Quick test")}</span>
                          </button>
                        </div>
                      </>
                    )}

                    {isColdStart ? (
                      <button
                        type="button"
                        className="cp-hero-cold-cta ib-v32-subtle-intake-link"
                        data-testid="empty-hero-profile-cta"
                        onClick={() => {
                          if (profileSkill) handleSelectSkill(profileSkill, undefined, profileResolved.defaultParams);
                        }}
                      >
                        <SkillIcon icon="folder-git" size={14} />
                        <span>
                          {label(
                            "粘贴简历或选一个目标岗位，30 秒建档 →",
                            "Paste a resume or pick a role to build your profile →",
                          )}
                        </span>
                      </button>
                    ) : (
                      (heroStage.todayTask || heroStage.topGap) && (
                        <button
                          type="button"
                          className="cp-hero-prep-capsule ib-v32-prep-capsule"
                          data-testid="empty-hero-prep-capsule"
                          onClick={() => {
                            if (heroStage.todayTask && planSkill) {
                              handleSelectSkill(
                                planSkill,
                                english
                                  ? `Let's start today's prep task: ${heroStage.todayTask.title}`
                                  : `开始今日备战任务：${heroStage.todayTask.title}`,
                              );
                            } else if (heroStage.topGap && drillSkill) {
                              handleSelectSkill(
                                drillSkill,
                                english
                                  ? `Run a targeted weakness drill on ${heroStage.topGap.name}`
                                  : `针对我当前薄弱项「${heroStage.topGap.name}」进行专项突破`,
                                drillResolved.defaultParams,
                              );
                            }
                          }}
                        >
                          <span className="cp-hero-capsule-dot" aria-hidden="true" />
                          <span className="cp-hero-capsule-text">
                            {heroStage.todayTask
                              ? `${heroStage.todayTask.title}${heroStage.todayTask.est_minutes ? ` · ${heroStage.todayTask.est_minutes}m` : ""}`
                              : heroStage.topGap
                                ? `${heroStage.topGap.name}${heroStage.topGap.level != null && heroStage.topGap.target_level != null ? ` (L${heroStage.topGap.level} → L${heroStage.topGap.target_level})` : ""}`
                                : ""}
                          </span>
                          <span className="cp-hero-capsule-arrow" aria-hidden="true">→</span>
                        </button>
                      )
                    )}
                  </section>
                );
              })()}

              {invalidId && (
                <p role="alert">
                  {t("interview.conversation.invalid")}{" "}
                  <Link to="/chat?new=1">{t("interview.conversation.new")}</Link>
                </p>
              )}
              {readError && (
                <ErrorNotice
                  error={readErrorDetail ?? readError}
                  onRetry={() => void refresh().catch(() => {})}
                />
              )}
              {sessionId && !session && !readError && (
                <p role="status">{t("interview.conversation.loading")}</p>
              )}
              {session?.status === "ended" && (
                <div className="ia-chat-actions">
                  <p>{t("interview.conversation.ended")}</p>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void perform(async () => {
                        await api.patch(sessionPath(session.id), { status: "active" });
                        await moveTo(session.id);
                      })
                    }
                  >
                    {t("interview.conversation.resume")}
                  </button>
                </div>
              )}

              {replaceWorkflow && (
                <Card title={t("interview.workflow.replace")}>
                  <p>{t("interview.workflow.replaceHint")}</p>
                  <div className="ia-chat-actions">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        const next = replaceWorkflow;
                        setReplaceWorkflow(undefined);
                        void start(next, externalTopic, true, requestedWorkflow(input) === next);
                      }}
                    >
                      {t("interview.workflow.switch")}
                    </button>
                    <button type="button" onClick={() => setReplaceWorkflow(undefined)}>
                      {t("interview.cancel")}
                    </button>
                  </div>
                </Card>
              )}

              {messages.map((message, index) => {
                if (message.role === "user")
                  return (
                    <article
                      className="ia-chat-user"
                      key={message.id}
                      aria-label={t("interview.message.mine")}
                    >
                      <div className="cp-user-bubble-body">
                        {message.attachments?.length ? (
                          <div className="cp-user-attachments" data-testid="user-message-attachments">
                            {message.attachments.map((att, attIdx) => (
                              <span key={`${att.name}:${attIdx}`} className="cp-user-attach-chip">
                                <KitIcon name={att.kind === "image" ? "file" : "paperclip"} size={12} />
                                <span>{att.name}</span>
                                <small>
                                  {attachmentLabel(att, english)}
                                </small>
                              </span>
                            ))}
                          </div>
                        ) : null}
                        <p>{message.content}</p>
                      </div>
                      <span aria-hidden="true">{t("interview.message.me")}</span>
                    </article>
                  );
                const user =
                  index > 0 && messages[index - 1].request_id === message.request_id
                    ? messages[index - 1]
                    : undefined;
                const intent =
                  !user?.workflow &&
                  user?.agent_role &&
                  parsePrompt(user.content, user.agent_role).intent;
                const role = roles.find((item) => item.id === message.agent_role);
                const roleTitle = message.voice_generation
                  ? (message.voice_generation === "llm"
                      ? label("口述练习 · 面试官", "Practice interviewer")
                      : label("口述练习 · 题单", "Practice questions"))
                  : (role && t("interview.role." + role.id)) ?? t("interview.assistant");
                const inventory = message.library_inventory;
                const { citations, text } = presentMessage(message, index);
                const allBlocks = message.blocks ?? [];
                const primaryVisualBlocks = allBlocks.filter(
                  (blk) => !POST_PROSE_BLOCK_TYPES.has(blk.type),
                );
                const postProseBlocks = allBlocks.filter((blk) =>
                  POST_PROSE_BLOCK_TYPES.has(blk.type),
                );
                const modelName = message.model || message.trace?.model || "";
                const durationLabel = formatTrustDuration(
                  message.trace?.duration_ms ?? message.trace?.totalMs,
                );
                const cacheHitRate = message.trace?.prefix_cache?.cache_hit_rate;
                const cacheHitBadge =
                  typeof cacheHitRate === "number" && cacheHitRate > 0
                    ? ` · ${Math.round(cacheHitRate * 100)}% cached`
                    : "";
                const matchedUserPressure = user ? matchPressureIntent(user.content) : null;
                const showInlinePressure =
                  message.status !== "generating" &&
                  (Boolean(message.pressure_control?.open_widget) ||
                    Boolean(matchedUserPressure?.open_widget));
                const showInlineReference = isQuestionLinkedReply(message, user);
                const untrustedUrlSources = (message.sources ?? []).filter(
                  (src) =>
                    Boolean(src.untrusted) ||
                    src.source_authority === "UNTRUSTED_SOURCE_V1" ||
                    src.kind === "inline_url_context" ||
                    src.provenance === "inline_url",
                );
                const hasMoreActions = Boolean(
                  text && !message.workflow && !isActionReply(message) && message.status === "completed" && sessionId,
                );
                const coach = message.status === "completed" ? {
                  messageId: message.id,
                  muted: coachFeedbackMuted,
                  onRetake: () => setManualRetakeMsgId((cur) => (cur === message.id ? null : message.id)),
                  onToggle: sessionId ? () => void handleToggleCoachFeedback() : undefined,
                } : undefined;
                const compactCoach = isMobileViewport && sessionId ? coach : undefined;
                const copyLabel =
                  copiedMessageId === message.id
                    ? label("已复制", "Copied")
                    : copyFailedMessageId === message.id
                      ? label("请手动复制", "Copy failed")
                      : label("复制", "Copy");
                const listenLabel = label("听口语要点", "Listen");
                const voiceSource = speakingMessageId === message.id && chatTts.state.degradedToBrowser && (
                  <span className="cp-chat-tts-badge">{label("浏览器语音", "Browser TTS")}</span>
                );

                return (
                  <article
                    id={"study-message-" + message.id}
                    className="ia-chat-assistant"
                    key={message.id}
                    aria-label={roleTitle}
                  >
                    <header>
                      <span className="ia-chat-card-icon">
                        <KitIcon name="target" size={16} />
                      </span>
                      <strong>{roleTitle}</strong>
                      {message.status !== "generating" && (
                        <small
                          className="ia-chat-message-ref cp-tabular"
                          data-status={message.status}
                        >
                          {message.status === "completed"
                            ? label("已回复", "Answered")
                            : message.status === "interrupted"
                              ? label("已中断", "Interrupted")
                              : label("生成失败", "Failed")}
                        </small>
                      )}
                    </header>

                    <ProcessTimeline
                      message={message}
                      english={english}
                      fallbackStageLabel={
                        message.status === "generating"
                          ? replyProgress(message.trace?.stage, english, t("interview.message.preparing"))
                          : undefined
                      }
                    />

                    {message.status !== "generating" && message.nl_bound_project && (
                      <div
                        className="cp-live-tools-strip"
                        data-testid={`nl-bound-project-chip-${message.id}`}
                      >
                        <span className="cp-live-tool-pill is-done">
                          {label(
                            `🔗 已自动关联项目：${message.nl_bound_project.name}`,
                            `🔗 Auto-linked project: ${message.nl_bound_project.name}`,
                          )}
                        </span>
                        {user?.content && !message.workflow && (
                          <button
                            type="button"
                            className="ial-button"
                            data-testid={`nl-unbind-retry-${message.id}`}
                            disabled={busy || unavailable || Boolean(generating)}
                            onClick={() =>
                              void sendMessage(user.content, message.agent_role || "coach", {
                                disableNlProjectBind: true,
                                modelId: selectedModel?.id,
                              })
                            }
                          >
                            {label("不关联项目重新回答", "Retry without project")}
                          </button>
                        )}
                      </div>
                    )}

                    {message.status !== "generating" && untrustedUrlSources.length > 0 && (
                      <div
                        className="cp-live-tools-strip"
                        data-testid={`untrusted-url-strip-${message.id}`}
                      >
                        <span
                          className="cp-live-tool-pill"
                          data-testid="untrusted-external-source-badge"
                        >
                          {label("外部网页·未验证", "External Web · Unverified")}
                        </span>
                        {untrustedUrlSources.map((src, uIdx) => (
                          <span key={`${src.id}:${uIdx}`} className="cp-live-tools-label">
                            {src.label}
                          </span>
                        ))}
                      </div>
                    )}

                    {message.status === "completed" && primaryVisualBlocks.length > 0 ? (
                      <TeachingLayoutComposer
                        messageId={message.id}
                        blocks={primaryVisualBlocks}
                        sources={message.sources ?? []}
                        onRetest={(topic) => open("exam", topic)}
                        sessionId={sessionId}
                        onStartMock={(dur) => handleStartBattlegroundMock(dur)}
                      />
                    ) : null}

                    {text && (
                      <div className="ia-chat-prose">
                        <ReplyProse
                          text={text}
                          streaming={message.status === "generating"}
                          allowLinks={false}
                        />
                      </div>
                    )}

                    {showInlinePressure && (
                      <InlinePressureCard
                        pressure={pressure}
                        onPressureChange={updatePressure}
                        interruptEnabled={interruptEnabled}
                        onInterruptEnabledChange={updateInterruptEnabled}
                        requestedMode={
                          message.pressure_control?.requested_mode ??
                          matchedUserPressure?.requested_mode
                        }
                        messageId={message.id}
                      />
                    )}

                    {message.secret_redacted ? (
                      <div className="cp-cfg-secret-alert" role="status">
                        {label(
                          "安全提示：检测到你在消息中粘贴了敏感密钥，服务端已在入库前自动脱敏拦截。请使用下方加密安全卡片填写。",
                          "Security notice: raw credentials were automatically scrubbed before storage. Please use the masked secret card below.",
                        )}
                      </div>
                    ) : null}

                    {message.status !== "generating" && message.project_import ? (
                      <ProjectImportCard
                        payload={message.project_import}
                        onImported={() => void refresh().catch(() => {})}
                      />
                    ) : null}

                    {message.status !== "generating" && message.policy_cards?.length ? (
                      <div className="cp-cfg-stack">
                        {message.policy_cards.map((pCard, pIdx) => (
                          <PolicyDecisionCard
                            key={`${message.id}-pdc-${pIdx}`}
                            card={pCard}
                            disabled={unavailable}
                            onClientEffects={(effs) => dispatchChatClientEffects(effs)}
                            onMutated={() => void refresh().catch(() => {})}
                          />
                        ))}
                      </div>
                    ) : null}
                    {message.status !== "generating" && message.config_cards?.length ? (
                      <div className="cp-cfg-stack">
                        {message.config_cards.map((cfgCard, cfgIdx) => (
                          <PolicyDecisionCard
                            key={`${message.id}-cfg-${cfgIdx}`}
                            card={cfgCard}
                            disabled={unavailable}
                            onClientEffects={(effs) => dispatchChatClientEffects(effs)}
                            onMutated={() => void refresh().catch(() => {})}
                          />
                        ))}
                      </div>
                    ) : null}

                    {showInlineReference && (
                      <InlineReferenceCard message={message} isDeveloper={isDeveloper} />
                    )}

                    {inventory && (
                      <LibraryInventoryCard
                        inventory={inventory}
                        select={pickQuestion}
                        disabled={unavailable || busy || !!generating}
                      />
                    )}

                    {message.status === "completed" &&
                      !text &&
                      !message.tool_proposals?.length &&
                      !message.config_cards?.length && (
                        <p>{message.blocks?.[0]?.summary || t("interview.message.empty")}</p>
                      )}

                    {message.status === "completed" && postProseBlocks.length > 0 ? (
                      <TeachingLayoutComposer
                        messageId={message.id}
                        blocks={postProseBlocks}
                        sources={message.sources ?? []}
                        onRetest={(topic) => open("exam", topic)}
                        sessionId={sessionId}
                        onStartMock={(dur) => handleStartBattlegroundMock(dur)}
                      />
                    ) : null}

                    {message.status === "completed" && message.tool_proposals?.length ? (
                      <div className="cp-hitl-stack">
                        {message.tool_proposals.map((prop) => (
                          <PolicyDecisionCard
                            key={prop.invocation_id}
                            proposal={prop}
                            disabled={unavailable}
                            onClientEffects={(effs) => dispatchChatClientEffects(effs)}
                            onUpdated={() => void refresh().catch(() => {})}
                          />
                        ))}
                      </div>
                    ) : null}

                    {message.status === "completed" && message.memory_events?.length ? (
                      <MemoryWritePill
                        events={message.memory_events}
                        onOpenMemory={() =>
                          canInspectPrompt
                            ? openInspector("prompt", message.id)
                            : navigate("/library/memory")
                        }
                        onMutated={() => void refresh().catch(() => {})}
                      />
                    ) : null}

                    {(message.status === "failed" || message.status === "interrupted") && (() => {
                      const isImportParseFailure =
                        message.trace?.error_kind === "import_parse_failed" ||
                        message.trace?.error_kind === "import_parse_error" ||
                        message.error_detail?.retryable === false;
                      const canRetryReply =
                        index === messages.length - 1 && !busy && !unavailable && !isImportParseFailure;
                      return (
                        <div role="status">
                          {message.error_detail ? (
                            <ErrorNotice
                              error={message.error_detail}
                              compact
                              onRetry={canRetryReply ? () => void changeReply(message, "retry") : undefined}
                            />
                          ) : (
                            <>
                              <p>
                                {message.error ||
                                  (message.status === "interrupted"
                                    ? t("interview.message.stopped")
                                    : t("interview.message.failed"))}
                              </p>
                              {index === messages.length - 1 && (
                                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
                                  {!isImportParseFailure && (
                                    <button
                                      type="button"
                                      disabled={busy || unavailable}
                                      onClick={() => void changeReply(message, "retry")}
                                    >
                                      {t("interview.message.retry")}
                                    </button>
                                  )}
                                  {/未配置|模型|model|unavailable|api\s*key|vision|视觉/i.test(message.error || "") && (
                                    <Link
                                      to="/settings?tab=models"
                                      className="ia-secondary"
                                      data-testid="chat-error-models-settings-link"
                                      style={{ display: "inline-flex", alignItems: "center", padding: "6px 12px", borderRadius: 8, textDecoration: "none", fontSize: 13 }}
                                    >
                                      {label("前往模型设置 →", "Configure Model →")}
                                    </Link>
                                  )}
                                </div>
                              )}
                            </>
                          )}
                        </div>
                      );
                    })()}

                    {!!citations?.length && (
                      <details className="ia-chat-sources ib-v32-chat-sources">
                        <summary className="ib-v32-evidence-pill">
                          {label(
                            `参考资料与范围说明 · ${citations.length} 条 ▾`,
                            `References · ${citations.length} ▾`,
                          )}
                        </summary>
                        <ul>
                          {citations.map((source, sourceIndex) => (
                            <li key={source.kind + ":" + source.id + ":" + sourceIndex}>
                              <CitationSourceItem source={source} isDeveloper={isDeveloper} />
                            </li>
                          ))}
                        </ul>
                      </details>
                    )}

                    {intent &&
                      !(inventory && intent === "questions") &&
                      user &&
                      message.status !== "generating" && (
                        <div className="ia-chat-tools">
                          {renderPanel(
                            { intent, topic: user.content },
                            message.status === "completed" ? message : undefined,
                          )}
                        </div>
                      )}

                    {message.status !== "generating" && (
                      <footer className="ia-minimal-reply-footer" data-mobile={isMobileViewport || undefined}>
                        <div className="ia-minimal-reply-actions">
                          {text && (
                            <button
                              type="button"
                              className="ia-minimal-action-btn"
                              aria-label={copyLabel}
                              title={copyLabel}
                              onClick={() => void copyReplyText(message.id, text)}
                            >
                              <KitIcon name={copiedMessageId === message.id ? "check" : "clipboard"} size={isMobileViewport ? 16 : 13} />
                              <span className="ia-copy-label">{copyLabel}</span>
                            </button>
                          )}
                          {text && message.status === "completed" && (
                            <button
                              type="button"
                              className={`ia-minimal-action-btn cp-chat-tts-btn${speakingMessageId === message.id ? " is-speaking" : ""}`}
                              data-testid={`message-tts-toggle-${message.id}`}
                              aria-label={speakingMessageId === message.id ? undefined : listenLabel}
                              aria-pressed={speakingMessageId === message.id}
                              onClick={() => handleToggleMessageTts(message.id, text)}
                            >
                              {speakingMessageId === message.id ? (
                                <span>
                                  {chatTts.state.speaking || chatTts.state.ttfaMs !== null
                                    ? label("⏹ 停止播报", "⏹ Stop")
                                    : label("取消朗读", "Cancel")}
                                </span>
                              ) : (
                                <>
                                  {isMobileViewport && <KitIcon name="play" size={16} />}
                                  <span className="ia-action-full">{listenLabel}</span>
                                  <span className="ia-action-short">{label("朗读", "Listen")}</span>
                                </>
                              )}
                              {!isMobileViewport && voiceSource}
                            </button>
                          )}
                          {audioMessageId === message.id && chatTts.state.failure && (
                            <span role="status" className="cp-chat-tts-notice">
                              {chatTts.state.failure === "busy"
                                ? label("其他内容正在朗读，请稍后再试。", "Another voice is playing. Try again shortly.")
                                : chatTts.state.failure === "empty"
                                  ? label("这条消息没有可朗读的文字。", "No text to read in this message.")
                                  : label("语音不可用，请阅读文字或检查语音设置。", "Audio unavailable. Read the text or check your voice settings.")}
                            </span>
                          )}
                          {text && !message.workflow && message.status === "completed" && sessionId && (
                            <SaveNote sessionId={sessionId} messageId={message.id} history={noteJobs} />
                          )}
                          {coach && !compactCoach && <ReplyCoachActions coach={coach} />}
                          {message.status === "completed" && sessionId && (
                            <MessageFeedbackBar
                              sessionId={sessionId}
                              messageId={message.id}
                              initial={message.feedback ?? null}
                              traceId={
                                message.trace?.otel_trace_id ??
                                (typeof message.trace?.correlation_id === "string"
                                  ? message.trace.correlation_id
                                  : null) ??
                                message.trace?.trace_short_code ??
                                null
                              }
                              contextSummary={{
                                active_mode: session?.active_mode ?? "free",
                                model: modelName || null,
                                prompt_bundle_version: message.trace?.prompt_debug?.version ?? null,
                                tool_count: Array.isArray(
                                  (message.trace?.agent_react as { steps?: unknown[] } | undefined)
                                    ?.steps,
                                )
                                  ? (message.trace?.agent_react as { steps: unknown[] }).steps.length
                                  : 0,
                              }}
                              english={english}
                              renderVoiceTrigger={(onText) => (
                                <HoldToTalkButton
                                  variant="compact"
                                  english={english}
                                  onTranscript={onText}
                                  testId={`feedback-voice-${message.id}`}
                                />
                              )}
                            />
                          )}
                          {(hasMoreActions || compactCoach) && (
                            <ReplyMoreMenu
                              onSelect={hasMoreActions ? (action) => open(action, undefined, message.id) : undefined}
                              coach={compactCoach}
                            />
                          )}
                        </div>
                        {isMobileViewport && voiceSource}
                        {canInspectPrompt ? (
                          <button
                            type="button"
                            className="ia-minimal-reply-meta cp-tabular"
                            data-testid={`reply-prompt-meta-${message.id}`}
                            onClick={() => openInspector("prompt", message.id)}
                            title={label("查看当轮 Prompt 拼装明细", "Inspect turn Prompt Assembly")}
                          >
                            {modelName || roleTitle}
                            {durationLabel ? ` · ${durationLabel}` : ""}
                            {cacheHitBadge}
                            {" · "}
                            {label("查看当轮 Prompt ↗", "View turn Prompt ↗")}
                          </button>
                        ) : (
                          <span className="ia-minimal-reply-meta cp-tabular">
                            {modelName || roleTitle}
                            {durationLabel ? ` · ${durationLabel}` : ""}
                          </span>
                        )}
                      </footer>
                    )}
                    {manualRetakeMsgId === message.id && (
                      <div className="cp-manual-retake-wrap">
                        <CoachRetakeCard
                          sessionId={sessionId}
                          language={english ? "en" : "zh-CN"}
                          block={{
                            type: "coach_retake_card",
                            title: label("改口重练建议", "Coach Retake Card"),
                            content_points: [
                              label(
                                "先给出核心结论与量化依据，再展开架构取舍与个人主导细节。",
                                "Lead with core conclusion & metrics, then trade-offs and personal ownership.",
                              ),
                            ],
                            evidence_anchors: (message.sources ?? [])
                              .map((s) => s.label)
                              .filter(Boolean)
                              .slice(0, 3),
                            force_retake: true,
                          }}
                        />
                      </div>
                    )}
                  </article>
                );
              })}

              {sessionId &&
                activeStaging?.items?.length &&
                latest &&
                !generating &&
                !unavailable &&
                !activeStaging.committed_at ? (
                <div className="cp-guided-step-bar" data-testid="guided-import-action-bar">
                  {(() => {
                    const items = activeStaging.items;
                    const curIdx = Math.max(0, Math.min(items.length - 1, activeStaging.active_index ?? 0));
                    const curItem = items[curIdx];
                    const coveredCount = items.filter((it) => it.teach_status === "covered").length;
                    const isFreshImport =
                      Boolean((activeStaging as ImportStagingState & { just_imported?: boolean }).just_imported) ||
                      (coveredCount === 0 && items[0]?.teach_status === "pending");
                    const nextIdx = items.findIndex((it, idx) => idx > curIdx && it.teach_status !== "covered");
                    const selectedCount = items.filter((it) => it.selected_to_save && !it.saved_question_id).length;
                    return (
                      <>
                        {activeStaging.parse_mode === "ocr_fallback" && (
                          <span className="cp-import-mode-chip is-ocr_fallback">
                            {label("OCR 文字识别", "OCR Text Recognition")}
                          </span>
                        )}
                        {isFreshImport ? (
                          <>
                            <button
                              type="button"
                              className="cp-guided-action-btn is-primary"
                              disabled={busy}
                              onClick={() => void handleSelectImportQuestion(0, items[0])}
                            >
                              {label("精讲第 1 题 →", "Explain Q1 →")}
                            </button>
                            <button
                              type="button"
                              className="cp-guided-action-btn"
                              disabled={busy}
                              onClick={() => void handleStartImportGrill()}
                            >
                              {label("/grill 拷打", "/grill Probe")}
                            </button>
                            <button
                              type="button"
                              className="cp-guided-action-btn"
                              disabled={busy}
                              onClick={() => void handleStartImportMock()}
                            >
                              {label("模拟面试", "Mock Interview")}
                            </button>
                            <button
                              type="button"
                              className="cp-guided-action-btn"
                              disabled={busy}
                              onClick={() => void handleOpenCommitCard()}
                            >
                              {label(`勾选入库 (${selectedCount})`, `Save to Bank (${selectedCount})`)}
                            </button>
                          </>
                        ) : (
                          <>
                            {nextIdx >= 0 ? (
                              <button
                                type="button"
                                className="cp-guided-action-btn is-primary"
                                disabled={busy}
                                onClick={() => void handleAdvanceImportQuestion()}
                              >
                                {label(
                                  `继续讲第 ${items[nextIdx].order_no} 题 →`,
                                  `Next: Question ${items[nextIdx].order_no} →`,
                                )}
                              </button>
                            ) : (
                              <button
                                type="button"
                                className="cp-guided-action-btn is-primary"
                                disabled={busy}
                                onClick={() => void handleOpenCommitCard()}
                              >
                                {label("全部讲完 · 勾选入库 →", "All covered · Save to Bank →")}
                              </button>
                            )}
                            {curItem && !curItem.saved_question_id && (
                              <button
                                type="button"
                                className={`cp-guided-action-btn${curItem.selected_to_save ? " is-selected" : ""}`}
                                disabled={busy}
                                onClick={() => void handleToggleSelectCurrentImport()}
                              >
                                {curItem.selected_to_save
                                  ? label(`✓ 第 ${curItem.order_no} 题已待入库`, `✓ Q${curItem.order_no} queued`)
                                  : label(`+ 勾选第 ${curItem.order_no} 题入库`, `+ Queue Q${curItem.order_no}`)}
                              </button>
                            )}
                            {curItem && (
                              <button
                                type="button"
                                className="cp-guided-action-btn"
                                disabled={busy}
                                onClick={() => {
                                  put(
                                    english
                                      ? `Let me try answering Question ${curItem.order_no} ("${curItem.title}"): `
                                      : `我来试答第 ${curItem.order_no} 题（${curItem.title}）：`,
                                  );
                                  composerTextareaRef.current?.focus?.();
                                }}
                              >
                                {label("我来试答这题", "Try answering")}
                              </button>
                            )}
                            <button
                              type="button"
                              className="cp-guided-action-btn"
                              disabled={busy}
                              onClick={() => void handleOpenCommitCard()}
                            >
                              {label(`勾选入库确认 (${selectedCount})`, `Review & Save (${selectedCount})`)}
                            </button>
                          </>
                        )}
                      </>
                    );
                  })()}
                </div>
              ) : null}

              {sessionId &&
                activeStaging?.items?.length &&
                (commitCardOpen || activeStaging.show_commit_card) ? (
                <InChatBankCommitCard
                  sessionId={sessionId}
                  staging={activeStaging}
                  onUpdated={(next) => {
                    setStagingOverride(next);
                    void refresh().catch(() => {});
                  }}
                  onStartExam={(topic) => open("exam", topic)}
                  onDismiss={() => {
                    setCommitCardOpen(false);
                    void patchImportStaging({ show_commit_card: false }).catch(() => {});
                  }}
                />
              ) : null}

              {sessionTasks.length > 0 && (
                <div className="ia-chat-live-tasks" data-testid="chat-live-exam-tasks">
                  {sessionTasks.map((task) => (
                    <InlineExamTaskCard
                      key={task.id}
                      task={task}
                      compact={Boolean(chatTaskBindings[task.id]?.compact)}
                      onToggleCompact={(next) =>
                        setTaskCompactInChat(task.id, next, { sessionId })
                      }
                    />
                  ))}
                </div>
              )}

              {activeHandoffTasks.length > 0 && (
                <div className="ia-chat-handoff-notices">
                  {activeHandoffTasks.map((task) => (
                    <div
                      key={`handoff:${task.id}`}
                      className="cp-bg-handoff-notice"
                      role="status"
                      data-testid="exam-background-handoff-notice"
                    >
                      <span className="cp-bg-handoff-notice-text">
                        <KitIcon name="sparkles" size={14} />
                        <span>
                          {label(
                            `组卷任务「${task.title}」已转入后台继续，完成后将在消息中心与本对话通知你，你可以继续正常提问。`,
                            `Exam task "${task.title}" moved to background. You'll be notified here and in Task Center when ready.`,
                          )}
                        </span>
                      </span>
                      <button
                        type="button"
                        className="cp-task-link-btn is-accent"
                        onClick={() => openTaskCenter("active", task.id)}
                      >
                        {label("查看思考流 ↗", "View trace ↗")}
                      </button>
                    </div>
                  ))}
                </div>
              )}

              {!mockGuideRun && showMockIntro && mockGuideElement}

              {question && (
                <AnswerQuestion
                  key={question.id}
                  question={question}
                  disabled={busy || !!generating || unavailable}
                  submit={async (answer) => {
                    const ok = await sendMessage(
                      "请按这道题评价我的作答，指出正确处、缺失项和原因。\n\n题目：" +
                        question.title +
                        "\n\n我的作答：" +
                        answer,
                      "interviewer",
                      { questionId: question.id, modelId: selectedModel?.id },
                    );
                    if (ok && active.current) {
                      setQuestion(undefined);
                      removeQuery("question");
                    }
                    return ok;
                  }}
                />
              )}

              {visiblePanel && (
                <div className="ia-chat-tools">
                  {renderPanel(visiblePanel)}
                  <button
                    type="button"
                    className="ia-chat-dismiss"
                    onClick={() => {
                      setPanel(undefined);
                      removeQuery("kind");
                    }}
                  >
                    {t("interview.panel.dismiss")}
                  </button>
                </div>
              )}

              {reports.map((id) => (
                <ReportCard
                  key={id}
                  id={id}
                  close={() => {
                    setHiddenReports((current) => [...current, id]);
                    if (id === report) removeQuery("report");
                  }}
                />
              ))}

              {params.has("report") && !report && (
                <p role="alert">{t("interview.report.invalid")}</p>
              )}
              {promptNeedsModel && !unavailable && (
                <p role="status">{label(
                  "已保留复盘问题，确认对话模型后会自动发送。",
                  "Your review question will be sent once the chat model is confirmed.",
                )}</p>
              )}
              {error && <ErrorNotice error={error} />}
            </div>
          </div>

          {pendingStudyQuote ? (
            <div className="cp-study-quote-chip" data-testid="study-composer-quote-chip">
              <div className="cp-study-quote-chip-main">
                <span className="cp-study-quote-chip-tag">
                  {pendingStudyQuote.action === "explain_with_live_source"
                    ? label("本机源码联动", "Live Source")
                    : pendingStudyQuote.action === "ask_diagram_node"
                      ? label("架构图节点", "Diagram Node")
                      : label("教材摘录", "Excerpt")}
                </span>
                <span className="cp-study-quote-chip-text" title={pendingStudyQuote.quotedText}>
                  {pendingStudyQuote.codeRef?.path
                    ? `${pendingStudyQuote.codeRef.path}${pendingStudyQuote.codeRef.symbol ? ` · ${pendingStudyQuote.codeRef.symbol}` : ""} — `
                    : ""}
                  {pendingStudyQuote.quotedText}
                </span>
              </div>
              <button
                type="button"
                className="cp-study-quote-chip-clear"
                data-testid="study-composer-quote-clear"
                aria-label={label("移除摘录引用", "Remove excerpt")}
                onClick={() => setPendingStudyQuote(null)}
              >
                <KitIcon name="close" size={14} />
              </button>
            </div>
          ) : null}
          {session?.active_mode === "voice_mock" ? (
            <button className="cp-voice-pod-launch-btn" type="button" onClick={openVoicePractice}>
              {label("继续口述练习 · 可打字回答", "Resume practice · voice or text")}
            </button>
          ) : <Composer
            key={sessionId ?? "new"}
            input={input}
            put={put}
            role={selectedRole}
            selectRole={showRole}
            palette={palette}
            togglePalette={(visible) => {
              setPalette(visible);
              if (!visible) removeQuery("palette");
            }}
            start={(id) => void start(id)}
            open={open}
            disabled={busy || unavailable || folderAuthorizing}
            submitting={uploadingImport || busy}
            running={!!generating}
            status={
              uploadingImport
                ? label("正在上传附件…", "Uploading attachments…")
                : busy
                  ? t("interview.saving")
                  : undefined
            }
            send={() => void send()}
            attachments={pendingFiles}
            onAddFiles={handleAddFiles}
            onRemoveFile={handleRemoveFile}
            fileInputRef={composerFileInputRef}
            activeSkill={activeSkill}
            activeSkills={activeSkills}
            availableSkills={availableSkills}
            skillParamsById={skillParamsById}
            onSelectSkill={(skill) => handleSelectSkill(skill)}
            onRemoveSkill={handleRemoveSkill}
            onClearSkill={handleClearSkill}
            onChangeSkillParam={handleChangeSkillParam}
            authorizedFolder={authorizedFolder}
            onAuthorizeFolder={handleAuthorizeFolder}
            onRevokeFolder={handleRevokeFolder}
            folderAuthorizing={folderAuthorizing}
            contextAttachments={contextAttachments}
            onAddContext={handleAddContext}
            onRemoveContext={handleRemoveContext}
            onTogglePinContext={handleTogglePinContext}
            selectedModel={selectedModel}
            onSelectModel={(model) => setModelChoice({ history: sessionModelId, model })}
            sessionId={sessionId}
            sessionModelId={sessionModelId ?? null}
            thinkingMode={thinkingMode}
            onChangeThinkingMode={handleChangeThinkingMode}
            interrupt={() => {
              if (generating) void changeReply(generating, "interrupt");
            }}
            mode={composerMode}
            onModeChange={handleModeChange}
            pressure={pressure}
            inspectorOpen={inspectorOpen}
            inspectorTab={inspectorTab}
            examActive={visiblePanel?.intent === "exam"}
            onToggleExam={() => {
              if (visiblePanel?.intent === "exam") setPanel(undefined);
              else open("exam");
            }}
            onStartMock={() => handleModeChange("mock")}
            placeholderOverride={
              hasActiveExamTask
                ? label(
                    "组卷正在后台流式生成，你随时可以继续发消息聊其他问题…",
                    "Exam is streaming in the background — feel free to keep asking questions…",
                  )
                : activeExamFocus
                  ? label(
                      activeExamFocus.orderNo
                        ? `针对第 ${activeExamFocus.orderNo} 题继续追问，或使用语音…`
                        : `直接问整场考试的复盘问题，或点选任意题目精讲…`,
                      activeExamFocus.orderNo
                        ? `Ask follow-ups on question ${activeExamFocus.orderNo}, or use voice…`
                        : `Ask about this exam, or choose any question…`,
                    )
                  : undefined
            }
            activeExamFocus={activeExamFocus}
            onReturnToExamReport={
              isSplitExamOpen && activeReportId ? () => setMobileSplitTab("report") : undefined
            }
            onClearExamFocus={activeExamFocus ? () => clearExamFocus() : undefined}
            mockMode={
              isMockAnswerActive && run
                ? {
                    active: true,
                    stageIndex: mockStageIndex,
                    totalStages: run.steps.length || 6,
                    stageName: mockStageName,
                    draftSaved: Boolean(input.trim()),
                    submitLabel: mockCanReanswerSameStage
                      ? label("补充回答", "Submit follow-up")
                      : label("提交回答", "Submit answer"),
                  }
                : undefined
            }
            showPaperSwallow={isMinimalEmpty}
            textareaRef={composerTextareaRef}
          />}
          {isMinimalEmpty && (
            <div className="cp-hero-below-stack">
              {heroCurriculum && Array.isArray(heroCurriculum.items) && heroCurriculum.items.length > 0 && (() => {
                const validLessons = heroCurriculum.items.filter(
                  (item) => item && typeof item.id === "number" && typeof item.title === "string" && item.title.trim().length > 0,
                );
                if (validLessons.length === 0) return null;
                const nextLesson =
                  validLessons.find((item) => item.mastery_status === "IN_PROGRESS") ??
                  validLessons[0];
                const cleanTitle = nextLesson.title.trim();
                const hasPrefix = /^(?:第\s*\d+\s*讲|Lesson\s*\d+|L\d+)/i.test(cleanTitle);
                const displayTitle =
                  !hasPrefix && nextLesson.order_no != null
                    ? `第 ${nextLesson.order_no} 讲 · ${cleanTitle}`
                    : cleanTitle;
                const basePath = nextLesson.last_study_session_id
                  ? `/chat/${nextLesson.last_study_session_id}`
                  : "/chat";
                const readHref = `${basePath}?study_note=${nextLesson.id}&tab=read`;
                const srsDueHref = `${basePath}?study_note=${nextLesson.id}&tab=srs&srs_filter=due`;
                const srsWeakHref = `${basePath}?study_note=${nextLesson.id}&tab=srs&srs_filter=weak`;
                const progSummary = heroProgress?.summary;
                const dueCount = progSummary?.due_cards ?? heroCurriculum.total_due_cards ?? 0;
                const weakCount = progSummary?.weak_cards_count ?? 0;
                const masteredCount = progSummary?.mastered_lessons ?? validLessons.filter((l) => l.mastery_status === "MASTERED").length;
                const totalLessonsCount = progSummary?.total_lessons ?? validLessons.length;
                return (
                  <div className="cp-hero-study-capsule" data-testid="hero-study-capsule">
                    <div className="cp-hero-study-left">
                      <span className="cp-hero-study-progress-pill cp-tabular" data-testid="hero-study-progress-pill">
                        {label(`精讲 ${masteredCount}/${totalLessonsCount}`, `${masteredCount}/${totalLessonsCount} mastered`)}
                      </span>
                      <Link
                        to={readHref}
                        className="cp-hero-study-main"
                        data-testid="hero-continue-study-btn"
                      >
                        <KitIcon name="book" size={15} />
                        <span>
                          {label(`继续精读：${displayTitle}`, `Continue Study: ${nextLesson.title}`)}
                        </span>
                      </Link>
                    </div>
                    <div className="cp-hero-study-right">
                      {dueCount > 0 ? (
                        <Link
                          to={srsDueHref}
                          className="cp-hero-study-srs-btn is-due cp-tabular"
                          data-testid="hero-due-srs-btn"
                        >
                          {label(`今日到期抽查 · ${dueCount} 张 →`, `Due SRS · ${dueCount} →`)}
                        </Link>
                      ) : null}
                      {weakCount > 0 ? (
                        <Link
                          to={srsWeakHref}
                          className="cp-hero-study-srs-btn is-weak cp-tabular"
                          data-testid="hero-weak-srs-btn"
                        >
                          {label(`薄弱项 · ${weakCount}`, `Weak · ${weakCount}`)}
                        </Link>
                      ) : null}
                    </div>
                  </div>
                );
              })()}
              {!isMobileViewport && (() => {
                const grillSkill =
                  availableSkills.find((sk) => sk.id === "grill") ??
                  FEATURED_EMPTY_SKILLS.find((sk) => sk.id === "grill");
                const examSkill =
                  availableSkills.find((sk) => sk.id === "exam") ??
                  FEATURED_EMPTY_SKILLS.find((sk) => sk.id === "exam");
                return (
                  <div
                    className="ib-v32-empty-pills ib-v32-below-composer-pills"
                    data-testid="empty-hero-core-skills"
                  >
                    {grillSkill && (
                      <button
                        type="button"
                        className="ib-v32-quick-pill"
                        data-testid="hero-skill-grill"
                        onClick={() => handleSelectSkill(grillSkill)}
                      >
                        <span>{label("项目追问", "Project Grill")}</span>
                      </button>
                    )}
                    <button
                      type="button"
                      className="ib-v32-quick-pill"
                      data-testid="hero-voice-call-pod-btn"
                      style={{
                        background: "var(--bg-surface)",
                        color: "var(--text-primary)",
                        border: "1px solid var(--border-hairline)",
                      }}
                      onClick={openVoicePractice}
                    >
                      <span>{label("全屏语音面", "Voice Mock")}</span>
                    </button>
                    {examSkill && (
                      <button
                        type="button"
                        className="ib-v32-quick-pill"
                        data-testid="hero-skill-exam"
                        onClick={() => handleSelectSkill(examSkill)}
                      >
                        <span>{label("实时出卷", "Live Exam")}</span>
                      </button>
                    )}
                    <button
                      type="button"
                      className="ib-v32-quick-pill"
                      data-testid="hero-debrief-panel-btn"
                      aria-haspopup="dialog"
                      ref={debriefTrigger}
                      style={{
                        background: "var(--bg-surface)",
                        color: "var(--text-primary)",
                        border: "1px solid var(--border-hairline)",
                      }}
                      onClick={() => setDebriefOpen(true)}
                    >
                      <span>{label("考后口述复盘", "Debrief")}</span>
                    </button>
                  </div>
                );
              })()}
            </div>
          )}
        </div>

        {isStudySplitOpen && (
          <>
            <SplitResizeHandle
              containerRef={workspaceSplitRef}
              ratio={chatSplitRatio}
              onRatioChange={setChatSplitRatio}
              onDraggingChange={setDraggingStudySplit}
              english={english}
            />
            <StudySplitPane
              noteId={studyNoteParamId}
              sectionId={studySectionParam}
              tab={studyTabParam}
              initialSrsFilter={studySrsFilterParam}
              masteryGate={activeMasteryGate}
              gateBusy={masteryGateBusy}
              onTabChange={handleStudyTabChange}
              onSelectLesson={handleSelectStudyLesson}
              onActiveSectionChange={handleStudySectionChange}
              onStartFreshSession={() => {
                const targetNoteId = loadedStudyNote?.id ?? studyNoteParamId;
                const q = new URLSearchParams();
                q.set("study_note", targetNoteId ? String(targetNoteId) : "open");
                q.set("tab", studyTabParam);
                navigate(`/chat?${q.toString()}`);
              }}
              onClose={closeStudyPane}
              onAsk={handleAskFromStudyPane}
              onStartMasteryGate={handleStartMasteryGate}
              onPeekMasteryGate={handlePeekMasteryGate}
              onAbortMasteryGate={handleAbortMasteryGate}
              onProgressChanged={handleStudyProgressChanged}
              repoScanAllowed={repoScanAllowed}
              liveDeviceOnline={liveDeviceOnline}
              cloudSourceAllowed={cloudSourceAllowed}
              english={english}
              onLoadedNoteMeta={handleLoadedStudyNoteMeta}
            />
          </>
        )}

        <ContextInspector
          open={inspectorOpen}
          tab={inspectorTab}
          onTabChange={setInspectorTab}
          onClose={closeInspector}
          inspectedMessage={inspectedMessage}
          onMemoryEvicted={() => {
            if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
              window.dispatchEvent(new Event("interview-context-changed"));
            }
          }}
        />
      </div>
      {voiceCallOpen && (
        <VoiceCallPod
          sessionId={sessionId}
          defaultDurationMinutes={voiceMockDuration}
          pressure={pressure}
          english={english}
          busy={busy || unavailable || !!generating}
          onClose={(acceptedId) => {
            setVoiceCallOpen(false);
            if (acceptedId) void moveTo(acceptedId);
          }}
        />
      )}
      {debriefOpen && (
        <div
          className="cp-debrief-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="cp-debrief-label"
        >
          <div className="cp-debrief-modal-card" ref={debriefCard}>
            <div className="cp-debrief-modal-head">
              <strong id="cp-debrief-label">{label("面试复盘", "Interview debrief")}</strong>
              <button
                type="button"
                className="ia-minimal-action-btn"
                data-testid="close-debrief-panel-btn"
                onClick={() => setDebriefOpen(false)}
              >
                {label("关闭", "Close")}
              </button>
            </div>
            <DebriefPanel
              sessionId={sessionId}
              english={english}
              onCommitted={() => {
                if (sessionId) void refresh().catch(() => {});
              }}
            />
          </div>
        </div>
      )}
    </section>
  );
}

const ReplyProse = memo(UnifiedProse);

export default function ChatWorkspace(props: Props) {
  const { sessionId: raw } = useParams();
  const sessionId = positiveId(raw);
  const liveTurn = useRef<LiveTurn>();
  useEffect(() => {
    if (liveTurn.current?.sessionId !== sessionId) liveTurn.current = undefined;
  }, [sessionId]);
  return (
    <Conversation
      key={getWorkspace() + ":" + (raw ?? "new")}
      {...props}
      liveTurn={liveTurn}
      sessionId={sessionId}
      invalidId={!!raw && !sessionId}
    />
  );
}
