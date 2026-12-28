import { useEffect, type Dispatch, type MutableRefObject, type SetStateAction } from "react";
import { api, normalizeError } from "../../api/client";
import type { ErrorLike } from "../kit/ErrorNotice";
import { trackReportChatBounce } from "../uxTelemetry";
import type { ActiveExamFocus, ExamReviewMode, Message, Role, Session } from "./model";
import { sessionPath } from "./useConversation";

export function useChatExamSync({
  sessionId,
  session,
  report,
  activeReportId,
  boundExamTitle,
  externalFocusOrder,
  externalRubricCriterion,
  externalPrompt,
  promptNeedsModel,
  unavailable,
  generating,
  busy,
  selectedModelId,
  reviewMode,
  isMockAnswerActive,
  activeDraftKey,
  activeDraftKeyRef,
  currentInputRef,
  activeRef,
  syncedExamBindRef,
  reportArrivedAtRef,
  sentTurnSinceReportRef,
  consumedPromptRef,
  setSplitDismissed,
  setActiveExamFocus,
  setMobileSplitTab,
  setError,
  removeQuery,
  sendMessage,
  put,
}: {
  sessionId?: number;
  session: Session | undefined;
  report?: number;
  activeReportId?: number;
  boundExamTitle: string;
  externalFocusOrder?: number;
  externalRubricCriterion: string | null;
  externalPrompt?: string;
  promptNeedsModel: boolean;
  unavailable: boolean;
  generating: Message | undefined;
  busy: boolean;
  selectedModelId?: string;
  reviewMode: ExamReviewMode;
  isMockAnswerActive: boolean;
  activeDraftKey: string;
  activeDraftKeyRef: MutableRefObject<string>;
  currentInputRef: MutableRefObject<string>;
  activeRef: MutableRefObject<boolean>;
  syncedExamBindRef: MutableRefObject<string>;
  reportArrivedAtRef: MutableRefObject<number | null>;
  sentTurnSinceReportRef: MutableRefObject<boolean>;
  consumedPromptRef: MutableRefObject<string>;
  setSplitDismissed: (dismissed: boolean) => void;
  setActiveExamFocus: Dispatch<SetStateAction<ActiveExamFocus | null>>;
  setMobileSplitTab: (tab: "report" | "chat") => void;
  setError: (err: ErrorLike) => void;
  removeQuery: (...keys: string[]) => void;
  sendMessage: (
    content: string,
    role: Role,
    options?: {
      modelId?: string;
      examReview?: {
        examId: number;
        examOrderNo: number | null;
        reviewMode: ExamReviewMode;
        rubricCriterion: string | null;
      };
    },
  ) => Promise<boolean>;
  put: (value: string) => void;
}) {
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
        orderNo:
          externalFocusOrder ??
          (session?.context.active_exam_id === activeReportId
            ? (session.context.active_question_order ?? null)
            : null),
        rubricCriterion: externalRubricCriterion,
      };
    });
  }, [
    activeReportId,
    boundExamTitle,
    externalFocusOrder,
    externalRubricCriterion,
    sessionId,
    session,
    setActiveExamFocus,
    setSplitDismissed,
  ]);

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
        if (activeRef.current) setError(normalizeError(err));
      });
  }, [
    sessionId,
    report,
    externalFocusOrder,
    externalPrompt,
    session?.context.active_exam_id,
    unavailable,
    syncedExamBindRef,
    activeRef,
    setError,
  ]);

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
  }, [report, reportArrivedAtRef, sentTurnSinceReportRef]);

  // A report may arrive before its model, session or draft. Check readiness after
  // each render and consume the signature before dispatch so re-renders cannot resend it.
  useEffect(() => {
    if (!externalPrompt || promptNeedsModel || unavailable || generating || busy) return;
    const sig = JSON.stringify([
      sessionId,
      report,
      externalFocusOrder,
      externalRubricCriterion,
      externalPrompt,
    ]);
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
      modelId: selectedModelId,
      examReview: targetExamId
        ? {
            examId: targetExamId,
            examOrderNo: externalFocusOrder ?? null,
            reviewMode,
            rubricCriterion: externalRubricCriterion,
          }
        : undefined,
    }).then((accepted) => {
      if (
        !accepted &&
        activeRef.current &&
        !isMockAnswerActive &&
        consumedPromptRef.current === sig &&
        activeDraftKeyRef.current === activeDraftKey &&
        !currentInputRef.current
      ) {
        put(externalPrompt);
      }
    });
  }, [
    externalPrompt,
    promptNeedsModel,
    unavailable,
    generating,
    busy,
    sessionId,
    report,
    externalFocusOrder,
    externalRubricCriterion,
    removeQuery,
    activeReportId,
    sendMessage,
    selectedModelId,
    reviewMode,
    boundExamTitle,
    isMockAnswerActive,
    activeDraftKey,
    put,
    consumedPromptRef,
    setMobileSplitTab,
    setActiveExamFocus,
    activeRef,
    activeDraftKeyRef,
    currentInputRef,
  ]);
}
