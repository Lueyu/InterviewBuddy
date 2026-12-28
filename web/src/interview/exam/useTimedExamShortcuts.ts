import { useEffect, useRef } from "react";
import type { StructuredExamAnswer } from "../../api/client";
import type { ExamDraftValue } from "../../lib/coreLoop";
import { triggerTactile } from "../kit/tactileFeedback";
import type { Attempt, CanonicalQuestionFormat } from "./examState";

export function isTextEditableElement(target: EventTarget | null): boolean {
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

export function useTimedExamShortcuts(state: {
  disabled: boolean;
  index: number;
  questions: Attempt["questions"];
  question: Attempt["questions"][number] | undefined;
  fmt: CanonicalQuestionFormat;
  entry: { value: ExamDraftValue } | undefined;
  select: (newOrder: number) => void;
  toggleMark: () => void;
  toggleMultiOption: (optionIndex: number) => void;
  draftEdit: (index: number, value: ExamDraftValue) => void;
}) {
  const shortcutStateRef = useRef(state);
  shortcutStateRef.current = state;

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
}
