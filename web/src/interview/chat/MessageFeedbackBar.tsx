import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { api } from "../../api/client";
import {
  currentFeedbackRoute,
  currentFeedbackViewport,
} from "../../api/feedback";
import type {
  MessageFeedbackData,
  MessageFeedbackNegativeReason,
  MessageFeedbackPositiveReason,
  MessageFeedbackReason,
} from "./model";
import { sessionPath } from "./useConversation";

interface Props {
  sessionId: number;
  messageId: number;
  initial?: MessageFeedbackData | null;
  traceId?: string | null;
  contextSummary?: Record<string, unknown> | null;
  english?: boolean;
  onUpdated?: (next: MessageFeedbackData | null) => void;
  renderVoiceTrigger?: (onTranscript: (text: string) => void) => React.ReactNode;
}

const NEGATIVE_REASON_OPTIONS: readonly {
  id: MessageFeedbackNegativeReason;
  zh: string;
  en: string;
}[] = [
  { id: "inaccurate", zh: "不准确", en: "Inaccurate" },
  { id: "off_topic", zh: "答非所问", en: "Off-topic" },
  { id: "context_lost", zh: "不知道我的上下文", en: "Lost context" },
  { id: "ux_friction", zh: "界面流程不好用", en: "UX friction" },
  { id: "too_slow", zh: "太慢", en: "Too slow" },
  { id: "bad_format", zh: "格式问题", en: "Formatting" },
];

const POSITIVE_REASON_OPTIONS: readonly {
  id: MessageFeedbackPositiveReason;
  zh: string;
  en: string;
}[] = [
  { id: "clear_explanation", zh: "讲解清晰", en: "Clear explanation" },
  { id: "accurate_review", zh: "复盘准确", en: "Accurate review" },
  { id: "great_visual", zh: "图表直观", en: "Great visuals" },
  { id: "practical_script", zh: "话术实用", en: "Practical script" },
];

const NEGATIVE_TAG_SET = new Set<string>(NEGATIVE_REASON_OPTIONS.map((o) => o.id));
const MAX_NOTE_LEN = 1000;

function reasonLabel(tag: MessageFeedbackReason | null | undefined, english: boolean): string {
  if (!tag) return "";
  const hit =
    NEGATIVE_REASON_OPTIONS.find((o) => o.id === tag) ??
    POSITIVE_REASON_OPTIONS.find((o) => o.id === tag);
  if (!hit) return tag;
  return english ? hit.en : hit.zh;
}

export function MessageFeedbackBar({
  sessionId,
  messageId,
  initial = null,
  traceId = null,
  contextSummary = null,
  english = false,
  onUpdated,
  renderVoiceTrigger,
}: Props) {
  const feedbackRoot = useRef<HTMLDivElement>(null);
  const [saved, setSaved] = useState<MessageFeedbackData | null>(initial);
  const [draftOpen, setDraftOpen] = useState<boolean>(false);
  const [draftRating, setDraftRating] = useState<"up" | "down" | null>(initial?.rating ?? null);
  const [draftReason, setDraftReason] = useState<MessageFeedbackReason | null>(
    initial?.reason_tag ?? null,
  );
  const [draftNote, setDraftNote] = useState<string>(initial?.note ?? "");
  const [busy, setBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!draftOpen) return;
    const root = feedbackRoot.current;
    if (!root) return;
    const scroll = root.closest(".ia-chat-scroll");
    const reveal = () => {
      const active = root.ownerDocument.activeElement;
      const focused = root.contains(active) ? active : null;
      const available = scroll?.clientHeight ?? Infinity;
      // Prefer the entire form. Under a tall keyboard keep the field and submit together.
      const sections = [root, root.querySelector(".ia-msg-feedback-drawer"), focused?.closest(".ia-msg-feedback-note-wrap")];
      const target = sections.find((part) => part && part.clientHeight <= available) ?? focused ?? root;
      target.scrollIntoView({ block: "nearest" });
    };
    reveal();
    if (!scroll || typeof ResizeObserver === "undefined") return;
    // The composer and the keyboard both change the actual scrollable area.
    const observer = new ResizeObserver(() => {
      if (root.contains(root.ownerDocument.activeElement)) reveal();
    });
    observer.observe(scroll);
    return () => observer.disconnect();
  }, [draftOpen]);

  const initialRef = useRef(initial);
  initialRef.current = initial;
  const draftOpenRef = useRef(draftOpen);
  draftOpenRef.current = draftOpen;
  const initialRating = initial?.rating ?? null;
  const initialReason = initial?.reason_tag ?? null;
  const initialNote = initial?.note ?? "";

  useEffect(() => {
    setSaved(initialRef.current);
    if (!draftOpenRef.current) {
      setDraftRating(initialRating);
      setDraftReason(initialReason);
      setDraftNote(initialNote);
    }
  }, [initialRating, initialReason, initialNote, messageId]);

  const label = (zh: string, en: string) => (english ? en : zh);

  /**
   * Thumbs-up submits immediately in one click (clicking again toggles off).
   * Thumbs-down opens the lightweight reason drawer so negative feedback stays actionable.
   */
  async function handleThumbsUpClick() {
    if (busy) return;
    setError(null);
    if (saved?.rating === "up" && !draftOpen) {
      await revokeSaved();
      return;
    }
    setDraftOpen(false);
    setBusy(true);
    const payload: Record<string, unknown> = {
      rating: "up",
      reason_tag: null,
      note: null,
      route: currentFeedbackRoute(),
      viewport: currentFeedbackViewport(),
    };
    if (traceId) payload.trace_id = traceId;
    if (contextSummary && Object.keys(contextSummary).length > 0) {
      payload.context_summary = contextSummary;
    }
    try {
      const res = await api.post<MessageFeedbackData>(
        `${sessionPath(sessionId)}/messages/${messageId}/feedback`,
        payload,
      );
      const committed: MessageFeedbackData = {
        rating: res.rating,
        reason_tag: res.reason_tag ?? null,
        note: res.note ?? null,
        updated_at: res.updated_at ?? null,
      };
      setSaved(committed);
      setDraftRating(committed.rating);
      setDraftReason(null);
      setDraftNote("");
      onUpdated?.(committed);
    } catch {
      setError(label("反馈提交失败，请重试", "Could not save feedback. Please retry."));
    } finally {
      setBusy(false);
    }
  }

  function openOrSwitchDraft(nextRating: "up" | "down") {
    if (busy) return;
    if (nextRating === "up") {
      void handleThumbsUpClick();
      return;
    }
    setError(null);
    if (!draftOpen) {
      const baseReason = saved?.reason_tag ?? null;
      const validForNext =
        baseReason && NEGATIVE_TAG_SET.has(baseReason) ? baseReason : null;
      setDraftRating("down");
      setDraftReason(validForNext);
      setDraftNote(saved?.note ?? "");
      setDraftOpen(true);
      return;
    }
    if (draftRating === "down") {
      cancelDraft();
      return;
    }
    setDraftRating("down");
    setDraftReason((prev) => (prev && NEGATIVE_TAG_SET.has(prev) ? prev : null));
  }

  function cancelDraft() {
    if (busy) return;
    setDraftOpen(false);
    setDraftRating(saved?.rating ?? null);
    setDraftReason(saved?.reason_tag ?? null);
    setDraftNote(saved?.note ?? "");
    setError(null);
  }

  function startEditSaved() {
    if (busy || !saved) return;
    setDraftRating(saved.rating);
    setDraftReason(saved.reason_tag ?? null);
    setDraftNote(saved.note ?? "");
    setDraftOpen(true);
    setError(null);
  }

  async function confirmSubmit() {
    if (busy || !draftRating) return;
    setBusy(true);
    setError(null);
    const trimmedNote = draftNote.trim().slice(0, MAX_NOTE_LEN);
    const payload: Record<string, unknown> = {
      rating: draftRating,
      reason_tag: draftReason,
      note: trimmedNote || null,
      route: currentFeedbackRoute(),
      viewport: currentFeedbackViewport(),
    };
    if (traceId) payload.trace_id = traceId;
    if (contextSummary && Object.keys(contextSummary).length > 0) {
      payload.context_summary = contextSummary;
    }
    try {
      const res = await api.post<MessageFeedbackData>(
        `${sessionPath(sessionId)}/messages/${messageId}/feedback`,
        payload,
      );
      const committed: MessageFeedbackData = {
        rating: res.rating,
        reason_tag: res.reason_tag ?? null,
        note: res.note ?? (trimmedNote || null),
        updated_at: res.updated_at ?? null,
      };
      setSaved(committed);
      setDraftRating(committed.rating);
      setDraftReason(committed.reason_tag ?? null);
      setDraftNote(committed.note ?? "");
      setDraftOpen(false);
      onUpdated?.(committed);
    } catch {
      setError(label("反馈提交失败，请重试", "Could not save feedback. Please retry."));
    } finally {
      setBusy(false);
    }
  }

  async function revokeSaved() {
    if (busy || !saved) return;
    setBusy(true);
    setError(null);
    try {
      await api.del(`${sessionPath(sessionId)}/messages/${messageId}/feedback`);
      setSaved(null);
      setDraftRating(null);
      setDraftReason(null);
      setDraftNote("");
      setDraftOpen(false);
      onUpdated?.(null);
    } catch {
      setError(label("撤销反馈失败，请重试", "Could not undo feedback. Please retry."));
    } finally {
      setBusy(false);
    }
  }

  function onTextareaKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Escape") {
      event.preventDefault();
      cancelDraft();
    } else if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      void confirmSubmit();
    }
  }

  const activeVisualRating = draftOpen ? draftRating : saved?.rating ?? null;
  const reasonOptions =
    draftRating === "down" ? NEGATIVE_REASON_OPTIONS : POSITIVE_REASON_OPTIONS;
  const savedReasonText = reasonLabel(saved?.reason_tag, english);

  return (
    <div
      ref={feedbackRoot}
      className={`ia-msg-feedback${draftOpen ? " is-draft-open" : ""}`}
      data-testid={`msg-feedback-${messageId}`}
    >
      <div
        className="ia-msg-feedback-btns"
        role="group"
        aria-label={label("回复质量反馈", "Reply feedback")}
      >
        <button
          type="button"
          className={`ia-minimal-action-btn ia-msg-fb-btn ${activeVisualRating === "up" ? "is-up" : ""}`}
          aria-pressed={activeVisualRating === "up"}
          aria-label={label("有帮助", "Helpful")}
          title={label("有帮助", "Helpful")}
          disabled={busy}
          onClick={() => openOrSwitchDraft("up")}
        >
          <svg
            width="13"
            height="13"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            aria-hidden="true"
          >
            <path d="M7 10v12" />
            <path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z" />
          </svg>
          {activeVisualRating === "up" && <span>{label("已赞", "Helpful")}</span>}
        </button>

        <button
          type="button"
          className={`ia-minimal-action-btn ia-msg-fb-btn ${activeVisualRating === "down" ? "is-down" : ""}`}
          aria-pressed={activeVisualRating === "down"}
          aria-label={label("待改进", "Needs work")}
          title={label("待改进", "Needs work")}
          disabled={busy}
          onClick={() => openOrSwitchDraft("down")}
        >
          <svg
            width="13"
            height="13"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            aria-hidden="true"
          >
            <path d="M17 14V2" />
            <path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z" />
          </svg>
          {(activeVisualRating === "down" || (draftOpen && draftRating === "down")) && (
            <span>{label("待改进", "Needs work")}</span>
          )}
        </button>

        {draftOpen && (
          <div className="ia-msg-feedback-drawer-head">
            <span className="ia-msg-feedback-draft-hint">
              {draftRating === "down"
                ? label("待改进 · 确认后提交", "Needs work · Confirm to send")
                : label("有帮助 · 确认后提交", "Helpful · Confirm to send")}
            </span>
            {traceId && (
              <span className="ia-msg-feedback-count" data-testid={`msg-feedback-snapshot-badge-${messageId}`}>
                {label("关联本条回答", "Linked to this reply")}
              </span>
            )}
          </div>
        )}
      </div>

      {!draftOpen && saved && (
        <div className="ia-msg-feedback-receipt" data-testid={`msg-feedback-receipt-${messageId}`}>
          <span className={`ia-msg-receipt-pill is-${saved.rating}`}>
            {label("已记录：", "Saved: ")}
            {saved.rating === "up" ? label("有帮助", "Helpful") : label("待改进", "Needs work")}
            {savedReasonText ? ` · ${savedReasonText}` : ""}
          </span>
          <button
            type="button"
            className="ia-msg-receipt-link"
            disabled={busy}
            onClick={startEditSaved}
          >
            {label("修改/改选", "Edit")}
          </button>
          <button
            type="button"
            className="ia-msg-receipt-link is-revoke"
            disabled={busy}
            onClick={() => void revokeSaved()}
          >
            {label("撤销", "Undo")}
          </button>
        </div>
      )}

      {draftOpen && draftRating && (
        <div
          className={`ia-msg-feedback-drawer is-${draftRating}`}
          data-testid={`msg-feedback-drawer-${messageId}`}
          role="region"
          aria-label={label("反馈详情草稿", "Feedback draft")}
        >
          <div
            className="ia-msg-feedback-reasons"
            role="group"
            aria-label={
              draftRating === "down"
                ? label("选择主要问题", "Select main issue")
                : label("选择做得好的地方", "Select highlight")
            }
          >
            {reasonOptions.map((opt) => (
              <button
                key={opt.id}
                type="button"
                className={`ia-msg-reason-chip ${draftReason === opt.id ? "is-selected" : ""}`}
                aria-pressed={draftReason === opt.id}
                disabled={busy}
                onClick={() => setDraftReason((cur) => (cur === opt.id ? null : opt.id))}
              >
                {label(opt.zh, opt.en)}
              </button>
            ))}
          </div>

          <div className="ia-msg-feedback-note-wrap">
            <textarea
              className="ia-msg-feedback-note"
              rows={2}
              maxLength={MAX_NOTE_LEN}
              disabled={busy}
              aria-label={label("补充具体原因或改进建议", "Add specific details or suggestions")}
              placeholder={
                draftRating === "down"
                  ? label(
                      "哪里不合适？可以写个例子（选填）",
                      "What could improve? (optional)",
                    )
                  : label(
                      "哪一点最有帮助？（选填）",
                      "What helped most? (optional)",
                    )
              }
              value={draftNote}
              onChange={(event) => setDraftNote(event.target.value)}
              onKeyDown={onTextareaKeyDown}
            />
            <div className="ia-msg-feedback-drawer-foot">
              <div className="ia-msg-feedback-foot-left">
                {renderVoiceTrigger?.((text) =>
                  setDraftNote((prev) => {
                    const sep = prev && !prev.endsWith(" ") ? " " : "";
                    return (prev + sep + text).slice(0, MAX_NOTE_LEN);
                  }),
                )}
                <span className="ia-msg-feedback-count cp-tabular">
                  {draftNote.length} / {MAX_NOTE_LEN}
                </span>
              </div>
              <div className="ia-msg-feedback-foot-actions">
                <button
                  type="button"
                  className="ia-msg-fb-cancel"
                  disabled={busy}
                  onClick={cancelDraft}
                >
                  {label("取消", "Cancel")}
                </button>
                <button
                  type="button"
                  className="ia-msg-fb-confirm"
                  disabled={busy}
                  onClick={() => void confirmSubmit()}
                >
                  {busy ? label("提交中…", "Saving…") : label("确认提交", "Confirm submit")}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {error && (
        <span className="ia-msg-feedback-error" role="status">
          {error}
        </span>
      )}
    </div>
  );
}
