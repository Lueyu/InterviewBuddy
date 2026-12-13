import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ApiError,
  api,
  getWorkspace,
  normalizeError,
  workspaceStorageKey,
  type BackgroundTaskItem,
} from "../../api/client";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { ExamFormatMonolineGlyph, ExamTuningForkDoodle } from "../kit/ConsoleArtwork";
import { Icon, type IconName } from "../kit/Icon";
import { PrecisionStepper } from "../kit/PrecisionControls";
import { MobileStepper } from "../mobile/MobileStepper";
import { useIsMobile } from "../mobile/useMobileViewport";
import { SwipeCardDeck } from "../mobile/SwipeCardDeck";
import { LiquidSegmented, TactileButton } from "../kit/TactileControls";
import { triggerTactile } from "../kit/tactileFeedback";
import { useOnboarding } from "../onboarding/OnboardingContext";
import { InlineExamTaskCard } from "../tasks/InlineExamTaskCard";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import {
  CANONICAL_FORMATS,
  errorMessage,
  examHref,
  positiveId,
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

export function ExamConfiguration({
  sessionId,
  topic = "",
  embedded = false,
  onDismiss,
  onLiveExamStarted,
  onOpenVoiceMock,
}: {
  sessionId?: number;
  topic?: string;
  embedded?: boolean;
  onDismiss?: () => void;
  onLiveExamStarted?: (task: BackgroundTaskItem) => void;
  onOpenVoiceMock?: (minutes: number) => void;
}) {
  const copy = useCopy();
  const isMobile = useIsMobile();
  const navigate = useNavigate();
  const [quickUnavailable, setQuickUnavailable] = useState(false);
  const [mobileExamMode, setMobileExamMode] = useState<"cards" | "voice">("cards");
  const [mobileVoiceMinutes, setMobileVoiceMinutes] = useState<10 | 15 | 25>(15);
  const [startingDeckId, setStartingDeckId] = useState<string | null>(null);
  const { state: onboardingState } = useOnboarding();
  const defaultPracticalFmt = onboardingState?.workspace.default_practical_format ?? "code";
  const { tasks, launchLiveExamTask, openDrawer } = useTaskCenter();
  const [launchedTaskId, setLaunchedTaskId] = useState<string | null>(null);
  const [launchedFallbackTask, setLaunchedFallbackTask] = useState<BackgroundTaskItem | null>(null);
  const [mode, setMode] = useState<ExamMode>("test");
  const [source, setSource] = useState<ExamSource>("ai_live");
  const [mix, setMix] = useState<Record<CanonicalQuestionFormat, number>>({
    single_choice: 2,
    multi_choice: 1,
    fill_blank: 1,
    spot_bug: 1,
    open: 1,
    case_proposal: defaultPracticalFmt === "case_proposal" ? 1 : 0,
    code: defaultPracticalFmt === "code" ? 1 : 0,
  });
  const syncedIndustryRef = useRef(false);
  useEffect(() => {
    if (syncedIndustryRef.current || !onboardingState?.workspace.default_practical_format) return;
    syncedIndustryRef.current = true;
    const prac = onboardingState.workspace.default_practical_format;
    setMix((prev) => ({
      ...prev,
      case_proposal: prac === "case_proposal" ? 1 : 0,
      code: prac === "code" ? 1 : 0,
    }));
  }, [onboardingState?.workspace.default_practical_format]);
  const [difficulty, setDifficulty] = useState(0);
  const [durationStep, setDurationStep] = useState(() => minutesToStep(30));
  const [query, setQuery] = useState(topic.slice(0, 120));
  const [setId, setSetId] = useState("");
  const [sets, setSets] = useState<SetsState>({ kind: "loading" });
  const [setRetry, setSetRetry] = useState(0);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [llmErrorCode, setLlmErrorCode] = useState<string | null>(null);
  const activeRequest = useRef(false);
  const lastRequest = useRef<{ signature: string; key: string }>();
  const storageKey = workspaceStorageKey("ia-exam-create:" + (positiveId(sessionId) ?? "new"));

  const minutes = stepToMinutes(durationStep);
  const selectedFormats = CANONICAL_FORMATS.filter((fmt) => mix[fmt] > 0);
  const totalCount = selectedFormats.reduce((sum, fmt) => sum + mix[fmt], 0);

  useEffect(() => {
    if (source !== "interview_set") return;
    let ignore = false;
    setSets({ kind: "loading" });
    api.get<{ items: InterviewSet[] }>("/bank/interview-sets").then(
      (result) => {
        if (!ignore) setSets({ kind: "ready", items: result.items });
      },
      (err) => {
        if (!ignore) setSets({ kind: "error", error: normalizeError(err, errorMessage(err)) });
      },
    );
    return () => {
      ignore = true;
    };
  }, [source, setRetry]);

  const selectedSet =
    sets.kind === "ready" ? sets.items.find((item) => item.id === setId) : undefined;

  const changeMode = (value: ExamMode) => {
    setMode(value);
    if (value === "test" && source !== "ai_live" && source !== "bank") {
      setSource("bank");
    }
    setError("");
    setLlmErrorCode(null);
  };

  const toggleFormat = (fmt: CanonicalQuestionFormat) => {
    triggerTactile("press");
    setMix((prev) => {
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
    setMix((prev) => {
      const prevTotal = Object.values(prev).reduce((sum, n) => sum + n, 0);
      const others = prevTotal - prev[fmt];
      const clamped = Math.max(0, Math.min(10, Math.min(20 - others, nextValue)));
      return { ...prev, [fmt]: clamped };
    });
  };

  const switchToBankFallback = () => {
    triggerTactile("detent");
    setSource("bank");
    // Bank defaults safely to single_choice + open so audited questions match immediately.
    setMix({
      single_choice: 2,
      multi_choice: 0,
      fill_blank: 0,
      spot_bug: 0,
      open: 2,
      case_proposal: 0,
      code: 0,
    });
    setError("");
    setLlmErrorCode(null);
  };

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
        question_types: [...selectedFormats],
        question_mix: activeMix,
        duration_minutes: minutes,
        difficulty: difficulty || null,
        origin_session_id: positiveId(sessionId) ?? null,
        topic: query.trim(),
        interview_set_id: selectedSet && source === "interview_set" ? selectedSet.id : null,
      },
    };
    const signature = JSON.stringify(body);
    let key = lastRequest.current?.signature === signature ? lastRequest.current.key : undefined;
    try {
      const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(signature));
      const fingerprint = Array.from(new Uint8Array(bytes)).join(".");
      try {
        const [storedFingerprint, storedKey] = (sessionStorage.getItem(storageKey) ?? "").split(
          ":",
        );
        if (storedFingerprint === fingerprint && storedKey) key = storedKey;
      } catch {
        /* In-memory request identity covers retries on this page. */
      }
      key ??= crypto.randomUUID();
      lastRequest.current = { signature, key };
      try {
        sessionStorage.setItem(storageKey, fingerprint + ":" + key);
      } catch {
        /* Optional storage. */
      }
      if (source === "ai_live") {
        const createdTask = await launchLiveExamTask({
          question_count: totalCount,
          duration_minutes: minutes,
          idempotency_key: key,
          interview_agent: body.interview_agent,
        });
        try {
          sessionStorage.removeItem(storageKey);
        } catch {
          /* Optional storage. */
        }
        lastRequest.current = undefined;
        setLaunchedTaskId(createdTask.id);
        setLaunchedFallbackTask(createdTask);
        if (onLiveExamStarted) {
          onLiveExamStarted(createdTask);
        }
        return;
      }
      const attempt = await api.post<Attempt>("/exams", { ...body, idempotency_key: key });
      try {
        sessionStorage.removeItem(storageKey);
      } catch {
        /* Optional storage. */
      }
      lastRequest.current = undefined;
      navigate(examHref(attempt.id, attempt.status !== "ACTIVE"));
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
          try {
            sessionStorage.removeItem(storageKey);
          } catch {
            /* Optional storage. */
          }
          lastRequest.current = undefined;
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

  const activeLaunchedTask = launchedTaskId
    ? tasks.find((item) => item.id === launchedTaskId) ?? launchedFallbackTask
    : null;

  async function startMobileFlashcardRetest(opts?: {
    id?: string;
    count?: number;
    minutes?: number;
    types?: CanonicalQuestionFormat[];
  }) {
    if (activeRequest.current || starting) return;
    activeRequest.current = true;
    setStarting(true);
    setStartingDeckId(opts?.id ?? "weakness-3");
    setError("");
    setLlmErrorCode(null);
    setQuickUnavailable(false);
    const qCount = opts?.count ?? 3;
    const durMins = opts?.minutes ?? 10;
    const qTypes: CanonicalQuestionFormat[] = opts?.types ?? ["open", "spot_bug", "single_choice"];
    const mobileBody = {
      kind: "bank_exam",
      question_count: qCount,
      duration_minutes: durMins,
      interview_agent: {
        mode: "test" as ExamMode,
        source: "bank" as ExamSource,
        question_types: qTypes,
        question_mix: null,
        duration_minutes: durMins,
        difficulty: null,
        origin_session_id: positiveId(sessionId) ?? null,
        topic: query.trim(),
        interview_set_id: null,
      },
    };
    try {
      const attempt = await api.post<Attempt>("/exams", {
        ...mobileBody,
        idempotency_key: crypto.randomUUID(),
      });
      navigate(examHref(attempt.id, attempt.status !== "ACTIVE"));
    } catch (failure) {
      const problem = normalizeError(failure, errorMessage(failure));
      if (problem.status === 409 && problem.code === "CONFLICT") {
        setQuickUnavailable(true);
      } else {
        setError(problem);
      }
    } finally {
      activeRequest.current = false;
      setStarting(false);
      setStartingDeckId(null);
    }
  }

  if (isMobile) {
    const isDemoWs = getWorkspace() === "demo";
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
      meta: string;
      title: string;
      points: string[];
      cta: string;
      primary?: boolean;
      kind: "exam" | "voice";
      count?: number;
      minutes?: number;
      types?: CanonicalQuestionFormat[];
      testId: string;
    }> = [
      {
        id: "weakness-3",
        badge: copy("今日推荐", "Today"),
        meta: copy("3 题 · 8m", "3 Qs · 8m"),
        title: copy("薄弱项三题速测", "3-Card Weakness Check"),
        points: [
          copy("2 道核心简答 + 1 道排错", "2 open drills + 1 trap diagnosis"),
          copy("支持语音口述或点击作答", "Voice or tap to answer"),
          copy("完卷即更新能力坐标", "Updates competency radar"),
        ],
        cta: copy("开始刷卡 →", "Start cards →"),
        primary: true,
        kind: "exam",
        count: 3,
        minutes: 10,
        types: ["open", "spot_bug", "single_choice"],
        testId: "mobile-start-flashcard-exam-btn",
      },
      {
        id: "voice-15",
        badge: copy("口述实战", "Voice Live"),
        meta: copy(`${mobileVoiceMinutes} 分钟`, `${mobileVoiceMinutes} min`),
        title: copy("真人语音模拟面", "Voice Mock Interview"),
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
        badge: copy("情境排错", "Diagnosis"),
        meta: copy("3 题 · 8m", "3 Qs · 8m"),
        title: copy("高频排错与辨析", "Trap & Concept Drill"),
        points: [
          copy("优先抽取单选 / 多选 / 隐患排错", "Prioritizes choice & trap questions"),
          copy("通勤单手点选，也支持语音口述", "One-hand tap or voice answer"),
        ],
        cta: copy("开始刷卡 →", "Start cards →"),
        kind: "exam",
        count: 3,
        minutes: 8,
        types: ["single_choice", "multi_choice", "spot_bug"],
        testId: "mobile-start-debug-deck-btn",
      },
      {
        id: "sprint-5",
        badge: copy("综合冲刺", "Sprint"),
        meta: copy("5 题 · 12m", "5 Qs · 12m"),
        title: copy("五题综合摸底", "5-Card Quick Sprint"),
        points: [
          copy("覆盖核心能力域高频题", "Covers core domain topics"),
          copy("左右滑切题 · 随时标星", "Swipe cards · flag to review"),
        ],
        cta: copy("开始刷卡 →", "Start cards →"),
        kind: "exam",
        count: 5,
        minutes: 12,
        types: ["single_choice", "multi_choice", "spot_bug", "open"],
        testId: "mobile-start-sprint-deck-btn",
      },
    ];

    return (
      <section className="ib-v33-mob-exam-stage" data-testid="mobile-commute-exam-stage">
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
            {copy("滑卡速测", "Card Decks")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mobileExamMode === "voice"}
            className={`cp-m-seg-btn${mobileExamMode === "voice" ? " is-active" : ""}`}
            data-testid="mobile-exam-tab-voice"
            onClick={() => setMobileExamMode("voice")}
          >
            {copy("真人语音面", "Voice Mock")}
          </button>
        </div>

        <ErrorNotice error={error} />

        {mobileExamMode === "cards" ? (
          <>
            <SwipeCardDeck
              count={quickDecks.length}
              heading={copy("滑动挑一套开刷", "Swipe to pick a deck")}
              ariaLabel={copy("随身速测滑卡列表", "Quick test decks")}
              testId="mobile-exam-deck-carousel"
            >
              {quickDecks.map((deck) => {
                const busyThis = starting && startingDeckId === deck.id;
                const disabled = deck.kind === "exam" && (starting || isDemoWs);
                return (
                  <article
                    key={deck.id}
                    className={`cp-m-swipe-card cp-m-exam-deck-card${deck.primary ? " is-primary" : ""}`}
                    data-testid={`mobile-exam-deck-${deck.id}`}
                  >
                    <div className="cp-m-card-top">
                      <span className={`cp-m-card-badge${deck.primary ? " is-seal" : ""}`}>
                        {deck.badge}
                      </span>
                      <span className="cp-m-card-mono cp-tabular">{deck.meta}</span>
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
                          void startMobileFlashcardRetest({
                            id: deck.id,
                            count: deck.count,
                            minutes: deck.minutes,
                            types: deck.types,
                          });
                        }
                      }}
                    >
                      {deck.kind === "exam" && isDemoWs
                        ? copy("演示模式仅可预览", "Demo preview only")
                        : busyThis
                          ? copy("正在抽题…", "Preparing…")
                          : deck.cta}
                    </button>
                  </article>
                );
              })}
            </SwipeCardDeck>

            {quickUnavailable && (
              <p role="status" className="ib-v33-mob-desk-note">
                {copy(
                  "当前题库题型不足，可直接右滑选择「真人语音模拟面」或稍后在题库补充题目。",
                  "Not enough matching questions yet — swipe to Voice Mock or add bank items first.",
                )}
              </p>
            )}
          </>
        ) : (
          <article className="ib-v33-mob-card cp-m-voice-setup-card" data-testid="mobile-voice-mock-card">
            <div className="ib-v33-mob-card-top">
              <div className="cp-m-voice-setup-head">
                <span className="cp-m-card-badge is-seal">{copy("练习不计分", "Unscored")}</span>
                <h3>{copy("真人语音模拟面试", "Voice Interview Studio")}</h3>
              </div>
              <ExamTuningForkDoodle />
            </div>
            <p className="ib-v33-mob-card-desc">
              {copy(
                "选定时长即可开面，支持开口作答、随时打断或切换打字。",
                "Pick a duration to begin. Speak aloud, interrupt anytime, or switch to typing.",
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
            {FORMAT_CARDS.map((card) => {
              const qty = mix[card.key];
              const active = qty > 0;
              const displayTitle =
                card.key === "code"
                  ? copy("代码实操 (浏览器本地运行)", "Code (Local Browser Run)")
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
          <LiquidSegmented<ExamMode>
            value={mode}
            options={modeOptions}
            onChange={changeMode}
            ariaLabel={copy("作答用途", "Assessment mode")}
            size="sm"
          />

          <div className="cp-exam-side-block">
            <label className="cp-exam-field-label" htmlFor="cp-exam-topic-input">
              {copy("考察重点（选填）", "Focus topic (optional)")}
            </label>
            <input
              id="cp-exam-topic-input"
              type="search"
              maxLength={120}
              placeholder={copy(
                "如：Agent 状态机、RAG 评测…",
                "e.g. Agent state machine, RAG eval…",
              )}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>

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
            {source === "interview_set" && (
              <div className="cp-exam-set-picker">
                {sets.kind === "loading" && (
                  <small role="status">
                    {copy("正在读取面经套题…", "Loading interview sets…")}
                  </small>
                )}
                {sets.kind === "error" && (
                  <ErrorNotice error={sets.error} compact onRetry={() => setSetRetry((v) => v + 1)} />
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
                canDecrement={durationStep > 0}
                canIncrement={durationStep < DURATION_GEAR_STEPS - 1}
                onDecrement={() => setDurationStep((s) => Math.max(0, s - 1))}
                onIncrement={() => setDurationStep((s) => Math.min(DURATION_GEAR_STEPS - 1, s + 1))}
                decrementLabel={copy("减少 5 分钟", "Decrease 5 minutes")}
                incrementLabel={copy("增加 5 分钟", "Increase 5 minutes")}
                disabled={starting}
                testId="mobile-exam-duration-stepper"
                presets={DURATION_PRESETS.map((presetMin) => ({
                  label: copy(`${presetMin} 分`, `${presetMin}m`),
                  active: minutes === presetMin,
                  onSelect: () => setDurationStep(minutesToStep(presetMin)),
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
                  {DURATION_PRESETS.map((preset, idx) => {
                    const checked = minutes === preset;
                    const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
                      if (starting) return;
                      let nextIdx = -1;
                      if (event.key === "ArrowRight" || event.key === "ArrowDown") {
                        nextIdx = (idx + 1) % DURATION_PRESETS.length;
                      } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
                        nextIdx = (idx - 1 + DURATION_PRESETS.length) % DURATION_PRESETS.length;
                      } else if (event.key === "Home") {
                        nextIdx = 0;
                      } else if (event.key === "End") {
                        nextIdx = DURATION_PRESETS.length - 1;
                      }
                      if (nextIdx >= 0) {
                        event.preventDefault();
                        triggerTactile("segment");
                        setDurationStep(minutesToStep(DURATION_PRESETS[nextIdx]));
                      }
                    };
                    return (
                      <button
                        key={preset}
                        type="button"
                        role="radio"
                        aria-checked={checked}
                        disabled={starting}
                        className={`cp-exam-pill cp-tabular${checked ? " is-active" : ""}`}
                        onKeyDown={onKeyDown}
                        onClick={() => {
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
                : copy(`开始考核（共 ${totalCount} 题） →`, `Start Exam (${totalCount} Qs) →`)}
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
