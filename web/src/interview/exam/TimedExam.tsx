import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError, normalizeError, workspaceStorageKey, type StructuredExamAnswer } from "../../api/client";
import {
  sandboxApi,
  isExecutionResult,
  type RunExamCodeResponse,
  type SandboxExecStatus,
  type SandboxStatusResponse,
} from "../../api/sandbox";
import { onlineTarget } from "./sandboxTarget";
import { useLocale } from "../../i18n";
import { clearSavedDraft, useExamDraft } from "../../lib/useExamDraft";
import { invalidateExamState } from "../../query/client";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { ExamChronometer } from "../kit/ExamChronometer";
import { Icon } from "../kit/Icon";
import { ConfirmDialog } from "../kit/MotionFeedback";
import { Keycap, TactileButton } from "../kit/TactileControls";
import { triggerTactile } from "../kit/tactileFeedback";
import { HoldToTalkButton } from "../voice/HoldToTalkButton";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { useIsMobile, useMobileKeyboardOpen } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import { trackCodeIdeSession } from "../uxTelemetry";
import {
  appendCodeNote,
  CodeEditor,
  inferCodeLanguage,
  type SupportedCodeLang,
} from "./CodeEditor";
import {
  answered,
  CANONICAL_FORMATS,
  canonicalFormat,
  chatHref,
  errorMessage,
  examHref,
  formatLabel,
  parseBlankSegments,
  positiveId,
  useCopy,
  type Attempt,
  type CanonicalQuestionFormat,
} from "./examState";

type Position = { current: number; marked: number[] };

function readPosition(key: string): Position {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(key) ?? "null");
    if (
      saved &&
      typeof saved === "object" &&
      "current" in saved &&
      "marked" in saved &&
      Array.isArray(saved.marked)
    ) {
      const current = typeof saved.current === "number" ? (positiveId(saved.current) ?? 1) : 1;
      const marked = saved.marked.filter(
        (value: unknown): value is number =>
          typeof value === "number" && positiveId(value) !== undefined,
      );
      return { current, marked };
    }
  } catch {
    /* Exam remains answerable without localStorage. */
  }
  return { current: 1, marked: [] };
}

function useRemaining(attempt: Attempt, receivedAt: number) {
  const [now, setNow] = useState(() => ({ monotonic: performance.now(), wall: Date.now() }));
  const start = Date.parse(attempt.started_at ?? "");
  const serverNow = Date.parse(attempt.server_now ?? "");
  const deadline = attempt.deadline_at
    ? Date.parse(attempt.deadline_at)
    : start + attempt.duration_minutes * 60_000;
  useEffect(() => {
    const tick = () => setNow({ monotonic: performance.now(), wall: Date.now() });
    tick();
    const interval = globalThis.setInterval(tick, 250);
    const hasDoc =
      typeof document !== "undefined" && typeof document.addEventListener === "function";
    if (hasDoc) document.addEventListener("visibilitychange", tick);
    return () => {
      globalThis.clearInterval(interval);
      if (hasDoc) document.removeEventListener("visibilitychange", tick);
    };
  }, [receivedAt]);
  const effectiveNow = Number.isFinite(serverNow)
    ? serverNow + Math.max(0, now.monotonic - receivedAt)
    : now.wall;
  return Number.isFinite(deadline) ? Math.max(0, (deadline - effectiveNow) / 1000) : undefined;
}

function isTextEditableElement(target: EventTarget | null): boolean {
  if (!target || typeof target !== "object") return false;
  const el = target as {
    tagName?: string;
    type?: string;
    isContentEditable?: boolean;
    closest?: (selector: string) => unknown;
  };
  const tag = String(el.tagName ?? "").toUpperCase();
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag === "INPUT") {
    const inputType = String(el.type ?? "text").toLowerCase();
    return !["radio", "checkbox", "button", "submit", "reset"].includes(inputType);
  }
  if (el.isContentEditable) return true;
  if (typeof el.closest === "function" && el.closest(".cm-editor")) return true;
  return false;
}

function isRadioInput(target: EventTarget | null): boolean {
  if (!target || typeof target !== "object") return false;
  const el = target as { tagName?: string; type?: string };
  return (
    String(el.tagName ?? "").toUpperCase() === "INPUT" &&
    String(el.type ?? "").toLowerCase() === "radio"
  );
}

export function TimedExam({
  attempt,
  receivedAt,
  refresh,
  routeSession,
}: {
  attempt: Attempt;
  receivedAt: number;
  refresh: () => Promise<Attempt | undefined>;
  routeSession?: number;
}) {
  const copy = useCopy();
  const mqMobile = useIsMobile();
  const isMobile =
    mqMobile ||
    (typeof window !== "undefined" &&
      typeof window.innerWidth === "number" &&
      window.innerWidth > 0 &&
      window.innerWidth <= 768);
  // The focused exam route runs outside InterviewShell.
  useMobileKeyboardOpen(isMobile, { revealField: true, stickyHeader: ".cp-exam-topbar" });
  const english = useLocale() === "en";
  const caps = usePackCapabilities();
  const navigate = useNavigate();
  const storageKey = workspaceStorageKey("ia-exam-position:" + attempt.id);
  const [position, setPosition] = useState(() => readPosition(storageKey));
  const [confirmation, setConfirmation] = useState<"submit" | "leave">();
  const [working, setWorking] = useState(false);
  const [autoSubmitting, setAutoSubmitting] = useState(false);
  const [checkSubmission, setCheckSubmission] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [codeLangByOrder, setCodeLangByOrder] = useState<Record<number, SupportedCodeLang>>({});
  const [sandboxStatus, setSandboxStatus] = useState<SandboxStatusResponse | null>(null);
  const [sandboxResultsByOrder, setSandboxResultsByOrder] = useState<Record<number, RunExamCodeResponse>>({});
  const [selectedDevice, setSelectedDevice] = useState("");
  const [probe, setProbe] = useState(0);
  const [probeFailed, setProbeFailed] = useState(false);
  const targetDevice = onlineTarget(sandboxStatus, selectedDevice);
  const probing = sandboxStatus === null && !probeFailed;
  const [sandboxRunningOrder, setSandboxRunningOrder] = useState<number | null>(null);
  const [sandboxErrorByOrder, setSandboxErrorByOrder] = useState<Record<number, string | null>>({});
  const [mobileMatrixOpen, setMobileMatrixOpen] = useState(false);
  const [mobileCodeTab, setMobileCodeTab] = useState<"stem" | "code" | "voice">("stem");
  const swipeTouchStartRef = useRef<{ x: number; y: number } | null>(null);
  const ideStatsRef = useRef<{
    orderNo: number;
    language: string;
    usedTab: boolean;
    resetCount: number;
    fullscreenUsed: boolean;
  } | null>(null);
  const action = useRef(false);
  const mountedRef = useRef(true);
  const preTimeoutFlushed = useRef<number | null>(null);
  const timeoutSubmitAttempted = useRef<number | null>(null);
  const blankInputRefs = useRef<Map<string, HTMLInputElement>>(new Map());
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const remaining = useRemaining(attempt, receivedAt);
  const outOfTime = remaining === 0;
  const nearDeadline = remaining !== undefined && remaining > 0 && remaining <= 10;
  const draft = useExamDraft(
    attempt,
    !outOfTime && !checkSubmission && (!working || confirmation === "leave"),
    nearDeadline ? 200 : 800,
  );
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const questions = attempt.questions;
  const questionsRef = useRef(questions);
  questionsRef.current = questions;
  const order = questions.some((q) => q.order_no === position.current)
    ? position.current
    : (questions[0]?.order_no ?? 1);
  const index = questions.findIndex((q) => q.order_no === order);
  const question = questions[index];
  const fmt: CanonicalQuestionFormat = canonicalFormat(question?.answer_format ?? question?.qtype);
  const rawQuestionFormat = String(question?.answer_format ?? question?.qtype ?? "").toLowerCase();
  const isCodingQuestion = caps.hydrated && caps.canCodeIde && (fmt === "code" || rawQuestionFormat === "coding");
  const entry = draft.entries[index];
  const complete = draft.entries.filter((item, i) => answered(item.value, questions[i])).length;
  const hasConflict = draft.entries.some((item) => item.conflict);
  const marked = position.marked.includes(order);
  const origin = chatHref(attempt.origin_session_id ?? routeSession);
  const isAiLive = question?.ai_live ?? attempt.source === "ai_live";

  useEffect(() => {
    try {
      localStorage.setItem(storageKey, JSON.stringify(position));
    } catch {
      /* Optional storage. */
    }
  }, [position, storageKey]);

  useEffect(() => {
    if (remaining === undefined || remaining <= 0 || remaining > 1.5) return;
    if (preTimeoutFlushed.current === attempt.id) return;
    if (!draftRef.current.getEntries().some((e) => e.dirty && !e.conflict)) return;
    preTimeoutFlushed.current = attempt.id;
    void draftRef.current.flush().catch(() => undefined);
  }, [attempt.id, remaining]);

  useEffect(() => {
    if (!outOfTime || timeoutSubmitAttempted.current === attempt.id) return;
    if (action.current) return;
    timeoutSubmitAttempted.current = attempt.id;
    const runTimeoutSubmit = async () => {
      action.current = true;
      try {
        await draftRef.current.waitForSave().catch(() => undefined);
        const currentEntries = draftRef.current.getEntries();
        const hasAnyAnswer = currentEntries.some((item, i) => answered(item.value, questionsRef.current[i]));
        if (!hasAnyAnswer) {
          if (mountedRef.current) {
            await refresh();
          }
          return;
        }
        if (mountedRef.current) {
          setAutoSubmitting(true);
          setWorking(true);
        }
        await api.post(`/exams/${attempt.id}/submit`, { answers: [], auto_timeout: true });
        invalidateExamState();
        try {
          clearSavedDraft(attempt.id);
        } catch {
          /* Submitted record is safe on the server. */
        }
        if (mountedRef.current) {
          navigate(examHref(attempt.id, true, routeSession), { replace: true });
        }
      } catch {
        if (mountedRef.current) {
          await refresh();
        }
      } finally {
        action.current = false;
        if (mountedRef.current) {
          setAutoSubmitting(false);
          setWorking(false);
        }
      }
    };
    void runTimeoutSubmit();
  }, [attempt.id, navigate, outOfTime, refresh, routeSession]);

  useEffect(() => {
    if (draft.serverExam && draft.serverExam.status !== "ACTIVE") void refresh();
  }, [draft.serverExam, refresh]);

  const activeCodeLang: SupportedCodeLang = useMemo(() => {
    if (!question) return "python";
    return (
      codeLangByOrder[question.order_no] ??
      inferCodeLanguage(question.code_language, question.code_snippet, question.title)
    );
  }, [codeLangByOrder, question]);

  useEffect(() => {
    if (!isCodingQuestion) return;
    setSandboxStatus(null);
    setProbeFailed(false);
    const controller = new AbortController();
    void sandboxApi
      .getStatus(controller.signal)
      .then((status) => {
        if (!controller.signal.aborted) setSandboxStatus(status);
      })
      .catch(() => {
        if (!controller.signal.aborted) setProbeFailed(true);
      });
    return () => controller.abort();
  }, [isCodingQuestion, probe]);

  useEffect(() => {
    setMobileCodeTab("stem");
  }, [attempt.id, order]);

  const questionOrderNo = question?.order_no;
  const activeCodeLangRef = useRef(activeCodeLang);
  activeCodeLangRef.current = activeCodeLang;

  // Emit zero-PII UX-RSI Mini-IDE telemetry when leaving a code question
  useEffect(() => {
    if (fmt !== "code" || questionOrderNo === undefined) return;
    const orderNo = questionOrderNo;
    ideStatsRef.current = {
      orderNo,
      language: activeCodeLangRef.current,
      usedTab: false,
      resetCount: 0,
      fullscreenUsed: false,
    };
    return () => {
      const s = ideStatsRef.current;
      if (s && s.orderNo === orderNo) {
        trackCodeIdeSession({
          examId: attempt.id,
          orderNo: s.orderNo,
          language: s.language,
          usedTab: s.usedTab,
          resetCount: s.resetCount,
          fullscreenUsed: s.fullscreenUsed,
        });
      }
      ideStatsRef.current = null;
    };
  }, [attempt.id, fmt, questionOrderNo]);

  const select = (newOrder: number) => {
    triggerTactile("tick");
    if (isMobile && newOrder !== order) {
      window.scrollTo?.({ top: 0, behavior: "instant" });
    }
    setPosition((previous) => ({ ...previous, current: newOrder }));
  };

  const toggleMark = () => {
    triggerTactile("detent");
    setPosition((previous) => ({
      ...previous,
      marked: previous.marked.includes(order)
        ? previous.marked.filter((value) => value !== order)
        : [...previous.marked, order],
    }));
  };

  const toggleMultiOption = (optionIndex: number) => {
    if (!entry) return;
    triggerTactile("tick");
    const cur =
      entry.value && typeof entry.value === "object" && Array.isArray(entry.value.choice_indices)
        ? entry.value.choice_indices
        : [];
    const next = cur.includes(optionIndex)
      ? cur.filter((i) => i !== optionIndex)
      : [...cur, optionIndex].sort((a, b) => a - b);
    draft.edit(index, { choice_indices: next });
  };

  const shortcutStateRef = useRef({
    disabled: false,
    index,
    questions,
    question,
    fmt,
    entry,
    select,
    toggleMark,
    toggleMultiOption,
    draftEdit: draft.edit,
  });
  shortcutStateRef.current = {
    disabled: Boolean(confirmation || outOfTime || working || checkSubmission),
    index,
    questions,
    question,
    fmt,
    entry,
    select,
    toggleMark,
    toggleMultiOption,
    draftEdit: draft.edit,
  };

  // Keyboard cockpit shortcuts: Left/Right switch question, F mark, 1-9 select option.
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onKeyDown = (event: KeyboardEvent) => {
      const s = shortcutStateRef.current;
      if (s.disabled) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (isTextEditableElement(event.target)) return;
      if (event.key === "ArrowLeft" && s.index > 0 && !isRadioInput(event.target)) {
        event.preventDefault();
        s.select(s.questions[s.index - 1].order_no);
      } else if (
        event.key === "ArrowRight" &&
        s.index < s.questions.length - 1 &&
        !isRadioInput(event.target)
      ) {
        event.preventDefault();
        s.select(s.questions[s.index + 1].order_no);
      } else if (event.key.toLowerCase() === "f" && !event.repeat) {
        event.preventDefault();
        s.toggleMark();
      } else if (/^[1-9]$/.test(event.key) && s.entry && s.question?.options?.length) {
        const optIdx = Number(event.key) - 1;
        if (optIdx >= 0 && optIdx < s.question.options.length) {
          if (s.fmt === "single_choice") {
            event.preventDefault();
            triggerTactile("tick");
            s.draftEdit(s.index, optIdx);
          } else if (s.fmt === "multi_choice") {
            event.preventDefault();
            s.toggleMultiOption(optIdx);
          } else if (s.fmt === "spot_bug") {
            event.preventDefault();
            triggerTactile("tick");
            const prev = (
              s.entry.value && typeof s.entry.value === "object" ? s.entry.value : {}
            ) as StructuredExamAnswer;
            s.draftEdit(s.index, { choice_index: optIdx, reason: prev.reason ?? "" });
          }
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const runSandboxCode = async () => {
    if (!question || !isCodingQuestion || !targetDevice || sandboxRunningOrder !== null) return;
    const currentCode = typeof entry?.value === "string" ? entry.value : "";
    if (!currentCode.trim()) return;
    const targetOrder = question.order_no;
    setSandboxRunningOrder(targetOrder);
    setSandboxResultsByOrder(prev => {
      const next = { ...prev };
      delete next[targetOrder];
      return next;
    });
    setSandboxErrorByOrder((prev) => ({ ...prev, [targetOrder]: null }));
    try {
      const res = await sandboxApi.runExamQuestionCode(attempt.id, targetOrder, {
        code: currentCode,
        language: "python",
        device_id: targetDevice,
        queue_if_offline: false,
      });
      if (!isExecutionResult(res)) {
        const message = res?.task_id
          ? copy("仅收到任务回执，请在设备任务中查看进度。", "Request recorded. Check device tasks for progress.")
          : copy("未确认执行结果，请先在电脑上检查运行记录。", "Result unknown. Check the computer before retrying.");
        setSandboxErrorByOrder(prev => ({ ...prev, [targetOrder]: message }));
        return;
      }
      setSandboxResultsByOrder((prev) => ({ ...prev, [targetOrder]: res }));
    } catch (failure) {
      const msg = normalizeError(failure, copy("沙箱运行失败。", "Sandbox execution failed.")).message;
      setSandboxErrorByOrder((prev) => ({ ...prev, [targetOrder]: msg }));
    } finally {
      setSandboxRunningOrder((cur) => (cur === targetOrder ? null : cur));
    }
  };

  const sandboxStatusLabel = (status: SandboxExecStatus): string => {
    switch (status) {
      case "passed":
        return copy("用例通过", "Passed");
      case "failed":
        return copy("用例未通过", "Failed");
      case "no_test_cases":
        return copy("语法/运行完成 (无预设用例)", "Ran (no test cases)");
      case "timeout":
        return copy("执行超时", "Timeout");
      case "resource_exceeded":
        return copy("资源超限", "Resource exceeded");
      case "security_blocked":
        return copy("安全策略拦截", "Security blocked");
      case "unavailable":
        return copy("设备暂不可用", "Sandbox unavailable");
      default:
        return copy("运行异常", "Error");
    }
  };

  const currentSandboxResult = question ? sandboxResultsByOrder[question.order_no] : undefined;
  const currentSandboxError = question ? sandboxErrorByOrder[question.order_no] : undefined;
  const sandboxRunning = question ? sandboxRunningOrder === question.order_no : false;
  const currentCodeText = typeof entry?.value === "string" ? entry.value : "";
  const appendSpokenNote = (spoken: string) => {
    if (!spoken.trim()) return;
    const note = `${copy("思路备注", "Note")}: ${spoken}`;
    draft.edit(index, appendCodeNote(currentCodeText, activeCodeLang, note));
    if (isMobile) setMobileCodeTab("code");
  };

  const formatGroups = useMemo(() => {
    const groups: { format: CanonicalQuestionFormat; indices: number[] }[] = [];
    for (const f of CANONICAL_FORMATS) {
      const indices = questions
        .map((q, idx) => (canonicalFormat(q.answer_format ?? q.qtype) === f ? idx : -1))
        .filter((idx) => idx >= 0);
      if (indices.length > 0) groups.push({ format: f, indices });
    }
    return groups;
  }, [questions]);

  const submit = async () => {
    if (action.current || outOfTime || hasConflict || checkSubmission) return;
    action.current = true;
    setWorking(true);
    setError("");
    try {
      await draft.waitForSave().catch(() => undefined);
      const latest = draft.getEntries();
      if (latest.some((item) => item.conflict)) {
        setError(copy("请先处理草稿冲突。", "Resolve the draft conflict before submitting."));
        return;
      }
      const edits = draft.payload().filter((_, idx) => latest[idx]?.dirty);
      await api.post(`/exams/${attempt.id}/submit`, { answers: edits });
      invalidateExamState();
      try {
        clearSavedDraft(attempt.id);
      } catch {
        /* Submitted record is safe on the server. */
      }
      navigate(examHref(attempt.id, true, routeSession), { replace: true });
    } catch (failure) {
      const current = await refresh();
      if (current?.status === "ACTIVE" && failure instanceof ApiError && failure.status === 409) {
        draft.reconcile(current);
      }
      if (
        !current &&
        (!(failure instanceof ApiError) || failure.status >= 500 || failure.status === 409)
      ) {
        setCheckSubmission(true);
      }
      setError(normalizeError(failure, errorMessage(failure)));
    } finally {
      setConfirmation(undefined);
      setWorking(false);
      action.current = false;
    }
  };

  const leave = async () => {
    if (action.current) return;
    action.current = true;
    setWorking(true);
    setError(null);
    try {
      if (!outOfTime && !checkSubmission) await draft.flush();
      navigate(origin);
    } catch (failure) {
      setError(normalizeError(failure, errorMessage(failure)));
    } finally {
      setConfirmation(undefined);
      setWorking(false);
      action.current = false;
    }
  };

  if (!question) {
    return (
      <section className="ia-exam-card">
        <p>{copy("此答卷没有可作答的题目。", "This paper has no answerable questions.")}</p>
        <Link className="cp-btn cp-btn--secondary cp-btn--md" to={origin}>
          {copy("返回对话", "Return to chat")}
        </Link>
      </section>
    );
  }

  const totalSeconds = Math.max(60, (attempt.duration_minutes || 30) * 60);
  const [codeTitle, ...codeLines] = fmt === "code" ? question.title.trimStart().split(/\r?\n/) : [];
  const codeRequirements = codeLines.join("\n");
  const blankSegments =
    fmt === "fill_blank" ? parseBlankSegments(question.title, question.blanks_count ?? 1) : [];
  const slotCount = blankSegments.filter((seg) => seg.kind === "blank").length;
  const multiSelected =
    entry?.value && typeof entry.value === "object" && Array.isArray(entry.value.choice_indices)
      ? entry.value.choice_indices
      : [];
  const blanksValues =
    entry?.value && typeof entry.value === "object" && Array.isArray(entry.value.blanks)
      ? entry.value.blanks
      : [];
  const spotBugVal: StructuredExamAnswer =
    entry?.value && typeof entry.value === "object"
      ? entry.value
      : { choice_index: null, reason: typeof entry?.value === "string" ? entry.value : "" };

  const remainingSecondsSafe = Math.max(0, Math.floor(remaining ?? totalSeconds));
  const remainingMmSs = `${String(Math.floor(remainingSecondsSafe / 60)).padStart(2, "0")}:${String(
    remainingSecondsSafe % 60,
  ).padStart(2, "0")}`;

  return (
    <div className="cp-exam-cockpit" data-cockpit="obsidian">
      <header className="cp-exam-topbar">
        <div className="cp-exam-topgroup">
          <TactileButton
            variant="ghost"
            size="sm"
            leadingIcon={<Icon name="arrow-left" size={15} />}
            onClick={() => setConfirmation("leave")}
          >
            {isMobile ? copy("退出", "Exit") : copy("暂存退出", "Save & exit")}
          </TactileButton>
          <div className="cp-exam-title-wrap">
            <h1>{attempt.title}</h1>
            <div className="cp-exam-title-meta">
              <span className="cp-exam-meta-pill">
                {attempt.kind === "practice"
                  ? copy("自由练习卷", "Practice")
                  : copy("正式测评", "Formal assessment")}
              </span>
              {isAiLive ? (
                <span className="cp-exam-meta-pill is-live">
                  <Icon name="sparkles" size={12} />
                  {copy("本题由 AI 生成", "AI-generated item")}
                </span>
              ) : null}
              <small className="cp-exam-save-state">
                {autoSubmitting
                  ? copy("时间已到，正在自动交卷并评分…", "Time's up, auto-submitting…")
                  : outOfTime
                    ? copy("考试时间已到，正在同步结果…", "Time's up, syncing status…")
                    : draft.saving
                    ? copy("正在保存草稿…", "Saving…")
                    : draft.saveError || hasConflict
                      ? copy("草稿待同步", "Needs sync")
                      : draft.entries.some((item) => item.dirty)
                        ? copy("待保存", "Unsaved")
                        : copy("自动保存已就绪", "Autosave ready")}
              </small>
            </div>
          </div>
        </div>
        <div className="cp-m-exam-compact-pills">
          <span className="cp-m-exam-timer-pill cp-tabular" aria-label={copy("剩余时间", "Time remaining")}>
            <Icon name="clock" size={13} />
            <span>{remainingMmSs}</span>
          </span>
          <button
            type="button"
            className="cp-m-exam-matrix-btn cp-tabular"
            data-testid="mobile-exam-matrix-trigger"
            aria-expanded={mobileMatrixOpen}
            onClick={() => setMobileMatrixOpen(true)}
          >
            <span>{`${index + 1}/${questions.length}`}</span>
            <Icon name="chevron" size={13} />
          </button>
        </div>
        <div className="cp-exam-topgroup">
          <TactileButton
            variant="primary"
            size="md"
            disabled={outOfTime || working || hasConflict || checkSubmission}
            onClick={() => setConfirmation("submit")}
          >
            {isMobile ? copy("交卷", "Submit") : copy("交卷并生成报告", "Submit & grade")}
          </TactileButton>
        </div>
      </header>

      <div className={`cp-exam-layout${fmt === "code" ? " is-code-mode" : ""}`}>
        <aside
          className="cp-exam-console"
          aria-label={copy("考试仪表与题目矩阵", "Exam console and question matrix")}
        >
          <div className="cp-exam-chrono-wrap">
            <ExamChronometer
              remainingSeconds={remaining ?? totalSeconds}
              totalSeconds={totalSeconds}
              answeredCount={complete}
              totalQuestions={questions.length}
              label={copy("REMAINING", "REMAINING")}
              size={168}
            />
          </div>

          {formatGroups.length > 1 && (
            <div className="cp-exam-group-list">
              <h3>
                {copy(
                  `题型分布进度（${questions.length} 题）`,
                  `Format progress (${questions.length})`,
                )}
              </h3>
              <ul>
                {formatGroups.map((group) => {
                  const doneCount = group.indices.filter((idx) =>
                    answered(draft.entries[idx]?.value, questions[idx]),
                  ).length;
                  const activeInGroup = group.indices.includes(index);
                  return (
                    <li key={group.format} className={activeInGroup ? "is-active" : undefined}>
                      <button
                        type="button"
                        onClick={() => select(questions[group.indices[0]].order_no)}
                      >
                        <span className="cp-exam-group-name">
                          {formatLabel(group.format, copy)}
                        </span>
                        <span
                          className={`cp-exam-group-stat cp-tabular${doneCount === group.indices.length ? " is-done" : ""}`}
                        >
                          {doneCount}/{group.indices.length}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          <nav className="cp-exam-matrix-wrap" aria-label={copy("题目矩阵", "Question matrix")}>
            <div className="cp-exam-matrix">
              {questions.map((item, offset) => {
                const isDone = answered(draft.entries[offset]?.value, questions[offset]);
                const isFlagged = position.marked.includes(item.order_no);
                const isCurrent = index === offset;
                return (
                  <button
                    type="button"
                    key={item.order_no}
                    className={`cp-matrix-key cp-tabular${isCurrent ? " is-current" : ""}${isDone ? " is-done" : ""}${isFlagged ? " is-flagged" : ""}`}
                    aria-current={isCurrent ? "step" : undefined}
                    data-answered={isDone}
                    data-marked={isFlagged}
                    onClick={() => select(item.order_no)}
                    aria-label={
                      copy(`第 ${item.order_no} 题`, `Question ${item.order_no}`) +
                      (isDone ? copy("，已答", ", answered") : "") +
                      (isFlagged ? copy("，已标星", ", flagged") : "")
                    }
                  >
                    <span>{item.order_no}</span>
                    <span className="cp-matrix-led" aria-hidden="true" />
                  </button>
                );
              })}
            </div>
          </nav>

          <div className="cp-exam-hotkeys" aria-hidden="true">
            {fmt === "fill_blank" ? (
              <span>
                <Keycap livePress shortcutKey="TAB">
                  TAB
                </Keycap>{" "}
                {copy("跳空", "Next slot")}
              </span>
            ) : null}
            <span>
              <Keycap livePress shortcutKey="←">
                ←
              </Keycap>
              <Keycap livePress shortcutKey="→">
                →
              </Keycap>{" "}
              {copy("切题", "Nav")}
            </span>
            <span>
              <Keycap livePress shortcutKey="F">
                F
              </Keycap>{" "}
              {copy("标星", "Flag")}
            </span>
          </div>
        </aside>

        <section className="cp-exam-stage">
          {isMobile && questions.length > 1 && (
            <div
              className="cp-m-flashcard-progress"
              data-testid="mobile-flashcard-progress-bar"
              role="progressbar"
              aria-valuemin={1}
              aria-valuemax={questions.length}
              aria-valuenow={index + 1}
              aria-label={copy(`答题进度 ${index + 1} / ${questions.length}`, `Progress ${index + 1} / ${questions.length}`)}
            >
              {questions.map((item, offset) => {
                const isDone = answered(draft.entries[offset]?.value, questions[offset]);
                const isCurrent = offset === index;
                return (
                  <span
                    key={item.order_no}
                    className={`cp-m-flashcard-seg${isCurrent ? " is-current" : isDone ? " is-done" : ""}`}
                  />
                );
              })}
            </div>
          )}
          <div
            className={`cp-exam-question-card${fmt === "code" ? " is-code-split" : ""}`}
            onTouchStart={(event) => {
              swipeTouchStartRef.current = null;
              if (!isMobile || fmt === "code" || questions.length <= 1 || event.touches?.length !== 1) return;
              if (isTextEditableElement(event.target) || (event.target as Element).closest?.("pre, button, label")) return;
              const touch = event.touches?.[0];
              if (!touch) return;
              swipeTouchStartRef.current = { x: touch.clientX, y: touch.clientY };
            }}
            onTouchCancel={() => { swipeTouchStartRef.current = null; }}
            onTouchEnd={(event) => {
              const start = swipeTouchStartRef.current;
              swipeTouchStartRef.current = null;
              if (!start || !isMobile || fmt === "code") return;
              const touch = event.changedTouches?.[0];
              if (!touch) return;
              const dx = touch.clientX - start.x;
              const dy = touch.clientY - start.y;
              if (Math.abs(dx) < 64 || Math.abs(dx) < Math.abs(dy) * 1.4) return;
              if (dx < 0 && index < questions.length - 1) {
                triggerTactile("tick");
                select(questions[index + 1].order_no);
              } else if (dx > 0 && index > 0) {
                triggerTactile("tick");
                select(questions[index - 1].order_no);
              }
            }}
          >
            <header className="cp-exam-q-head">
              <div className="cp-exam-q-badges">
                <span className="cp-exam-q-badge cp-tabular">
                  {copy(
                    `第 ${index + 1} / ${questions.length} 题`,
                    `Q${index + 1} / ${questions.length}`,
                  )}{" "}
                  · {formatLabel(fmt, copy)}
                </span>
                {isMobile && questions.length > 1 && fmt !== "code" ? (
                  <span className="cp-m-swipe-hint">
                    {copy("左右滑切换题目", "Swipe to switch")}
                  </span>
                ) : null}
                {fmt === "multi_choice" ? (
                  <span className="cp-exam-q-rule">
                    {copy(
                      "漏选得部分分 · 错选不得分",
                      "Partial credit on subset · 0 on wrong pick",
                    )}
                  </span>
                ) : fmt === "fill_blank" ? (
                  <span className="cp-exam-q-rule">
                    {isMobile
                      ? copy("点击空位填写，按回车切换下一空", "Tap a blank and press Enter for the next")
                      : copy("关键词 + 语义双轨判分 · Tab 切换空位", "Keyword + semantic scoring · Tab switches slots")}
                  </span>
                ) : null}
              </div>
              <div className="cp-exam-q-right">
                {fmt === "multi_choice" ? (
                  <span className="cp-exam-picked-count cp-tabular">
                    {copy(`已勾选 ${multiSelected.length} 项`, `${multiSelected.length} selected`)}
                  </span>
                ) : null}
                {(question.skill || question.difficulty) && (
                  <span className="cp-exam-q-meta cp-tabular">
                    {[question.skill, question.difficulty ? `L${question.difficulty}` : null]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                )}
              </div>
            </header>

            {fmt === "code" ? (
              <div
                className="cp-exam-code-split"
                data-testid="exam-code-split-studio"
                data-mobile-code-tab={mobileCodeTab}
              >
                <div
                  className="cp-m-code-tabs"
                  role="tablist"
                  aria-label={copy("代码题视图切换", "Code question view tabs")}
                  data-testid="mobile-code-tab-bar"
                >
                  {(
                    [
                      { id: "stem" as const, zh: "题干要求", en: "Prompt" },
                      { id: "code" as const, zh: "思路要点", en: "Notes" },
                      { id: "voice" as const, zh: "语音备注", en: "Voice" },
                    ] as const
                  ).map((tab) => (
                    <button
                      key={tab.id}
                      type="button"
                      role="tab"
                      aria-selected={mobileCodeTab === tab.id}
                      className={`cp-m-code-tab${mobileCodeTab === tab.id ? " is-active" : ""}`}
                      onClick={() => setMobileCodeTab(tab.id)}
                    >
                      {copy(tab.zh, tab.en)}
                    </button>
                  ))}
                </div>
                <div className="cp-exam-code-stem">
                  <h2 id="ia-exam-question-title" className="cp-exam-q-title">
                    {question.order_no}. {codeTitle}
                  </h2>
                  {codeRequirements && (
                    <p id="ia-code-requirements" className="cp-exam-code-requirements">
                      {codeRequirements}
                    </p>
                  )}
                  {question.code_snippet ? (
                    <pre className="cp-exam-snippet">
                      <code>{question.code_snippet}</code>
                    </pre>
                  ) : null}
                  <p className="cp-exam-code-guide">
                    {isMobile
                      ? copy(
                          "请记录核心思路、数据结构、复杂度与边界条件；完整代码可在电脑端继续补充。",
                          "Note your core approach, data structures, complexity, and edge cases; write full code on desktop.",
                        )
                      : copy(
                          "请说明数据结构、边界条件和异常处理。只保留起始模板会视为未作答。",
                          "Explain your data structures, edge cases, and error handling. An unchanged starter counts as unanswered.",
                        )}
                  </p>
                </div>

                <fieldset
                  className="cp-exam-answer-fieldset cp-exam-code-ide-col"
                  aria-labelledby="ia-exam-question-title"
                  aria-describedby={codeRequirements ? "ia-code-requirements" : undefined}
                  disabled={!entry || outOfTime || working || checkSubmission}
                >
                  <CodeEditor
                    key={`${attempt.id}-${question.order_no}`}
                    value={typeof entry?.value === "string" ? entry.value : ""}
                    onChange={(next) => draft.edit(index, next)}
                    language={activeCodeLang}
                    onLanguageChange={(nextLang) => {
                      setCodeLangByOrder((prev) => ({ ...prev, [question.order_no]: nextLang }));
                      if (ideStatsRef.current) ideStatsRef.current.language = nextLang;
                    }}
                    starterCode={question.starter_code}
                    codeSnippet={question.code_snippet}
                    disabled={!entry || outOfTime || working || checkSubmission}
                    ariaLabel={copy("我的代码", "My code")}
                    placeholder={copy(
                      "在此编写核心实现代码或状态机…",
                      "Write your implementation or state machine here…",
                    )}
                    onTabUsed={() => {
                      if (ideStatsRef.current) ideStatsRef.current.usedTab = true;
                    }}
                    onTemplateReset={() => {
                      if (ideStatsRef.current) ideStatsRef.current.resetCount += 1;
                    }}
                    onFullscreenToggle={(fs) => {
                      if (fs && ideStatsRef.current) ideStatsRef.current.fullscreenUsed = true;
                    }}
                    extraToolbarSlot={
                      <HoldToTalkButton
                        key={`${attempt.id}-${order}`}
                        variant="compact"
                        english={english}
                        disabled={!entry || outOfTime || working || checkSubmission}
                        testId="exam-code-voice-note"
                        onTranscript={appendSpokenNote}
                      />
                    }
                  />
                  <div
                    className="cp-exam-sandbox-bar ib-v5-wasm-box"
                    data-testid="exam-sandbox-panel"
                    style={{ backgroundColor: "var(--bg-surface)", color: "var(--text-primary)" }}
                  >
                    <div className="ib-v5-wasm-head">
                      <div className="ib-v5-hub-toolbar">
                        {((sandboxStatus?.paired_devices?.length ?? 0) > 1 || !!selectedDevice) && (
                          <select
                            aria-label={copy("选择运行代码的电脑", "Choose a computer")}
                            value={selectedDevice}
                            disabled={sandboxRunning}
                            onChange={event => setSelectedDevice(event.target.value)}
                          >
                            <option value="">{copy("选择电脑", "Choose a computer")}</option>
                            {sandboxStatus?.paired_devices?.map(id => (
                              <option key={id} value={id} disabled={!sandboxStatus?.online_devices?.includes(id)}>
                                {copy("设备", "Device")} {id}
                                {!sandboxStatus?.online_devices?.includes(id) && copy("（离线）", " (offline)")}
                              </option>
                            ))}
                          </select>
                        )}
                        <TactileButton
                          type="button"
                          variant="secondary"
                          size="sm"
                          data-testid="exam-run-code-sandbox-btn"
                          disabled={
                            !entry ||
                            outOfTime ||
                            working ||
                            checkSubmission ||
                            sandboxRunning ||
                            !targetDevice ||
                            !currentCodeText.trim() ||
                            activeCodeLang !== "python"
                          }
                          onClick={() => void runSandboxCode()}
                        >
                          {sandboxRunning
                            ? copy("沙箱运行中…", "Running in sandbox…")
                            : copy("在配对电脑上运行", "Run on paired computer")}
                        </TactileButton>
                        {activeCodeLang === "python" && (
                          <TactileButton
                            type="button"
                            variant="secondary"
                            size="sm"
                            disabled={probing || sandboxRunning}
                            onClick={() => setProbe(n => n + 1)}
                          >
                            {probing ? copy("检查中…", "Checking…") : copy("检查电脑连接", "Check connection")}
                          </TactileButton>
                        )}
                        {activeCodeLang !== "python" ? (
                          <span className="ib-v5-section-sub">
                            {copy("电脑运行仅支持 Python", "Device execution supports Python only")}
                          </span>
                        ) : !probing ? (
                          <span
                            className="cp-exam-meta-pill cp-tabular"
                            data-testid="exam-sandbox-status-pill"
                            role="status"
                          >
                            {probeFailed
                              ? copy("连接检查失败，请重试", "Could not check the connection. Try again.")
                              : targetDevice
                                ? copy("代码将经服务器发送至设备", "Code goes via the server to device") + " " + targetDevice
                                : sandboxStatus?.online_devices?.length
                                  ? copy("请选择在线电脑", "Choose a connected computer")
                                  : isMobile
                                    ? copy("连接电脑后可试跑 Python 代码", "Connect a computer to test Python code")
                                    : copy("运行前请连接电脑，也可以在上方浏览器中试跑", "Connect a computer or try the browser above")}
                          </span>
                        ) : null}
                      </div>
                      {currentSandboxResult && (
                        <span
                          className={`cp-exam-meta-pill cp-tabular${
                            currentSandboxResult.status === "passed" ? " is-live" : ""
                          }`}
                          data-testid="exam-sandbox-result-status"
                        >
                          {sandboxStatusLabel(currentSandboxResult.status)} ·{" "}
                          {currentSandboxResult.total_count > 0 && (
                            <>{currentSandboxResult.passed_count}/{currentSandboxResult.total_count} ·{" "}</>
                          )}
                          {Math.round(currentSandboxResult.duration_ms)} ms
                        </span>
                      )}
                    </div>

                    {currentSandboxError && (
                      <p
                        role="alert"
                        className="ib-v5-section-sub"
                        data-testid="exam-sandbox-error"
                      >
                        {currentSandboxError}
                      </p>
                    )}

                    {currentSandboxResult && (
                      <div className="ib-v5-hairline-list">
                        {currentSandboxResult.test_results.length > 0 && (
                          <div>
                            {currentSandboxResult.test_results.map((tc, tcIdx) => (
                              <div
                                key={`${tc.name}-${tcIdx}`}
                                data-testid={`exam-sandbox-case-${tcIdx}`}
                                className="ib-v5-hairline-row"
                              >
                                <span className="cp-tabular">
                                  {tc.passed ? "PASS" : "FAIL"} · {tc.name}
                                </span>
                                {(tc.error || tc.stderr) && (
                                  <span className="ib-v5-section-sub">
                                    {(tc.error || tc.stderr || "").slice(0, 140)}
                                  </span>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                        {(currentSandboxResult.stdout || currentSandboxResult.stderr) && (
                          <pre className="ib-v5-wasm-out">
                            <code>
                              {[
                                currentSandboxResult.stdout ? `stdout:\n${currentSandboxResult.stdout}` : "",
                                currentSandboxResult.stderr ? `stderr:\n${currentSandboxResult.stderr}` : "",
                              ]
                                .filter(Boolean)
                                .join("\n")}
                            </code>
                          </pre>
                        )}
                      </div>
                    )}
                  </div>
                </fieldset>
                <div className="cp-m-code-voice-pane">
                  <p className="cp-exam-code-guide">
                    {copy(
                      "用语音口述思路，转写后将自动作为注释追加到你的代码末尾。",
                      "Dictate your approach; the transcript appends as a comment in your code.",
                    )}
                  </p>
                  <HoldToTalkButton
                    key={`${attempt.id}-${order}`}
                    variant="bar"
                    english={english}
                    disabled={!entry || outOfTime || working || checkSubmission}
                    testId="exam-code-mobile-voice-note"
                    onTranscript={appendSpokenNote}
                  />
                </div>
              </div>
            ) : (
              <>
                {fmt === "fill_blank" ? (
                  <div className="cp-blank-sentence" id="ia-exam-question-title">
                    {(() => {
                      let renderedBlankOrdinal = 0;
                      return blankSegments.map((seg, sIdx) => {
                        if (seg.kind === "text") {
                          return <span key={`${order}-t-${sIdx}`}>{seg.text}</span>;
                        }
                        const ordinal = renderedBlankOrdinal++;
                        const refKey = `${order}:${ordinal}`;
                        return (
                          <input
                            key={`${order}-b-${sIdx}-${seg.index}`}
                            ref={(el) => {
                              if (el) {
                                blankInputRefs.current.set(refKey, el);
                              } else {
                                blankInputRefs.current.delete(refKey);
                              }
                            }}
                            type="text"
                            enterKeyHint={ordinal + 1 < slotCount ? "next" : "done"}
                            className={`cp-blank-slot${(blanksValues[seg.index] ?? "").trim() ? " is-filled" : ""}`}
                            aria-label={copy(`第 ${seg.index + 1} 空`, `Blank ${seg.index + 1}`)}
                            placeholder={copy(`第 ${seg.index + 1} 空…`, `Slot ${seg.index + 1}…`)}
                            disabled={!entry || outOfTime || working || checkSubmission}
                            value={blanksValues[seg.index] ?? ""}
                            onChange={(event) => {
                              const count = Math.max(
                                question.blanks_count ?? 1,
                                seg.index + 1,
                                blanksValues.length,
                              );
                              const next = Array.from({ length: count }, (_, idx) =>
                                idx === seg.index
                                  ? event.target.value
                                  : String(blanksValues[idx] ?? ""),
                              );
                              draft.edit(index, { blanks: next });
                            }}
                            onKeyDown={(event) => {
                              if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
                              if ((event.key === "Tab" || event.key === "Enter") && !event.shiftKey) {
                                const nextInput = blankInputRefs.current.get(`${order}:${ordinal + 1}`);
                                if (nextInput) {
                                  event.preventDefault();
                                  triggerTactile("tick");
                                  nextInput.focus();
                                } else if (event.key === "Enter") {
                                  event.preventDefault();
                                  event.currentTarget.blur();
                                }
                              }
                            }}
                          />
                        );
                      });
                    })()}
                  </div>
                ) : (
                  <h2 id="ia-exam-question-title" className="cp-exam-q-title">
                    {question.order_no}. {question.title}
                  </h2>
                )}

                {question.code_snippet ? (
                  fmt === "case_proposal" ? (
                    <div className="cp-case-exhibit" role="region" aria-label={copy("案例背景材料", "Case exhibit")}>
                      <span className="cp-case-exhibit-tag">
                        {copy("案例背景与已知条件", "Case Exhibit & Given Facts")}
                      </span>
                      <p className="cp-case-exhibit-body">{question.code_snippet}</p>
                    </div>
                  ) : (
                    <pre className="cp-exam-snippet">
                      <code>{question.code_snippet}</code>
                    </pre>
                  )
                ) : null}

                <fieldset
                  className="cp-exam-answer-fieldset"
                  aria-labelledby="ia-exam-question-title"
                  disabled={!entry || outOfTime || working || checkSubmission}
                >
              {fmt === "single_choice" && (
                <div className="cp-exam-options">
                  {question.options?.map((option, optIdx) => {
                    const selected = entry?.value === optIdx;
                    return (
                      <label
                        key={optIdx}
                        className={`cp-exam-option${selected ? " is-selected" : ""}`}
                      >
                        <input
                          type="radio"
                          name={`ia-exam-answer-${order}`}
                          checked={selected}
                          onChange={() => {
                            triggerTactile("tick");
                            draft.edit(index, optIdx);
                          }}
                        />
                        <span className="cp-exam-option-radio" aria-hidden="true" />
                        <Keycap>
                          {optIdx < 26 ? String.fromCharCode(65 + optIdx) : optIdx + 1}
                        </Keycap>
                        <span className="cp-exam-option-text">{option}</span>
                      </label>
                    );
                  })}
                </div>
              )}

              {fmt === "multi_choice" && (
                <div className="cp-exam-options">
                  {question.options?.map((option, optIdx) => {
                    const checked = multiSelected.includes(optIdx);
                    return (
                      <label
                        key={optIdx}
                        className={`cp-exam-option is-multi${checked ? " is-selected" : ""}`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleMultiOption(optIdx)}
                        />
                        <span
                          className={`cp-exam-option-box${checked ? " is-checked" : ""}`}
                          aria-hidden="true"
                        >
                          {checked ? <Icon name="check" size={12} /> : null}
                        </span>
                        <Keycap>
                          {optIdx < 26 ? String.fromCharCode(65 + optIdx) : optIdx + 1}
                        </Keycap>
                        <span className="cp-exam-option-text">{option}</span>
                      </label>
                    );
                  })}
                </div>
              )}

              {fmt === "spot_bug" && (
                <div className="cp-spot-bug-wrap">
                  {question.options && question.options.length > 0 && (
                    <div className="cp-exam-options">
                      {question.options.map((option, optIdx) => {
                        const selected = spotBugVal.choice_index === optIdx;
                        return (
                          <label
                            key={optIdx}
                            className={`cp-exam-option${selected ? " is-selected" : ""}`}
                          >
                            <input
                              type="radio"
                              name={`ia-exam-spot-${order}`}
                              checked={selected}
                              onChange={() => {
                                triggerTactile("tick");
                                draft.edit(index, {
                                  choice_index: optIdx,
                                  reason: spotBugVal.reason ?? "",
                                });
                              }}
                            />
                            <span className="cp-exam-option-radio" aria-hidden="true" />
                            <Keycap>
                              {optIdx < 26 ? String.fromCharCode(65 + optIdx) : optIdx + 1}
                            </Keycap>
                            <span className="cp-exam-option-text">{option}</span>
                          </label>
                        );
                      })}
                    </div>
                  )}
                  <div className="cp-exam-voice-row">
                    <span>{copy("根因与修复说明", "Root cause & fix")}</span>
                    <HoldToTalkButton
                      key={`${attempt.id}-${order}`}
                      variant="compact"
                      english={english}
                      disabled={!entry || outOfTime || working || checkSubmission}
                      testId="exam-spotbug-voice-btn"
                      onTranscript={(spoken) => {
                        const prev = spotBugVal.reason ?? "";
                        const sep = prev && !prev.endsWith(" ") ? " " : "";
                        draft.edit(index, {
                          choice_index: spotBugVal.choice_index ?? null,
                          reason: `${prev}${sep}${spoken}`,
                        });
                      }}
                    />
                  </div>
                  <textarea
                    rows={4}
                    maxLength={10000}
                    className="cp-exam-textarea"
                    aria-label={copy("简述根因与修复方案", "Explain root cause and fix")}
                    placeholder={copy(
                      "简述触发根因及生产修复方案…",
                      "Briefly explain the root cause and fix…",
                    )}
                    value={spotBugVal.reason ?? ""}
                    onChange={(event) =>
                      draft.edit(index, {
                        choice_index: spotBugVal.choice_index ?? null,
                        reason: event.target.value,
                      })
                    }
                  />
                </div>
              )}

              {fmt === "case_proposal" && (() => {
                const CASE_FRAMEWORKS: readonly {
                  id: string;
                  zh: string;
                  en: string;
                  sections: readonly { key: string; zh: string; en: string; phZh: string; phEn: string }[];
                }[] = [
                  {
                    id: "mece_case",
                    zh: "MECE 商业拆解",
                    en: "MECE Case",
                    sections: [
                      {
                        key: "diagnosis",
                        zh: "01 · 核心问题界定与关键假设",
                        en: "01 · Problem Framing & Key Hypotheses",
                        phZh: "明确业务目标、核心矛盾、边界条件与待验证假设…",
                        phEn: "Define objective, core bottleneck, constraints & key hypotheses…",
                      },
                      {
                        key: "analysis",
                        zh: "02 · 多维拆解与数据/逻辑推演",
                        en: "02 · Structured Breakdown & Sizing",
                        phZh: "按客群、漏斗、成本收益或竞争格局进行互不重叠的拆解推演…",
                        phEn: "Break down mutually exclusive drivers with quantitative reasoning…",
                      },
                      {
                        key: "proposal",
                        zh: "03 · 分阶段落地方案、风险与验收指标",
                        en: "03 · Action Plan, Risks & Success Metrics",
                        phZh: "给出短中长期落地动作、资源权衡、护栏风险与北极星验收指标…",
                        phEn: "Propose phased actions, trade-offs, guardrails & North Star metrics…",
                      },
                    ],
                  },
                  {
                    id: "policy_action",
                    zh: "问题-原因-对策（申论/综合）",
                    en: "Issue-Cause-Policy",
                    sections: [
                      {
                        key: "diagnosis",
                        zh: "01 · 现象概括与本质定性",
                        en: "01 · Situation Summary & Core Nature",
                        phZh: "紧扣材料提炼核心问题、涉及主体与现实意义…",
                        phEn: "Summarize core issues, stakeholders & policy significance…",
                      },
                      {
                        key: "analysis",
                        zh: "02 · 多维成因与机制剖析",
                        en: "02 · Root-Cause & Institutional Analysis",
                        phZh: "从制度机制、资源配置、协同执行等维度剖析深层原因…",
                        phEn: "Analyze institutional, resource & coordination root causes…",
                      },
                      {
                        key: "proposal",
                        zh: "03 · 针对性对策与长效保障",
                        en: "03 · Actionable Countermeasures & Safeguards",
                        phZh: "提出主体明确、权责清晰、可闭环督办的具体举措与长效机制…",
                        phEn: "Provide concrete, accountable measures and long-term safeguards…",
                      },
                    ],
                  },
                  {
                    id: "star_retro",
                    zh: "STAR 实战方案推演",
                    en: "STAR Proposal",
                    sections: [
                      {
                        key: "diagnosis",
                        zh: "01 · 情境挑战与目标约束 (S/T)",
                        en: "01 · Situation & Target Constraints (S/T)",
                        phZh: "界定业务背景、资源时限约束与必须达成的量化目标…",
                        phEn: "Define context, resource/time constraints & measurable target…",
                      },
                      {
                        key: "analysis",
                        zh: "02 · 关键决策与推进策略 (A)",
                        en: "02 · Key Decisions & Execution Strategy (A)",
                        phZh: "阐述方案选型取舍、跨部门协同动作与关键卡点突破…",
                        phEn: "Detail trade-offs, cross-team alignment & bottleneck resolution…",
                      },
                      {
                        key: "proposal",
                        zh: "03 · 预期结果与复盘沉淀 (R)",
                        en: "03 · Expected Outcomes & Guardrails (R)",
                        phZh: "量化预期业务产出、风险预案与可复用的方法论沉淀…",
                        phEn: "Quantify expected impact, fallback plans & reusable takeaways…",
                      },
                    ],
                  },
                ];

                const curObj =
                  entry?.value && typeof entry.value === "object" && Array.isArray(entry.value.sections)
                    ? entry.value
                    : null;
                const activeFwId = curObj?.framework ?? "mece_case";
                const activeFw = CASE_FRAMEWORKS.find((f) => f.id === activeFwId) ?? CASE_FRAMEWORKS[0];
                const curSections = activeFw.sections.map((tpl, sIdx) => {
                  const matched =
                    curObj?.sections?.find((s) => s.key === tpl.key) ?? curObj?.sections?.[sIdx];
                  return {
                    key: tpl.key,
                    title: copy(tpl.zh, tpl.en),
                    body: matched?.body ?? (sIdx === 0 && typeof entry?.value === "string" ? entry.value : ""),
                    placeholder: copy(tpl.phZh, tpl.phEn),
                  };
                });

                const selectFramework = (fwId: string) => {
                  const nextFw = CASE_FRAMEWORKS.find((f) => f.id === fwId) ?? CASE_FRAMEWORKS[0];
                  draft.edit(index, {
                    framework: nextFw.id,
                    sections: nextFw.sections.map((tpl, sIdx) => ({
                      key: tpl.key,
                      title: copy(tpl.zh, tpl.en),
                      body: curSections[sIdx]?.body ?? "",
                    })),
                  });
                };

                const updateSectionBody = (secIdx: number, nextBody: string) => {
                  draft.edit(index, {
                    framework: activeFw.id,
                    sections: curSections.map((sec, i) => ({
                      key: sec.key,
                      title: sec.title,
                      body: i === secIdx ? nextBody : sec.body,
                    })),
                  });
                };

                return (
                  <div className="cp-case-studio" data-testid="cp-case-proposal-studio">
                    <div className="cp-case-toolbar">
                      <span className="cp-case-toolbar-label">
                        {copy("作答结构模板：", "Structure template:")}
                      </span>
                      <div className="cp-case-fw-pills" role="tablist" aria-label={copy("案例结构框架", "Case frameworks")}>
                        {CASE_FRAMEWORKS.map((fw) => (
                          <button
                            key={fw.id}
                            type="button"
                            role="tab"
                            aria-selected={activeFw.id === fw.id}
                            className={`cp-case-fw-pill${activeFw.id === fw.id ? " is-active" : ""}`}
                            onClick={() => selectFramework(fw.id)}
                          >
                            {copy(fw.zh, fw.en)}
                          </button>
                        ))}
                      </div>
                    </div>
                    <div className="cp-case-sections">
                      {curSections.map((sec, secIdx) => (
                        <div key={sec.key} className="cp-case-section-card">
                          <label className="cp-case-section-label" htmlFor={`cp-case-sec-${order}-${sec.key}`}>
                            <span>{sec.title}</span>
                            <small className="cp-tabular">{sec.body.length} {copy("字", "chars")}</small>
                          </label>
                          <textarea
                            id={`cp-case-sec-${order}-${sec.key}`}
                            rows={4}
                            maxLength={10000}
                            className="cp-exam-textarea cp-case-textarea"
                            aria-label={sec.title}
                            placeholder={sec.placeholder}
                            value={sec.body}
                            onChange={(e) => updateSectionBody(secIdx, e.target.value)}
                          />
                        </div>
                      ))}
                    </div>
                  </div>
                );
              })()}

              {fmt === "open" && (
                <div className="cp-exam-open-wrap">
                  <div className="cp-exam-voice-row">
                    <span>{copy("结构化作答", "Structured answer")}</span>
                    <HoldToTalkButton
                      key={`${attempt.id}-${order}`}
                      variant="compact"
                      english={english}
                      disabled={!entry || outOfTime || working || checkSubmission}
                      testId="exam-open-voice-btn"
                      onTranscript={(spoken) => {
                        const prev = typeof entry?.value === "string" ? entry.value : "";
                        const sep = prev && !prev.endsWith(" ") ? " " : "";
                        draft.edit(index, `${prev}${sep}${spoken}`);
                      }}
                    />
                  </div>
                  <textarea
                    rows={8}
                    maxLength={30000}
                    className="cp-exam-textarea"
                    spellCheck={true}
                    aria-label={copy("我的答案", "My answer")}
                    placeholder={
                      caps.canCodeIde
                        ? copy(
                            "在此清晰阐述你的架构思路、取舍与边界处理…",
                            "Write your structured technical answer here…",
                          )
                        : copy(
                            "请按「结论先行 → MECE 拆解 → 定量测算 → 风险与落地」结构化作答…",
                            "Structure your answer: Recommendation → MECE breakdown → Sizing → Risks & Next steps…",
                          )
                    }
                    value={typeof entry?.value === "string" ? entry.value : ""}
                    onChange={(event) => draft.edit(index, event.target.value)}
                  />
                </div>
              )}
                </fieldset>
              </>
            )}

            {entry?.conflict && (
              <div className="ia-exam-conflict" role="alert">
                <p>
                  {copy(
                    "此题在另一处有更新。保留本地内容还是使用服务器版本？",
                    "This answer changed elsewhere. Keep local edits or use the server version?",
                  )}
                </p>
                <TactileButton
                  size="sm"
                  variant="primary"
                  onClick={() => draft.resolveConflict(index, true)}
                >
                  {copy("保留本地修改", "Keep local edits")}
                </TactileButton>
                <TactileButton
                  size="sm"
                  variant="secondary"
                  onClick={() => draft.resolveConflict(index, false)}
                >
                  {copy("使用服务器版本", "Use server version")}
                </TactileButton>
              </div>
            )}

            {(error || draft.saveError) && (
              <ErrorNotice error={error || draft.saveError} compact />
            )}
          </div>

          <footer className="cp-exam-stage-foot">
            <TactileButton
              variant="secondary"
              size="md"
              disabled={index <= 0}
              leadingIcon={<Icon name="arrow-left" size={15} />}
              onClick={() => select(questions[index - 1].order_no)}
            >
              {isMobile ? copy("上题", "Prev") : copy("上一题", "Previous")}
            </TactileButton>

            <div className="cp-exam-stage-right">
              <TactileButton
                variant={marked ? "primary" : "secondary"}
                size="md"
                aria-pressed={marked}
                leadingIcon={<Icon name="bookmark" size={15} />}
                onClick={toggleMark}
              >
                {marked
                  ? isMobile
                    ? copy("已标", "Saved")
                    : copy("已标星复查", "Flagged")
                  : isMobile
                    ? copy("标星", "Flag")
                    : copy("标星复查", "Flag")}
              </TactileButton>
              {index < questions.length - 1 ? (
                <TactileButton
                  variant="primary"
                  size="md"
                  onClick={() => select(questions[index + 1].order_no)}
                >
                  {isMobile ? copy("下一题 →", "Next →") : copy("下一题 →", "Next →")}
                </TactileButton>
              ) : (
                <TactileButton
                  variant="primary"
                  size="md"
                  disabled={outOfTime || working || hasConflict || checkSubmission}
                  onClick={() => setConfirmation("submit")}
                >
                  {isMobile ? copy("交卷", "Submit") : copy("交卷并生成报告", "Submit & grade")}
                </TactileButton>
              )}
            </div>
          </footer>
        </section>
      </div>

      <MobileBottomSheet
        open={mobileMatrixOpen}
        onClose={() => setMobileMatrixOpen(false)}
        title={copy(`题目矩阵（已答 ${complete} / ${questions.length}）`, `Question Matrix (${complete} / ${questions.length})`)}
        testId="mobile-exam-matrix-sheet"
        closeLabel={copy("关闭题目矩阵", "Close question matrix")}
        footer={
          <div className="cp-m-matrix-foot">
            <TactileButton variant="secondary" size="md" onClick={() => setMobileMatrixOpen(false)}>
              {copy("继续答题", "Keep answering")}
            </TactileButton>
            <TactileButton
              variant="primary"
              size="md"
              disabled={outOfTime || working || hasConflict || checkSubmission}
              onClick={() => {
                setMobileMatrixOpen(false);
                setConfirmation("submit");
              }}
            >
              {copy("交卷并评分", "Submit & grade")}
            </TactileButton>
          </div>
        }
      >
        <div className="cp-m-matrix-legend">
          <span>
            <i className="is-done" /> {copy(`已答 ${complete}`, `Done ${complete}`)}
          </span>
          <span>
            <i className="is-current" /> {copy(`当前 #${order}`, `Now #${order}`)}
          </span>
          <span>
            <i className="is-flagged" /> {copy(`疑难 ${position.marked.length}`, `Flagged ${position.marked.length}`)}
          </span>
          <span>
            <i className="is-todo" /> {copy(`未答 ${questions.length - complete}`, `Left ${questions.length - complete}`)}
          </span>
        </div>
        <div className="cp-m-matrix-grid">
          {questions.map((item, offset) => {
            const isDone = answered(draft.entries[offset]?.value, questions[offset]);
            const isFlagged = position.marked.includes(item.order_no);
            const isCurrent = index === offset;
            return (
              <button
                type="button"
                key={item.order_no}
                className={`cp-m-matrix-tile cp-tabular${isCurrent ? " is-current" : ""}${isDone ? " is-done" : ""}${isFlagged ? " is-flagged" : ""}`}
                onClick={() => {
                  select(item.order_no);
                  setMobileMatrixOpen(false);
                }}
              >
                <strong>{String(item.order_no).padStart(2, "0")}</strong>
                <small>
                  {isCurrent
                    ? copy("当前", "Now")
                    : isFlagged
                      ? copy("疑难", "Flag")
                      : isDone
                        ? copy("已答", "Done")
                        : copy("未答", "Todo")}
                </small>
              </button>
            );
          })}
        </div>
      </MobileBottomSheet>

      <ConfirmDialog
        open={confirmation === "submit"}
        title={copy("确认交卷？", "Submit this paper?")}
        description={
          complete < questions.length
            ? copy(
                `还有 ${questions.length - complete} 道题未作答。交卷后原答将锁定并进入评分。`,
                `${questions.length - complete} questions are unanswered. Answers lock after submission.`,
              )
            : copy(
                "交卷后原答将立即锁定并开始逐题评分。",
                "Your answers will lock and scoring will begin immediately.",
              )
        }
        confirmLabel={
          working ? copy("正在交卷…", "Submitting…") : copy("交卷并评分", "Submit & grade")
        }
        cancelLabel={copy("继续作答", "Keep answering")}
        onConfirm={() => void submit()}
        onCancel={() => {
          if (!working) setConfirmation(undefined);
        }}
      />

      <ConfirmDialog
        open={confirmation === "leave"}
        title={copy("暂存并返回聊天？", "Save and return to chat?")}
        description={copy(
          "当前作答会先同步到服务器。离开后继续计时，请在截止前回来作答。",
          "Current answers will sync first. The exam deadline keeps running so you can resume anytime.",
        )}
        confirmLabel={working ? copy("正在保存…", "Saving…") : copy("保存并离开", "Save & leave")}
        cancelLabel={copy("留在考场", "Stay in exam")}
        onConfirm={() => void leave()}
        onCancel={() => {
          if (!working) setConfirmation(undefined);
        }}
      />
    </div>
  );
}
