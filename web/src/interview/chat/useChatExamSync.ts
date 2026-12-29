import { useEffect, type MutableRefObject } from "react";
import { trackReportChatBounce } from "../uxTelemetry";
import {
  makeExamAttachment,
  makeExamQuestionAttachment,
  type ContextAttachment,
  type ExamReviewMode,
  type Message,
  type Role,
  type Session,
} from "./model";
import type { SendMessageOptions } from "./chatWorkspaceHelpers";

/**
 * Decoupled exam viewport & deep-link turn-scoped attachment coordinator:
 * - Never persists sticky `active_exam_id` onto session context when opening `?report=`.
 * - If `?report=` arrives WITH `?prompt=`, dispatches that one-shot prompt carrying a turn-scoped
 *   `exam` / `exam_question` context attachment (leaving the composer clean immediately after send).
 * - If `?report=` arrives WITHOUT `?prompt=`, pre-mounts ONE unpinned (`pinned: false`) chip into
 *   the composer once so the user's first message includes the report and auto-clears on send.
 */
export function useChatExamSync({
  sessionId,
  session,
  report,
  activeReportId,
  boundExamTitle,
  externalFocusOrder,
  externalRubricCriterion,
  externalPrompt,
  fromExamSend = false,
  promptNeedsModel,
  unavailable,
  generating,
  busy,
  english,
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
  setPaneHighlightOrder,
  setMobileSplitTab,
  onAddContext,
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
  fromExamSend?: boolean;
  promptNeedsModel: boolean;
  unavailable: boolean;
  generating: Message | undefined;
  busy: boolean;
  english: boolean;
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
  setPaneHighlightOrder: (orderNo: number | null) => void;
  setMobileSplitTab: (tab: "report" | "chat") => void;
  onAddContext: (item: ContextAttachment) => void;
  removeQuery: (...keys: string[]) => void;
  sendMessage: (
    content: string,
    role: Role,
    options?: SendMessageOptions,
  ) => Promise<boolean>;
  put: (value: string) => void;
}) {
  // Keep split pane viewport visible when ?report= arrives and highlight requested question order
  useEffect(() => {
    if (!activeReportId) {
      setPaneHighlightOrder(null);
      return;
    }
    if (sessionId && !session) return;
    setSplitDismissed(false);
    if (externalFocusOrder) {
      setPaneHighlightOrder(externalFocusOrder);
    }
  }, [activeReportId, externalFocusOrder, sessionId, session, setSplitDismissed, setPaneHighlightOrder]);

  // When landing via ?report= WITHOUT an auto-send ?prompt=, pre-mount a single unpinned chip once
  // so the user's first question includes the exam context and auto-clears immediately after sending.
  useEffect(() => {
    if (!report || externalPrompt || fromExamSend || unavailable) return;
    if (sessionId && !session) return;
    const key = `premount:${sessionId ?? "new"}:${report}:${externalFocusOrder ?? "all"}:${externalRubricCriterion ?? ""}`;
    if (syncedExamBindRef.current === key) return;
    syncedExamBindRef.current = key;
    const chip = externalFocusOrder
      ? makeExamQuestionAttachment(report, externalFocusOrder, {
          examTitle: boundExamTitle || undefined,
          rubricCriterion: externalRubricCriterion,
          english,
        })
      : makeExamAttachment(report, boundExamTitle || undefined, null, english);
    onAddContext(chip);
  }, [
    report,
    externalPrompt,
    fromExamSend,
    externalFocusOrder,
    externalRubricCriterion,
    unavailable,
    sessionId,
    session,
    boundExamTitle,
    english,
    syncedExamBindRef,
    onAddContext,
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

  // Auto-send one-shot ?prompt= carrying a turn-scoped exam/question context attachment (never sticky!)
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
    if (targetExamId && externalFocusOrder) {
      setPaneHighlightOrder(externalFocusOrder);
    }
    const oneShotAttachment = targetExamId
      ? externalFocusOrder
        ? makeExamQuestionAttachment(targetExamId, externalFocusOrder, {
            examTitle: boundExamTitle || undefined,
            rubricCriterion: externalRubricCriterion,
            english,
          })
        : makeExamAttachment(targetExamId, boundExamTitle || undefined, null, english)
      : null;

    void sendMessage(externalPrompt, "coach", {
      modelId: selectedModelId,
      viewportExamId: targetExamId,
      reviewMode: targetExamId ? reviewMode : undefined,
      contextAttachments: oneShotAttachment
        ? [
            {
              id: oneShotAttachment.id,
              kind: oneShotAttachment.kind,
              ref_id: oneShotAttachment.ref_id ?? oneShotAttachment.id,
              label: oneShotAttachment.label,
              ...(oneShotAttachment.subtitle ? { subtitle: oneShotAttachment.subtitle } : {}),
              ...(oneShotAttachment.meta ? { meta: oneShotAttachment.meta as Record<string, unknown> } : {}),
              pinned: false,
            },
          ]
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
        if (oneShotAttachment) onAddContext(oneShotAttachment);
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
    english,
    isMockAnswerActive,
    activeDraftKey,
    put,
    consumedPromptRef,
    setMobileSplitTab,
    setPaneHighlightOrder,
    onAddContext,
    activeRef,
    activeDraftKeyRef,
    currentInputRef,
  ]);
}
