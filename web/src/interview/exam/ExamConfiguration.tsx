import { examRequest, forgetExamRequest, type ExamRequest } from "./examRequest";
import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ApiError,
  api,
  normalizeError,
  workspaceStorageKey,
  type BackgroundTaskItem,
} from "../../api/client";
import { cleanCurriculumLessonTitle, curriculumApi } from "../../api/curriculum";
import { invalidateExamState, useAppQuery, useOptionalQueryClient } from "../../query/client";
import { interviewSetsQuery } from "../../query/keys";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { SkeletonRows } from "../kit/MotionFeedback";
import { ExamFormatMonolineGlyph, ExamTuningForkDoodle } from "../kit/ConsoleArtwork";
import { Icon, type IconName } from "../kit/Icon";
import { PrecisionStepper } from "../kit/PrecisionControls";
import { MobileStepper } from "../mobile/MobileStepper";
import { useIsMobile } from "../mobile/useMobileViewport";
import { SwipeCardDeck } from "../mobile/SwipeCardDeck";
import { LiquidSegmented, TactileButton } from "../kit/TactileControls";
import { triggerTactile } from "../kit/tactileFeedback";
import { useOnboarding } from "../onboarding/OnboardingContext";
import { usePackCapabilities } from "../packCapabilities";
import { InlineExamTaskCard } from "../tasks/InlineExamTaskCard";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import {
  attemptRouteStatuses,
  CANONICAL_FORMATS,
  errorMessage,
  examHref,
  positiveId,
  studyNoteHref,
  useCopy,
  type Attempt,
  type CanonicalQuestionFormat,
  type ExamMode,
  type ExamSource,
} from "./examState";
import "./exam.css";

type InterviewSet = { id: string; title: string; project_name?: string };
type SetsState =
  | { kind: "loading" }
  | { kind: "error"; error: ErrorLike }
  | { kind: "ready"; items: InterviewSet[] };

type FormatCardMeta = {
  key: CanonicalQuestionFormat;
  icon: IconName;
  zhName: string;
  enName: string;
  zhTag: string;
  enTag: string;
  zhDesc: string;
  enDesc: string;
  defaultCount: number;
};

const FORMAT_CARDS: readonly FormatCardMeta[] = [
  {
    key: "single_choice",
    icon: "target",
    zhName: "单选题",
    enName: "Single Choice",
    zhTag: "概念辨析单选",
    enTag: "Concept Check",
    zhDesc: "快速检验核心概念与边界判断",
    enDesc: "Fast core concept verification",
    defaultCount: 2,
  },
  {
    key: "multi_choice",
    icon: "check",
    zhName: "多选题",
    enName: "Multi Choice",
    zhTag: "架构权衡多选",
    enTag: "Trade-off Multi",
    zhDesc: "支持漏选按比例得分、错选 0 分",
    enDesc: "Partial credit on subset, 0 on wrong pick",
    defaultCount: 2,
  },
  {
    key: "fill_blank",
    icon: "sliders",
    zhName: "行内填空",
    enName: "Fill Blank",
    zhTag: "关键槽位填空",
    enTag: "Inline Slot",
    zhDesc: "句子或代码关键槽位补全，关键词+语义双轨",
    enDesc: "Inline slots with keyword + semantic scoring",
    defaultCount: 1,
  },
  {
    key: "spot_bug",
    icon: "bug",
    zhName: "情境排错 / 辨析",
    enName: "Trap & Diagnosis",
    zhTag: "隐患排错辨析",
    enTag: "Trap Diagnosis",
    zhDesc: "定位真实业务、方案或生产环境中的隐蔽陷阱",
    enDesc: "Pinpoint real-world workflow, case, or code traps",
    defaultCount: 1,
  },
  {
    key: "open",
    icon: "file",
    zhName: "自由问答",
    enName: "Open Response",
    zhTag: "架构深答题",
    enTag: "Deep Rubric Q&A",
    zhDesc: "Rubric 逐项证据深度评分",
    enDesc: "Deep rubric-based evidence evaluation",
    defaultCount: 1,
  },
  {
    key: "case_proposal",
    icon: "sparkles",
    zhName: "案例推演 / 方案",
    enName: "Case & Proposal",
    zhTag: "方案推演拆解",
    enTag: "Case Proposal",
    zhDesc: "结构化商业拆解、公文对策或业务落地方案写作",
    enDesc: "Structured MECE case analysis & proposal writing",
    defaultCount: 0,
  },
  {
    key: "code",
    icon: "code",
    zhName: "代码设计",
    enName: "Code & Design",
    zhTag: "代码实操",
    enTag: "Hands-on Coding",
    zhDesc: "手写核心状态机与工程算法片段",
    enDesc: "Write core state machines & snippets",
    defaultCount: 0,
  },
];

const DURATION_MIN = 5;
const DURATION_STEP = 5;
const DURATION_GEAR_STEPS = 18; // 5m .. 90m by 5m

function stepToMinutes(step: number): number {
  return DURATION_MIN + Math.min(DURATION_GEAR_STEPS - 1, Math.max(0, step)) * DURATION_STEP;
}

function minutesToStep(minutes: number): number {
  return Math.min(
    DURATION_GEAR_STEPS - 1,
    Math.max(0, Math.round((minutes - DURATION_MIN) / DURATION_STEP)),
  );
}

const DURATION_PRESETS = [15, 30, 45, 60] as const;
const NOTE_DURATION_PRESETS = [20, 25, 30, 45] as const;

// The shipped reviewed catalog can be entirely open-ended.
const BANK_MIX: Record<CanonicalQuestionFormat, number> = {
  single_choice: 0,
  multi_choice: 0,
  fill_blank: 0,
  spot_bug: 0,
  open: 3,
  case_proposal: 0,
  code: 0,
};

export function ExamConfiguration({
  sessionId,
  topic = "",
  skillKey,
  sourceNoteId,
  examPhase,
  embedded = false,
  onDismiss,
  onLiveExamStarted,
  onOpenVoiceMock,
}: {
  sessionId?: number;
  topic?: string;
  skillKey?: string;
  sourceNoteId?: number;
  examPhase?: "pre" | "post";
  embedded?: boolean;
  onDismiss?: () => void;
  onLiveExamStarted?: (task: BackgroundTaskItem) => void;
  onOpenVoiceMock?: (minutes: number) => void;
}) {
  const copy = useCopy();
  const isMobile = useIsMobile();
  const mobileError = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const [mobileExamMode, setMobileExamMode] = useState<"cards" | "voice">("cards");
  const [mobileVoiceMinutes, setMobileVoiceMinutes] = useState<10 | 15 | 25>(15);
  const [startingDeckId, setStartingDeckId] = useState<string | null>(null);
  const { state: onboardingState } = useOnboarding();
  const caps = usePackCapabilities({ onboarding: onboardingState });
  const defaultPracticalFmt = caps.canCodeIde
    ? (onboardingState?.workspace.default_practical_format ?? "code")
    : "case_proposal";
  const visibleFormatCards = caps.canCodeIde
    ? FORMAT_CARDS
    : FORMAT_CARDS.filter((card) => card.key !== "code" && card.key !== "spot_bug");
  const { tasks, launchLiveExamTask, openDrawer } = useTaskCenter();
  const [launchedTaskId, setLaunchedTaskId] = useState<string | null>(null);
  const [launchedFallbackTask, setLaunchedFallbackTask] = useState<BackgroundTaskItem | null>(null);
  const [mode, setMode] = useState<ExamMode>("test");
  const [source, setSource] = useState<ExamSource>("ai_live");
  const effectivePhase: "pre" | "post" | null = sourceNoteId ? (examPhase ?? "pre") : null;
  const [linkedNoteTitle, setLinkedNoteTitle] = useState<string>(() => topic.trim());
  // Industry defaults may arrive after the first click. They only describe
  // an untouched paper, never an edit to the user's chosen counts.
  const [customMix, setMix] = useState<Record<CanonicalQuestionFormat, number>>();
  const mix = customMix ?? (source === "bank" ? BANK_MIX : sourceNoteId ? {
    single_choice: 1,
    multi_choice: 1,
    fill_blank: caps.canCodeIde ? 0 : 1,
    spot_bug: caps.canCodeIde ? 1 : 0,
    open: 2,
    case_proposal: 0,
    code: 0,
  } : {
    single_choice: 2,
    multi_choice: 1,
    fill_blank: 1,
    spot_bug: caps.canCodeIde ? 1 : 0,
    open: caps.canCodeIde ? 1 : 2,
    case_proposal: defaultPracticalFmt === "case_proposal" ? 1 : 0,
    code: caps.canCodeIde && defaultPracticalFmt === "code" ? 1 : 0,
  });
  const [difficulty, setDifficulty] = useState(0);
  const [durationStep, setDurationStep] = useState(() => minutesToStep(sourceNoteId ? 25 : 30));
  const initialTopic = (topic || skillKey || "").slice(0, 120);
  const [query, setQuery] = useState(initialTopic);
  const [boundSkillKey, setBoundSkillKey] = useState<string | null>(() => {
    const clean = (skillKey || "").trim();
    return clean ? clean : null;
  });

  useEffect(() => {
    if (!sourceNoteId) return;
    let alive = true;
    void curriculumApi
      .getNoteDetail(sourceNoteId)
      .then((detail) => {
        if (!alive) return;
        const cleanTitle = (cleanCurriculumLessonTitle(detail.title) || detail.title || "").slice(0, 120);
        if (cleanTitle) {
          setLinkedNoteTitle(cleanTitle);
          setQuery((prev) => (prev.trim() ? prev : cleanTitle));
        }
        if (detail.domain_id && detail.domain_id.trim()) {
          setBoundSkillKey((prev) => prev || detail.domain_id!.trim());
        }
      })
      .catch(() => {
        /* Fallback to URL params if lesson metadata fails to fetch */
      });
    return () => {
      alive = false;
    };
  }, [sourceNoteId]);
  const queryClient = useOptionalQueryClient();
  const [setId, setSetId] = useState("");
  const setsQuery = useAppQuery({
    ...interviewSetsQuery<InterviewSet>(),
    enabled: source === "interview_set",
  });
  const sets: SetsState = useMemo(() => {
    if (setsQuery.data) return { kind: "ready", items: setsQuery.data.items };
    if (setsQuery.error) {
      return {
        kind: "error",
        error: normalizeError(setsQuery.error, errorMessage(setsQuery.error)),
      };
    }
    return { kind: "loading" };
  }, [setsQuery.data, setsQuery.error]);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  useEffect(() => {
    if (isMobile && error) mobileError.current?.scrollIntoView?.({ block: "center" });
  }, [isMobile, error]);
  const [llmErrorCode, setLlmErrorCode] = useState<string | null>(null);
  const activeRequest = useRef(false);
  const lastRequest = useRef<ExamRequest>();
  const storageKey = workspaceStorageKey("ia-exam-create:" + (positiveId(sessionId) ?? "new"));

  const durationPresets = sourceNoteId ? NOTE_DURATION_PRESETS : DURATION_PRESETS;
  const rawMinutes = stepToMinutes(durationStep);
  const selectedFormats = CANONICAL_FORMATS.filter(
    (fmt) => (caps.canCodeIde || (fmt !== "code" && fmt !== "spot_bug")) && mix[fmt] > 0,
  );
  const totalCount = selectedFormats.reduce((sum, fmt) => sum + mix[fmt], 0);
  const heavyOpenCount = mix.open + mix.code + mix.case_proposal;
  const heavyOpenFloorActive = heavyOpenCount >= 4;
  const minutes = heavyOpenFloorActive ? Math.max(30, rawMinutes) : rawMinutes;

  useEffect(() => {
    if (heavyOpenFloorActive && rawMinutes < 30) {
      setDurationStep(minutesToStep(30));
    }
  }, [heavyOpenFloorActive, rawMinutes]);

  const selectedSet =
    sets.kind === "ready" ? sets.items.find((item) => item.id === setId) : undefined;

  const changeMode = (value: ExamMode) => {
    if (effectivePhase && value !== "test") return;
    setMode(value);
    if (value === "test" && source !== "ai_live" && source !== "bank") {
      setSource("bank");
    }
    setError("");
    setLlmErrorCode(null);
  };

  const toggleFormat = (fmt: CanonicalQuestionFormat) => {
    triggerTactile("press");
    setMix((prev = mix) => {
      if (prev[fmt] > 0) {
        return { ...prev, [fmt]: 0 };
      }
      const prevTotal = Object.values(prev).reduce((sum, n) => sum + n, 0);
      const remainingCap = Math.max(0, 20 - prevTotal);
      if (remainingCap <= 0) return prev;
      return { ...prev, [fmt]: Math.min(remainingCap, 1) };
    });
  };

  const updateFormatCount = (fmt: CanonicalQuestionFormat, nextValue: number) => {
    setMix((prev = mix) => {
      const prevTotal = Object.values(prev).reduce((sum, n) => sum + n, 0);
      const others = prevTotal - prev[fmt];
      const clamped = Math.max(0, Math.min(10, Math.min(20 - others, nextValue)));
      return { ...prev, [fmt]: clamped };
    });
  };

  const switchToBankFallback = () => {
    triggerTactile("detent");
    setSource("bank");
    setMix(undefined);
    setError("");
    setLlmErrorCode(null);
  };

  function creationKey(body: object) {
    lastRequest.current = examRequest(storageKey, body, lastRequest.current);
    return lastRequest.current.key;
  }

  function clearCreationKey() {
    if (lastRequest.current) forgetExamRequest(lastRequest.current);
    lastRequest.current = undefined;
  }

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (activeRequest.current || totalCount < 1 || (source === "interview_set" && !selectedSet)) {
      return;
    }
    activeRequest.current = true;
    setStarting(true);
    setError("");
    setLlmErrorCode(null);

    const activeMix: Partial<Record<CanonicalQuestionFormat, number>> = {};
    for (const fmt of selectedFormats) {
      activeMix[fmt] = mix[fmt];
    }

    const body = {
      kind: "bank_exam",
      question_count: totalCount,
      duration_minutes: minutes,
      interview_agent: {
        mode,
        source,
        practical_format: defaultPracticalFmt,
        question_types: [...selectedFormats],
        question_mix: activeMix,
        duration_minutes: minutes,
        difficulty: difficulty || null,
        origin_session_id: positiveId(sessionId) ?? null,
        source_note_id: sourceNoteId ?? null,
        exam_phase: mode === "test" ? effectivePhase : null,
        topic: query.trim(),
        skill_key: boundSkillKey,
        interview_set_id: selectedSet && source === "interview_set" ? selectedSet.id : null,
      },
    };
    try {
      const key = creationKey(body);
      if (source === "ai_live") {
        const createdTask = await launchLiveExamTask({
          question_count: totalCount,
          duration_minutes: minutes,
          idempotency_key: key,
          interview_agent: body.interview_agent,
        });
        clearCreationKey();
        setLaunchedTaskId(createdTask.id);
        setLaunchedFallbackTask(createdTask);
        if (onLiveExamStarted) onLiveExamStarted(createdTask);
        return;
      }
      const attempt = await api.post<Attempt>("/exams", { ...body, idempotency_key: key });
      clearCreationKey();
      invalidateExamState(queryClient);
      navigate(examHref(attempt.id, !attemptRouteStatuses.has(attempt.status)));
    } catch (failure) {
      setError(normalizeError(failure, errorMessage(failure)));
      if (failure instanceof ApiError) {
        if (source === "ai_live") {
          setLlmErrorCode(
            failure.code === "TASK_CONCURRENCY_LIMIT"
              ? "TASK_CONCURRENCY_LIMIT"
              : failure.status === 503
                ? "AI_LIVE_LLM_UNCONFIGURED"
                : "AI_LIVE_FAILED",
          );
        }
        if (failure.status >= 400 && failure.status < 500) {
          clearCreationKey();
        }
      }
    } finally {
      activeRequest.current = false;
      setStarting(false);
    }
  };

  const modeOptions = [
    {
      value: "test" as ExamMode,
      label: copy("正式定级", "Formal Test"),
    },
    { value: "practice" as ExamMode, label: copy("自由练习", "Free Practice") },
  ] as const;

  const availableSources: { value: ExamSource; label: string; highlight?: boolean }[] = [
    { value: "ai_live", label: copy("AI 实时出卷", "AI Live Exam"), highlight: true },
    { value: "bank", label: copy("已审核题库", "Audited Bank") },
    ...(mode === "practice"
      ? [
          { value: "catalog" as ExamSource, label: copy("默认面试题库", "Default Catalog") },
          { value: "library" as ExamSource, label: copy("我的已入库题", "My Library") },
          { value: "interview_set" as ExamSource, label: copy("面经套题", "Interview Set") },
        ]
      : []),
  ];

  const sawLaunchedRef = useRef<string | null>(null);
  const centerTask = launchedTaskId ? tasks.find((item) => item.id === launchedTaskId) : undefined;
  if (centerTask) sawLaunchedRef.current = centerTask.id;
  const activeLaunchedTask = !launchedTaskId ? null : centerTask ?? (sawLaunchedRef.current === launchedTaskId ? null : launchedFallbackTask);

  type QuickPaper = {
    id: string;
    count: number;
    minutes: number;
    types: CanonicalQuestionFormat[];
  };
  async function startMobileFlashcardRetest(deck: QuickPaper) {
    if (activeRequest.current || starting) return;
    activeRequest.current = true;
    setStarting(true);
    setStartingDeckId(deck.id);
    setError("");
    setLlmErrorCode(null);
    const mobileBody = {
      kind: "bank_exam",
      question_count: deck.count,
      duration_minutes: deck.minutes,
      interview_agent: {
        mode: "test" as ExamMode,
        source: "bank" as ExamSource,
        practical_format: defaultPracticalFmt,
        question_types: caps.canCodeIde
          ? deck.types
          : deck.types.filter((fmt) => fmt !== "code" && fmt !== "spot_bug"),
        question_mix: null,
        duration_minutes: deck.minutes,
        difficulty: null,
        origin_session_id: positiveId(sessionId) ?? null,
        topic: query.trim(),
        skill_key: boundSkillKey,
        interview_set_id: null,
      },
    };
    try {
      const attempt = await api.post<Attempt>("/exams", {
        ...mobileBody,
        idempotency_key: creationKey(mobileBody),
      });
      clearCreationKey();
      invalidateExamState(queryClient);
      navigate(examHref(attempt.id, !attemptRouteStatuses.has(attempt.status)));
    } catch (failure) {
      if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500) {
        clearCreationKey();
      }
      setError(normalizeError(failure, errorMessage(failure)));
    } finally {
      activeRequest.current = false;
      setStarting(false);
      setStartingDeckId(null);
    }
  }

  const focusField = (
    <div className="cp-exam-side-block">
      <label className="cp-exam-field-label" htmlFor="cp-exam-topic-input">
        {copy("考察重点（选填）", "Focus topic (optional)")}
      </label>
      <input
        id="cp-exam-topic-input"
        type="search"
        maxLength={120}
        placeholder={
          caps.canCodeIde
            ? copy("如：Agent 状态机、RAG 评测…", "e.g. Agent state machine, RAG eval…")
            : copy("如：盈利能力拆解、Market Sizing、商业尽调…", "e.g. Profitability case, Market Sizing, Commercial DD…")
        }
        value={query}
        onChange={(event) => {
          const nextVal = event.target.value;
          setQuery(nextVal);
          if (boundSkillKey && nextVal.trim() !== initialTopic.trim()) {
            setBoundSkillKey(null);
          }
        }}
      />
    </div>
  );

  const noteBanner = sourceNoteId ? (
    <div className="cp-exam-note-banner" data-testid="exam-note-binding-banner">
      <div className="cp-exam-note-banner-main">
        <span className="cp-exam-note-phase">
          {effectivePhase === "post"
            ? copy("陌生域迁移后测", "Unseen-domain post-test")
            : copy("学前基线测", "Pre-test baseline")}
        </span>
        <strong className="cp-exam-note-title">
          {linkedNoteTitle || query.trim() || copy("关联课程讲义", "Linked lesson")}
        </strong>
        <span className="cp-exam-note-meta">
          {effectivePhase === "post"
            ? copy("自动防撞题 · 切陌生业务场景验迁移", "Anti-collision · fresh transfer domain")
            : copy("已自动绑定讲义与能力域", "Bound to lesson & domain")}
        </span>
      </div>
      <Link
        className="cp-exam-note-back"
        to={studyNoteHref(sourceNoteId, { originSessionId: sessionId, tab: "read" })}
      >
        {copy("返回讲义", "Back to lesson")}
      </Link>
    </div>
  ) : null;

  const startMobileNoteExam = async () => {
    if (activeRequest.current || starting || !sourceNoteId) return;
    activeRequest.current = true;
    setStarting(true);
    setError("");
    setLlmErrorCode(null);
    const activeMix: Partial<Record<CanonicalQuestionFormat, number>> = {};
    for (const fmt of selectedFormats) activeMix[fmt] = mix[fmt];
    const safeMinutes = Math.max(minutes, heavyOpenFloorActive ? 30 : 20);
    const payload = {
      kind: "bank_exam",
      question_count: totalCount,
      duration_minutes: safeMinutes,
      interview_agent: {
        mode: "test" as ExamMode,
        source: "ai_live" as ExamSource,
        practical_format: defaultPracticalFmt,
        question_types: [...selectedFormats],
        question_mix: activeMix,
        duration_minutes: safeMinutes,
        difficulty: null,
        origin_session_id: positiveId(sessionId) ?? null,
        source_note_id: sourceNoteId,
        exam_phase: effectivePhase,
        topic: query.trim() || linkedNoteTitle,
        skill_key: boundSkillKey,
        interview_set_id: null,
      },
    };
    try {
      const key = creationKey(payload);
      const createdTask = await launchLiveExamTask({
        question_count: totalCount,
        duration_minutes: safeMinutes,
        idempotency_key: key,
        interview_agent: payload.interview_agent,
      });
      clearCreationKey();
      setLaunchedTaskId(createdTask.id);
      setLaunchedFallbackTask(createdTask);
      if (onLiveExamStarted) onLiveExamStarted(createdTask);
    } catch (failure) {
      if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500) {
        clearCreationKey();
      }
      setError(normalizeError(failure, errorMessage(failure)));
    } finally {
      activeRequest.current = false;
      setStarting(false);
    }
  };

  if (isMobile) {
    const triggerVoiceMock = () => {
      if (onOpenVoiceMock) {
        onOpenVoiceMock(mobileVoiceMinutes);
      } else {
        navigate("/exam?voice=1&minutes=" + mobileVoiceMinutes);
      }
    };
    const quickDecks: Array<{
      id: string;
      badge: string;
      title: string;
      points: string[];
      cta: string;
      primary?: boolean;
      testId: string;
    } & ({ kind: "voice" } | ({ kind: "exam" } & QuickPaper))> = [
      {
        id: "weakness-3",
        badge: caps.canCodeIde ? copy("题库速测", "Quick test") : copy("薄弱商业题速测", "Case Quick Check"),
        title: caps.canCodeIde ? copy("三题限时练习", "3-Question Check") : copy("三题商业速测", "3-Question Case Check"),
        points: [
          caps.canCodeIde
            ? copy("从简答、排错或单选中抽题", "Open, diagnosis or single choice")
            : copy("从案例简答、商业单选或填空抽题", "Case open, single choice or sizing"),
          copy("优先覆盖薄弱域与高频考点", "Targets weak areas & core topics"),
          copy("独立计时，交卷后逐题复盘", "Timed drill with per-question review"),
        ],
        cta: copy("开始三题练习 →", "Start 3 questions →"),
        primary: true,
        kind: "exam",
        count: 3,
        minutes: 10,
        types: caps.canCodeIde ? ["open", "spot_bug", "single_choice"] : ["open", "single_choice", "fill_blank"],
        testId: "mobile-start-flashcard-exam-btn",
      },
      {
        id: "voice-15",
        badge: copy("口述实战", "Voice Live"),
        title: copy("语音模拟面试", "Voice Mock Interview"),
        points: [
          copy("逐轮追问，随时开口打断", "Live follow-ups with barge-in"),
          copy("没麦克风也可切换打字", "Type fallback anytime"),
          copy("纯粹练习，不计入正式分", "Unscored practice session"),
        ],
        cta: copy("进入口述练习 →", "Start voice practice →"),
        kind: "voice",
        testId: "mobile-start-voice-mock-btn",
      },
      {
        id: "debug-3",
        badge: caps.canCodeIde ? copy("情境排错", "Diagnosis") : copy("高频案例辨析", "Case Reasoning"),
        title: caps.canCodeIde ? copy("高频排错与辨析", "Trap & Concept Drill") : copy("商业逻辑与多选辨析", "Business Logic Drill"),
        points: [
          caps.canCodeIde
            ? copy("从单选、多选或排错中抽题", "Choice or diagnosis questions")
            : copy("从单选、权衡多选或案例简答抽题", "Choice or structured case questions"),
          copy("题库不足时可换一套", "Pick another deck if needed"),
        ],
        cta: caps.canCodeIde ? copy("开始排错练习 →", "Start diagnosis →") : copy("开始辨析练习 →", "Start case drill →"),
        kind: "exam",
        count: 3,
        minutes: 8,
        types: caps.canCodeIde ? ["single_choice", "multi_choice", "spot_bug"] : ["single_choice", "multi_choice", "open"],
        testId: "mobile-start-debug-deck-btn",
      },
      {
        id: "sprint-5",
        badge: caps.canCodeIde ? copy("综合冲刺", "Sprint") : copy("综合案例冲刺", "Case Sprint"),
        title: caps.canCodeIde ? copy("五题综合摸底", "5-Card Quick Sprint") : copy("五题商业综合摸底", "5-Card Case Sprint"),
        points: [
          caps.canCodeIde
            ? copy("从简答、选择或排错中抽题", "Open, choice or diagnosis questions")
            : copy("从案例简答、商业选择与推演抽题", "Open, choice or case proposal"),
          copy("左右滑切题 · 随时标星", "Swipe cards · flag to review"),
        ],
        cta: copy("开始五题练习 →", "Start 5 questions →"),
        kind: "exam",
        count: 5,
        minutes: 12,
        types: caps.canCodeIde
          ? ["single_choice", "multi_choice", "spot_bug", "open"]
          : ["single_choice", "multi_choice", "open", "case_proposal"],
        testId: "mobile-start-sprint-deck-btn",
      },
    ];

    return (
      <section className="ib-v33-mob-exam-stage" data-testid="mobile-commute-exam-stage">
        <header className="ib-v33-mob-exam-hero">
          <div>
            <h1>{copy("通勤路上，练一轮面试", "Practice on the go")}</h1>
          </div>
          <ExamTuningForkDoodle compact />
        </header>
        <div
          className="cp-m-seg-control"
          role="tablist"
          aria-label={copy("速测模式切换", "Quick test mode")}
          data-testid="mobile-exam-mode-switch"
        >
          <button
            type="button"
            role="tab"
            aria-selected={mobileExamMode === "cards"}
            className={`cp-m-seg-btn${mobileExamMode === "cards" ? " is-active" : ""}`}
            data-testid="mobile-exam-tab-cards"
            onClick={() => setMobileExamMode("cards")}
          >
            {copy("随身速测", "Quick tests")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mobileExamMode === "voice"}
            className={`cp-m-seg-btn${mobileExamMode === "voice" ? " is-active" : ""}`}
            data-testid="mobile-exam-tab-voice"
            onClick={() => setMobileExamMode("voice")}
          >
            {copy("口述练习", "Voice practice")}
          </button>
        </div>

        {error && (
          <div ref={mobileError}>
            <ErrorNotice error={error} />
          </div>
        )}

        {mobileExamMode === "cards" ? (
          <>
            {!onLiveExamStarted && activeLaunchedTask && (
              <div className="cp-exam-live-task-wrap">
                <InlineExamTaskCard
                  task={activeLaunchedTask}
                  onRetried={(spawned) => {
                    setLaunchedTaskId(spawned.id);
                    setLaunchedFallbackTask(spawned);
                  }}
                />
              </div>
            )}
            {sourceNoteId ? (
              <article className="cp-m-note-exam-card" data-testid="mobile-note-exam-card">
                {noteBanner}
                <p className="cp-m-note-exam-spec cp-tabular">
                  {copy(
                    `均衡 ${totalCount} 题 · 限时 ${Math.max(minutes, 20)} 分钟 · 正式闭卷 AI 实时出卷`,
                    `Balanced ${totalCount}Q · ${Math.max(minutes, 20)} min · Closed-book AI Live`,
                  )}
                </p>
                <button
                  type="button"
                  className="ib-v33-mob-cta is-primary"
                  data-testid="mobile-start-note-exam-btn"
                  disabled={starting}
                  onClick={() => void startMobileNoteExam()}
                >
                  {starting
                    ? copy("正在出卷…", "Generating paper…")
                    : effectivePhase === "post"
                      ? copy("开始陌生域迁移后测 →", "Start transfer post-test →")
                      : copy("开始本讲学前测 →", "Start lesson pre-test →")}
                </button>
              </article>
            ) : null}
            {(topic.trim() || (skillKey || "").trim()) && !sourceNoteId && focusField}
            <SwipeCardDeck
              count={quickDecks.length}
              heading={copy("左右滑动选题", "Swipe to pick a deck")}
              ariaLabel={copy("随身速测滑卡列表", "Quick test decks")}
              testId="mobile-exam-deck-carousel"
            >
              {quickDecks.map((deck) => {
                const busyThis = starting && startingDeckId === deck.id;
                const disabled = deck.kind === "exam" && starting;
                return (
                  <article
                    key={deck.id}
                    className={`cp-m-swipe-card cp-m-exam-deck-card${deck.primary ? " is-primary" : ""}`}
                    data-testid={`mobile-exam-deck-${deck.id}`}
                  >
                    <div className="cp-m-card-top">
                      <span className={`cp-m-card-badge${deck.primary ? " is-neutral" : ""}`}>
                        {deck.badge}
                      </span>
                      <span className="cp-m-card-mono cp-tabular">
                        {deck.kind === "exam"
                          ? copy(`${deck.count} 题 · ${deck.minutes} 分钟`, `${deck.count} Qs · ${deck.minutes} min`)
                          : copy(`${mobileVoiceMinutes} 分钟`, `${mobileVoiceMinutes} min`)}
                      </span>
                    </div>
                    <h2 className="cp-m-deck-title">{deck.title}</h2>
                    <ul className="cp-m-deck-points">
                      {deck.points.map((pt) => (
                        <li key={pt}>{pt}</li>
                      ))}
                    </ul>
                    <button
                      type="button"
                      className={`ib-v33-mob-cta${deck.primary ? " is-primary" : ""}`}
                      data-testid={deck.testId}
                      disabled={disabled}
                      onClick={() => {
                        if (deck.kind === "voice") {
                          triggerVoiceMock();
                        } else {
                          return startMobileFlashcardRetest(deck);
                        }
                      }}
                    >
                      {busyThis
                        ? copy("正在抽题…", "Preparing…")
                        : deck.cta}
                    </button>
                  </article>
                );
              })}
            </SwipeCardDeck>

          </>
        ) : (
          <article className="ib-v33-mob-card cp-m-voice-setup-card" data-testid="mobile-voice-mock-card">
            <div className="ib-v33-mob-card-top">
              <h2 className="cp-m-deck-title">{copy("语音模拟面试", "Voice mock interview")}</h2>
              <span className="cp-m-card-badge is-neutral">{copy("练习不计分", "Unscored")}</span>
            </div>
            <p className="ib-v33-mob-card-desc">
              {copy(
                "选好时长后进入练习。可以打字作答，配置语音后也能开口练。",
                "Choose a duration. Type an answer or set up voice to practice aloud.",
              )}
            </p>
            <div
              className="ib-v33-mob-dur-row"
              role="radiogroup"
              aria-label={copy("语音模考时长", "Voice mock duration")}
              data-testid="mobile-voice-duration-chips"
            >
              {([10, 15, 25] as const).map((m) => {
                const active = mobileVoiceMinutes === m;
                return (
                  <button
                    key={m}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`ib-v33-mob-dur-chip${active ? " is-active" : ""}`}
                    onClick={() => setMobileVoiceMinutes(m)}
                  >
                    {copy(`${m} 分钟`, `${m} min`)}
                  </button>
                );
              })}
            </div>
            <button
              type="button"
              className="ib-v33-mob-cta is-primary"
              data-testid="mobile-start-voice-mock-btn"
              onClick={triggerVoiceMock}
            >
              {copy("进入口述练习 →", "Start voice practice →")}
            </button>
          </article>
        )}
      </section>
    );
  }

  return (
    <>
      {!onLiveExamStarted && activeLaunchedTask && (
        <div className="cp-exam-live-task-wrap">
          <InlineExamTaskCard
            task={activeLaunchedTask}
            onRetried={(spawned) => {
              setLaunchedTaskId(spawned.id);
              setLaunchedFallbackTask(spawned);
            }}
          />
        </div>
      )}
      <form
        className={`ia-exam ia-exam-config ia-exam-card ib-v32-exam-studio${embedded ? " is-embedded" : ""}`}
        onSubmit={submit}
      >
      {noteBanner}
      <div className="cp-exam-pod-body ib-v32-exam-studio-body">
        <fieldset
          className="cp-exam-mix-col ib-v32-swiss-mix-col"
          disabled={starting}
          aria-labelledby="cp-exam-mix-heading"
        >
          <div className="ib-v32-swiss-head">
            <h3 id="cp-exam-mix-heading" className="cp-exam-mix-heading">
              {copy("题型与题量", "Question Formats")}
            </h3>
            {onDismiss ? (
              <TactileButton variant="ghost" size="sm" onClick={onDismiss}>
                {copy("收起", "Close")}
              </TactileButton>
            ) : null}
          </div>

          <div className="ib-v32-swiss-format-list">
            {visibleFormatCards.map((card) => {
              const qty = mix[card.key];
              const active = qty > 0;
              const consultingTitles: Partial<Record<CanonicalQuestionFormat, [string, string]>> = {
                multi_choice: ["商业权衡多选", "Business Trade-off Multi"],
                fill_blank: ["商业概念与测算填空", "Concept & Sizing Slot"],
                spot_bug: ["商业方案排错辨析", "Case Trap Diagnosis"],
                open: ["结构化案例深答题", "Structured Case Q&A"],
                case_proposal: ["案例推演 / 市场估算 / 高管汇报", "Case Proposal & Sizing"],
              };
              const mcTitle = !caps.canCodeIde ? consultingTitles[card.key] : undefined;
              const displayTitle =
                card.key === "code"
                  ? copy("代码实操 (浏览器本地运行)", "Code (Local Browser Run)")
                  : mcTitle
                    ? copy(mcTitle[0], mcTitle[1])
                    : copy(card.zhTag, card.enName);
              return (
                <div
                  key={card.key}
                  className={`ib-v32-swiss-format-row${active ? " is-active" : ""}`}
                  data-format={card.key}
                >
                  <button
                    type="button"
                    className="ib-v32-swiss-format-label"
                    aria-pressed={active}
                    onClick={() => toggleFormat(card.key)}
                  >
                    <ExamFormatMonolineGlyph format={card.key} />
                    <span>{displayTitle}</span>
                  </button>
                  <PrecisionStepper
                    label={copy(`${card.zhName}数量`, `${card.enName} count`)}
                    value={qty}
                    min={0}
                    max={Math.min(10, 20 - (totalCount - qty))}
                    unit=""
                    disabled={starting}
                    onChange={(v) => updateFormatCount(card.key, v)}
                  />
                </div>
              );
            })}
          </div>
        </fieldset>

        <fieldset className="cp-exam-side-col ib-v32-exam-side-col" disabled={starting}>
          <div className="ib-v32-exam-side-card">
          {!effectivePhase ? (
            <LiquidSegmented<ExamMode>
              value={mode}
              options={modeOptions}
              onChange={changeMode}
              ariaLabel={copy("作答用途", "Assessment mode")}
              size="sm"
            />
          ) : null}

          {focusField}

          <div className="cp-exam-side-block">
            <span className="cp-exam-field-label">{copy("出题引擎与来源", "Paper source")}</span>
            <div className="cp-exam-source-pills">
              {availableSources.map((item) => (
                <button
                  key={item.value}
                  type="button"
                  aria-pressed={source === item.value}
                  className={`cp-exam-pill${source === item.value ? " is-active" : ""}${item.highlight ? " is-live" : ""}`}
                  onClick={() => {
                    triggerTactile("segment");
                    setSource(item.value);
                    setError("");
                    setLlmErrorCode(null);
                  }}
                >
                  {item.highlight ? <Icon name="sparkles" size={13} /> : null}
                  <span>{item.label}</span>
                </button>
              ))}
            </div>
            {source === "ai_live" && (
              <small>
                {copy(
                  "生成不足时可能从已审核题库补题，主题或题型可能不同。试卷生成后不会自动计时，点击开始考试后再计时。",
                  "The reviewed bank may supply missing items, possibly on other topics or in other formats. Timing begins only after you click Start Exam.",
                )}
              </small>
            )}
            {source === "interview_set" && (
              <div className="cp-exam-set-picker">
                {sets.kind === "loading" && (
                  <SkeletonRows
                    rows={2}
                    compact
                    label={copy("正在读取面经套题…", "Loading interview sets…")}
                  />
                )}
                {sets.kind === "error" && (
                  <ErrorNotice error={sets.error} compact onRetry={() => void setsQuery.refetch()} />
                )}
                {sets.kind === "ready" &&
                  (sets.items.length ? (
                    <select
                      aria-label={copy("面经套题", "Interview question set")}
                      value={setId}
                      onChange={(event) => setSetId(event.target.value)}
                    >
                      <option value="">{copy("请选择面经套题", "Select an interview set")}</option>
                      {sets.items.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.title}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <small>
                      {copy("暂时没有已保存的面经套题。", "No saved interview sets yet.")}
                    </small>
                  ))}
              </div>
            )}
          </div>

          <div className="cp-exam-side-block">
            <span className="cp-exam-field-label">{copy("难度目标", "Difficulty target")}</span>
            <div className="cp-exam-diff-pills">
              {[0, 2, 3, 4, 5].map((level) => (
                <button
                  key={level}
                  type="button"
                  aria-pressed={difficulty === level}
                  className={`cp-exam-pill cp-tabular${difficulty === level ? " is-active" : ""}`}
                  onClick={() => {
                    triggerTactile("tick");
                    setDifficulty(level);
                  }}
                >
                  {level === 0 ? copy("自适应", "Auto") : `L${level}`}
                </button>
              ))}
            </div>
          </div>

          <div className="cp-exam-duration-block">
            {isMobile ? (
              <MobileStepper
                title={copy("考试倒计时", "Exam duration")}
                subtitle={copy("到点自动锁定原答并触发 AI 评分", "Auto-locks answers and grades at timeout")}
                valueLabel={copy(`${minutes} 分钟`, `${minutes} min`)}
                canDecrement={durationStep > (heavyOpenFloorActive ? minutesToStep(30) : 0)}
                canIncrement={durationStep < DURATION_GEAR_STEPS - 1}
                onDecrement={() =>
                  setDurationStep((s) =>
                    Math.max(heavyOpenFloorActive ? minutesToStep(30) : 0, s - 1),
                  )
                }
                onIncrement={() => setDurationStep((s) => Math.min(DURATION_GEAR_STEPS - 1, s + 1))}
                decrementLabel={copy("减少 5 分钟", "Decrease 5 minutes")}
                incrementLabel={copy("增加 5 分钟", "Increase 5 minutes")}
                disabled={starting}
                testId="mobile-exam-duration-stepper"
                presets={durationPresets.map((presetMin) => ({
                  label: copy(`${presetMin} 分`, `${presetMin}m`),
                  active: minutes === presetMin,
                  disabled: heavyOpenFloorActive && presetMin < 30,
                  onSelect: () => {
                    if (heavyOpenFloorActive && presetMin < 30) return;
                    setDurationStep(minutesToStep(presetMin));
                  },
                }))}
              />
            ) : (
              <div className="cp-exam-side-block">
                <span className="cp-exam-field-label" id="cp-exam-duration-label">
                  {copy("模考限时", "Exam duration")}
                </span>
                <div
                  className="cp-exam-duration-pills"
                  role="radiogroup"
                  aria-labelledby="cp-exam-duration-label"
                  data-testid="exam-duration-pills"
                >
                  {durationPresets.map((preset, idx) => {
                    const checked = minutes === preset;
                    const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
                      if (starting) return;
                      let nextIdx = -1;
                      if (event.key === "ArrowRight" || event.key === "ArrowDown") {
                        nextIdx = (idx + 1) % durationPresets.length;
                      } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
                        nextIdx = (idx - 1 + durationPresets.length) % durationPresets.length;
                      } else if (event.key === "Home") {
                        nextIdx = 0;
                      } else if (event.key === "End") {
                        nextIdx = durationPresets.length - 1;
                      }
                      if (nextIdx >= 0) {
                        event.preventDefault();
                        const nextMin = durationPresets[nextIdx];
                        if (heavyOpenFloorActive && nextMin < 30) return;
                        triggerTactile("segment");
                        setDurationStep(minutesToStep(nextMin));
                      }
                    };
                    const disabledByFloor = heavyOpenFloorActive && preset < 30;
                    return (
                      <button
                        key={preset}
                        type="button"
                        role="radio"
                        aria-checked={checked}
                        disabled={starting || disabledByFloor}
                        className={`cp-exam-pill cp-tabular${checked ? " is-active" : ""}`}
                        onKeyDown={onKeyDown}
                        onClick={() => {
                          if (disabledByFloor) return;
                          triggerTactile("segment");
                          setDurationStep(minutesToStep(preset));
                        }}
                      >
                        {`${preset}m`}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
            {heavyOpenFloorActive ? (
              <small className="cp-exam-timing-guard" data-testid="exam-timing-guard-note">
                {copy(
                  "开放类题目 ≥ 4 道时最低限时 30 分钟，避免超时交白卷。",
                  "4+ open/code/case essays require at least 30 minutes to prevent timeout distortion.",
                )}
              </small>
            ) : null}
          </div>
          <div className="ib-v32-exam-start-row">
            <TactileButton
              type="submit"
              variant="primary"
              size="md"
              className="ib-v32-exam-submit-btn"
              disabled={starting || totalCount < 1 || (source === "interview_set" && !selectedSet)}
            >
              {starting
                ? source === "ai_live"
                  ? copy("正在生成试卷…", "Generating paper…")
                  : copy("正在组卷…", "Creating paper…")
                : copy(`生成试卷（共 ${totalCount} 题） →`, `Generate Paper (${totalCount} Qs) →`)}
            </TactileButton>
          </div>
          </div>
        </fieldset>
      </div>

      {error && (
        <div className="cp-exam-alert-stack">
          <ErrorNotice error={error} />
          {llmErrorCode && (
            <div className="cp-exam-alert-actions">
              {llmErrorCode === "TASK_CONCURRENCY_LIMIT" && (
                <TactileButton
                  size="sm"
                  variant="primary"
                  onClick={() => openDrawer("active")}
                >
                  {copy("打开消息中心查看进行中任务", "Open Task Center")}
                </TactileButton>
              )}
              <TactileButton size="sm" variant="secondary" onClick={switchToBankFallback}>
                {copy("一键切换已审核题库", "Switch to Audited Bank")}
              </TactileButton>
              <Link className="cp-exam-alert-link" to="/settings?testLlm=1">
                {copy("前往设置配置 LLM →", "Configure LLM in Settings →")}
              </Link>
            </div>
          )}
        </div>
      )}
    </form>
    </>
  );
}
