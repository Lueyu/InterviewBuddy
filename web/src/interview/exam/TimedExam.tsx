import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError, normalizeError, workspaceStorageKey } from "../../api/client";
import { useLocale } from "../../i18n";
import { clearSavedDraft, useExamDraft } from "../../lib/useExamDraft";
import { invalidateExamState } from "../../query/client";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { ConfirmDialog } from "../kit/MotionFeedback";
import { TactileButton } from "../kit/TactileControls";
import { triggerTactile } from "../kit/tactileFeedback";
import { useIsMobile, useMobileKeyboardOpen } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import { trackCodeIdeSession } from "../uxTelemetry";
import { appendCodeNote, inferCodeLanguage, type SupportedCodeLang } from "./CodeEditor";
import {
  answered,
  CANONICAL_FORMATS,
  canonicalFormat,
  chatHref,
  errorMessage,
  examHref,
  formatLabel,
  positiveId,
  useCopy,
  type Attempt,
  type CanonicalQuestionFormat,
} from "./examState";
import { TimedExamAnswerInputs } from "./TimedExamAnswerInputs";
import { TimedExamCodeWorkspace } from "./TimedExamCodeWorkspace";
import { TimedExamConsole, TimedExamMobileMatrixSheet } from "./TimedExamConsole";
import { useTimedExamSandbox } from "./useTimedExamSandbox";
import { isTextEditableElement, useTimedExamShortcuts } from "./useTimedExamShortcuts";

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
  const isCodingQuestion =
    caps.hydrated && caps.canCodeIde && (fmt === "code" || rawQuestionFormat === "coding");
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
        const hasAnyAnswer = currentEntries.some((item, i) =>
          answered(item.value, questionsRef.current[i]),
        );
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

  useTimedExamShortcuts({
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
  });

  const currentCodeText = typeof entry?.value === "string" ? entry.value : "";
  const sandbox = useTimedExamSandbox({
    attemptId: attempt.id,
    questionOrderNo: question?.order_no,
    isCodingQuestion,
    currentCodeText,
    copy,
  });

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
  const multiSelected =
    entry?.value && typeof entry.value === "object" && Array.isArray(entry.value.choice_indices)
      ? entry.value.choice_indices
      : [];
  const inputDisabled = !entry || outOfTime || working || checkSubmission;
  const submitDisabled = outOfTime || working || hasConflict || checkSubmission;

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
          <span
            className="cp-m-exam-timer-pill cp-tabular"
            aria-label={copy("剩余时间", "Time remaining")}
          >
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
            disabled={submitDisabled}
            onClick={() => setConfirmation("submit")}
          >
            {isMobile ? copy("交卷", "Submit") : copy("交卷并生成报告", "Submit & grade")}
          </TactileButton>
        </div>
      </header>

      <div className={`cp-exam-layout${fmt === "code" ? " is-code-mode" : ""}`}>
        <TimedExamConsole
          remaining={remaining}
          totalSeconds={totalSeconds}
          complete={complete}
          questions={questions}
          entries={draft.entries}
          markedOrders={position.marked}
          index={index}
          fmt={fmt}
          formatGroups={formatGroups}
          onSelect={select}
          copy={copy}
        />

        <section className="cp-exam-stage">
          {isMobile && questions.length > 1 && (
            <div
              className="cp-m-flashcard-progress"
              data-testid="mobile-flashcard-progress-bar"
              role="progressbar"
              aria-valuemin={1}
              aria-valuemax={questions.length}
              aria-valuenow={index + 1}
              aria-label={copy(
                `答题进度 ${index + 1} / ${questions.length}`,
                `Progress ${index + 1} / ${questions.length}`,
              )}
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
              if (
                !isMobile ||
                fmt === "code" ||
                questions.length <= 1 ||
                event.touches?.length !== 1
              )
                return;
              if (
                isTextEditableElement(event.target) ||
                (event.target as Element).closest?.("pre, button, label")
              )
                return;
              const touch = event.touches?.[0];
              if (!touch) return;
              swipeTouchStartRef.current = { x: touch.clientX, y: touch.clientY };
            }}
            onTouchCancel={() => {
              swipeTouchStartRef.current = null;
            }}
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
                      ? copy(
                          "点击空位填写，按回车切换下一空",
                          "Tap a blank and press Enter for the next",
                        )
                      : copy(
                          "关键词 + 语义双轨判分 · Tab 切换空位",
                          "Keyword + semantic scoring · Tab switches slots",
                        )}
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
              <TimedExamCodeWorkspace
                attemptId={attempt.id}
                order={order}
                question={question}
                codeTitle={codeTitle}
                codeRequirements={codeRequirements}
                mobileCodeTab={mobileCodeTab}
                setMobileCodeTab={setMobileCodeTab}
                isMobile={isMobile}
                english={english}
                disabled={inputDisabled}
                currentCodeText={currentCodeText}
                activeCodeLang={activeCodeLang}
                onChangeCode={(next) => draft.edit(index, next)}
                onLanguageChange={(nextLang) => {
                  setCodeLangByOrder((prev) => ({ ...prev, [question.order_no]: nextLang }));
                  if (ideStatsRef.current) ideStatsRef.current.language = nextLang;
                }}
                onTabUsed={() => {
                  if (ideStatsRef.current) ideStatsRef.current.usedTab = true;
                }}
                onTemplateReset={() => {
                  if (ideStatsRef.current) ideStatsRef.current.resetCount += 1;
                }}
                onFullscreenToggle={(fs) => {
                  if (fs && ideStatsRef.current) ideStatsRef.current.fullscreenUsed = true;
                }}
                appendSpokenNote={appendSpokenNote}
                sandboxStatus={sandbox.sandboxStatus}
                selectedDevice={sandbox.selectedDevice}
                setSelectedDevice={sandbox.setSelectedDevice}
                targetDevice={sandbox.targetDevice}
                probing={sandbox.probing}
                probeFailed={sandbox.probeFailed}
                reprobe={sandbox.reprobe}
                sandboxRunning={sandbox.sandboxRunning}
                currentSandboxResult={sandbox.currentSandboxResult}
                currentSandboxError={sandbox.currentSandboxError}
                runSandboxCode={sandbox.runSandboxCode}
                copy={copy}
              />
            ) : (
              <TimedExamAnswerInputs
                attemptId={attempt.id}
                order={order}
                index={index}
                question={question}
                fmt={fmt}
                entryValue={entry?.value}
                multiSelected={multiSelected}
                disabled={inputDisabled}
                english={english}
                canCodeIde={caps.canCodeIde}
                blankInputRefs={blankInputRefs}
                onEdit={draft.edit}
                onToggleMultiOption={toggleMultiOption}
                copy={copy}
              />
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

            {(error || draft.saveError) && <ErrorNotice error={error || draft.saveError} compact />}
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
                  disabled={submitDisabled}
                  onClick={() => setConfirmation("submit")}
                >
                  {isMobile ? copy("交卷", "Submit") : copy("交卷并生成报告", "Submit & grade")}
                </TactileButton>
              )}
            </div>
          </footer>
        </section>
      </div>

      <TimedExamMobileMatrixSheet
        open={mobileMatrixOpen}
        onClose={() => setMobileMatrixOpen(false)}
        complete={complete}
        order={order}
        index={index}
        questions={questions}
        entries={draft.entries}
        markedOrders={position.marked}
        submitDisabled={submitDisabled}
        onSelect={select}
        onOpenSubmitConfirm={() => setConfirmation("submit")}
        copy={copy}
      />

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
